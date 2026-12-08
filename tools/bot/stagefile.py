"""The bots' stage data in one compact file, so a bot can run without the game.

extract_stages.py writes it from the player's own game files; the bot service reads it
(`StageFile`). It holds, per battle stage, only what the bots use: the collision triangles
(three corners, the normal's upward part, the collision flags) and the respawn points. It is
made from game data, so it must not be committed or put in a public image.

Layout: 8 bytes magic, u32 header length (little endian), a JSON header
{"version", "stages": {name: {"offset", "size", "triangles", "respawns"}}}, then one zlib
block per stage at `offset` from the end of the header: for every triangle 10 little endian
float32 (corner 1, corner 2, corner 3, normal y), then for every triangle a u16 flags.
"""
import array, json, struct, sys, zlib

MAGIC = b'INKBOTS1'
VERSION = 1


def _floats(data=b''):
    a = array.array('f')
    if data:
        a.frombytes(data)
        if sys.byteorder == 'big': a.byteswap()
    return a


def pack_triangles(triangles):
    f = _floats(); flags = array.array('H')
    for v1, v2, v3, n, fl in triangles:
        f.extend(v1); f.extend(v2); f.extend(v3); f.append(n[1]); flags.append(fl)
    if sys.byteorder == 'big': f.byteswap(); flags.byteswap()
    return zlib.compress(f.tobytes() + flags.tobytes(), 9)


def unpack_triangles(blob, count):
    raw = zlib.decompress(blob)
    if len(raw) != count * 42: raise ValueError('stage block has %d bytes, expected %d' % (len(raw), count * 42))
    f = _floats(raw[:count * 40])
    flags = array.array('H'); flags.frombytes(raw[count * 40:])
    if sys.byteorder == 'big': flags.byteswap()
    out = []
    for i in range(count):
        o = i * 10
        out.append(((f[o], f[o + 1], f[o + 2]), (f[o + 3], f[o + 4], f[o + 5]), (f[o + 6], f[o + 7], f[o + 8]),
                    (0.0, f[o + 9], 0.0), flags[i]))
    return out


def write(path, stages):
    """stages: {name: (triangles, respawns)}; triangles as kcl.load gives them, respawns as
    [{'team', 'pos': (x, y, z), 'rot_y'}]."""
    header = {'version': VERSION, 'stages': {}}
    blobs = []; offset = 0
    for name in sorted(stages):
        triangles, respawns = stages[name]
        blob = pack_triangles(triangles)
        header['stages'][name] = {
            'offset': offset, 'size': len(blob), 'triangles': len(triangles),
            'respawns': [{'team': r['team'], 'pos': [float(c) for c in r['pos']], 'rot_y': float(r['rot_y'])} for r in respawns]}
        blobs.append(blob); offset += len(blob)
    h = json.dumps(header, separators=(',', ':')).encode()
    with open(path, 'wb') as f:
        f.write(MAGIC + struct.pack('<I', len(h)) + h)
        for b in blobs: f.write(b)


class LoadedStage:
    """What bot.py needs of a stage: .triangles, .ground (kcl.Ground) and .respawns."""
    def __init__(self, triangles, respawns):
        import kcl
        self.triangles, self.respawns = triangles, respawns
        self.ground = kcl.Ground(triangles)


class StageFile:
    def __init__(self, path):
        self.path = path
        with open(path, 'rb') as f:
            head = f.read(12)
            if len(head) < 12 or head[:8] != MAGIC: raise ValueError('%s is not a bot stage file' % path)
            n = struct.unpack('<I', head[8:])[0]
            header = json.loads(f.read(n))
        if header.get('version') != VERSION: raise ValueError('%s: stage file version %r, this code reads %d' % (path, header.get('version'), VERSION))
        self.base = 12 + n
        self.index = header['stages']
        self.respawns = {name: [{'team': r['team'], 'pos': tuple(r['pos']), 'rot_y': r['rot_y']} for r in e['respawns']]
                         for name, e in self.index.items()}

    @property
    def names(self): return sorted(self.index)

    def stage(self, name):
        e = self.index[name]
        with open(self.path, 'rb') as f:
            f.seek(self.base + e['offset']); blob = f.read(e['size'])
        return LoadedStage(unpack_triangles(blob, e['triangles']), self.respawns[name])
