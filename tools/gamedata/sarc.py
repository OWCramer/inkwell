"""SARC / Yaz0 helpers (big-endian, Wii U)."""
import struct
def yaz0(d):
    if d[:4] != b'Yaz0': return d
    size = struct.unpack('>I', d[4:8])[0]; out = bytearray(); i = 16
    while len(out) < size:
        code = d[i]; i += 1
        for b in range(8):
            if len(out) >= size: break
            if code & (0x80 >> b):
                out.append(d[i]); i += 1
            else:
                b1, b2 = d[i], d[i+1]; i += 2
                dist = ((b1 & 0xf) << 8 | b2) + 1; n = b1 >> 4
                if n == 0: n = d[i] + 0x12; i += 1
                else: n += 2
                for _ in range(n): out.append(out[-dist])
    return bytes(out)
def sarc(d):
    d = yaz0(d); assert d[:4] == b'SARC', d[:4]
    hl, bom = struct.unpack('>HH', d[4:8]); data_off = struct.unpack('>I', d[12:16])[0]
    o = hl; assert d[o:o+4] == b'SFAT'; n = struct.unpack('>H', d[o+6:o+8])[0]
    nodes = [struct.unpack('>IIII', d[o+12+i*16:o+28+i*16]) for i in range(n)]
    sfnt = o + 12 + n*16; names_off = sfnt + 8; out = {}
    for h, attr, s, e in nodes:
        name = ''
        if attr & 0x01000000:
            p = names_off + (attr & 0xffff) * 4; name = d[p:d.index(b'\0', p)].decode()
        out[name] = d[data_off+s:data_off+e]
    return out
