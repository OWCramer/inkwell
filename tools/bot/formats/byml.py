"""BYML v1/v2 reader (big-endian)."""
import struct
def byml(d):
    assert d[:2] == b'BY', d[:4]
    ver, kt, st, root = struct.unpack('>HIII', d[2:16])
    if root and d[root] not in (0xc0, 0xc1):  # v1 with a path table before the root
        root = struct.unpack('>I', d[16:20])[0]
    def strtab(off):
        if not off: return []
        n = struct.unpack('>I', d[off:off+4])[0] & 0xffffff
        offs = struct.unpack('>%dI' % n, d[off+4:off+4+4*n])
        def dec(b):
            try: return b.decode('utf-8')
            except UnicodeDecodeError: return b.decode('cp932', 'replace')
        return [dec(d[off+o:d.index(b'\0', off+o)]) for o in offs]
    keys, strs = strtab(kt), strtab(st)
    def val(t, v):
        if t == 0xa0: return strs[v]
        if t in (0xc0, 0xc1): return node(v)
        if t == 0xd0: return bool(v)
        if t == 0xd1: return struct.unpack('>i', struct.pack('>I', v))[0]
        if t == 0xd2: return struct.unpack('>f', struct.pack('>I', v))[0]
        if t == 0xd3: return v
        if t == 0xff: return None
        return ('?', hex(t), v)
    def node(off):
        t = d[off]; n = int.from_bytes(d[off+1:off+4], 'big')
        if t == 0xc0:
            types = d[off+4:off+4+n]; p = off + 4 + ((n + 3) & ~3)
            return [val(types[i], struct.unpack('>I', d[p+4*i:p+4*i+4])[0]) for i in range(n)]
        if t == 0xc1:
            out = {}
            for i in range(n):
                e = off + 4 + 8*i
                k = int.from_bytes(d[e:e+3], 'big'); ty = d[e+3]; v = struct.unpack('>I', d[e+4:e+8])[0]
                out[keys[k]] = val(ty, v)
            return out
        raise ValueError(hex(t))
    return node(root) if root else None
