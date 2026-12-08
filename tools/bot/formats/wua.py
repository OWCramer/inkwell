"""Minimal ZArchive (.wua) reader: list and extract files."""
import struct, sys, zstandard
BLOCK = 0x10000
class Wua:
    def __init__(self, path):
        self.f = open(path, 'rb')
        self.f.seek(-144, 2); ft = self.f.read(144)
        secs = [struct.unpack('>QQ', ft[i*16:i*16+16]) for i in range(6)]
        self.data_off = secs[0][0]
        self.rec = self._read(*secs[1]); self.names = self._read(*secs[2]); self.tree = self._read(*secs[3])
        self.dz = zstandard.ZstdDecompressor(); self.cache = {}
    def _read(self, off, size):
        self.f.seek(off); return self.f.read(size)
    def node(self, i):
        a, b, c, d = struct.unpack('>IIII', self.tree[i*16:i*16+16])
        is_file = bool(a & 0x80000000); no = a & 0x7fffffff
        if no == 0x7fffffff: return "", False, b, c
        n = self.names[no]; p = no + 1
        if n & 0x80: n = (n & 0x7f) | (self.names[p] << 7); p += 1
        name = self.names[p:p+n].decode('utf-8')
        if is_file:
            return name, True, b | ((d & 0xffff) << 32), c | ((d >> 16) << 32)
        return name, False, b, c
    def walk(self, i=0, prefix=''):
        name, is_file, x, y = self.node(i)
        if is_file:
            yield prefix + name, x, y
        else:
            for j in range(x, x + y):
                yield from self.walk(j, prefix + (name + '/' if i else ''))
    def block(self, bi):
        if bi in self.cache: return self.cache[bi]
        r = bi // 16; base = struct.unpack('>Q', self.rec[r*40:r*40+8])[0]
        sizes = struct.unpack('>16H', self.rec[r*40+8:r*40+40])
        off = base + sum(s + 1 for s in sizes[:bi % 16]); size = sizes[bi % 16] + 1
        raw = self._read(self.data_off + off, size)
        out = raw if size == BLOCK else self.dz.decompress(raw, max_output_size=BLOCK)
        if len(self.cache) > 64: self.cache.clear()
        self.cache[bi] = out; return out
    def read(self, off, size):
        out = bytearray()
        while size:
            b = self.block(off // BLOCK); s = off % BLOCK; take = min(size, BLOCK - s)
            out += b[s:s+take]; off += take; size -= take
        return bytes(out)
    def files(self):
        return {p: (o, s) for p, o, s in self.walk()}
if __name__ == '__main__':
    w = Wua(sys.argv[1])
    for p, (o, s) in w.files().items():
        if len(sys.argv) < 3 or sys.argv[2] in p: print(s, p)
