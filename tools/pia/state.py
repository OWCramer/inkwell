"""Game::PlayerClone state record (kind 0x10, 60 bytes) in Splatoon 2.12.1.

Recovered from the serializer at 0x2669e80. Bytes 0-1 are the record kind and length,
2-5 are zero, and 6-7 are a frame counter. Bytes 8-59 hold a 52-byte bit buffer, packed
least-significant bit first. A fixed-point field stores round((value - base) * 2**frac)
in (int + frac) bits.
"""
# (name, src offset in the serializer's local copy, int bits, frac bits, base) or (name, src, bits)
FIELDS = [
 ('px', 0xb0, 15, 10, -16383), ('py', 0xb4, 15, 10, -16383), ('pz', 0xb8, 15, 10, -16383),
 ('r6', 0x7c, 6),
 ('a0', 0xc0, 5, 10, -15), ('a1', 0xc4, 5, 10, -15), ('a2', 0xc8, 5, 10, -15),
 ('a3', 0xcc, 5, 10, -15), ('a4', 0xd0, 5, 10, -15),
 ('a5', 0xd4, 5, 5, -15), ('a6', 0xd8, 5, 5, -15), ('a7', 0xdc, 5, 5, -15),
 ('v0', 0xe0, 3, 10, -2), ('v1', 0xe4, 3, 10, -2), ('v2', 0xe8, 3, 10, -2),
 ('w0', 0xec, 3, 10, -2), ('w1', 0xf0, 3, 10, -2), ('w2', 0xf4, 3, 10, -2),
 ('yaw', 0x80, 32),  # angle, full circle = 2**32 (atan2 of two player vector components; aim/camera yaw)
 ('c', 0xfc, 2, 10, -1),
 ('r8', 0x84, 8), ('r7', 0x88, 7),
 ('d0', 0x108, 2, 10, 0), ('d1', 0x10c, 2, 10, 0),
 ('r9', 0x8c, 9), ('r27', 0x90, 27), ('r15', 0x94, 15), ('r13', 0x98, 13),
]
def decode(rec):
    bits = int.from_bytes(rec[8:60], 'little')
    o = 0; out = {}
    for f in FIELDS:
        if len(f) == 3:
            n = f[2]; out[f[0]] = (bits >> o) & ((1 << n) - 1)
        else:
            name, src, ib, fb, base = f; n = ib + fb
            out[name] = ((bits >> o) & ((1 << n) - 1)) / (1 << fb) + base
        o += n
    out['frame'] = int.from_bytes(rec[6:8], 'big')
    return out
def encode(state, frame):
    bits = 0; o = 0
    for f in FIELDS:
        if len(f) == 3:
            n = f[2]; v = int(state.get(f[0], 0)) & ((1 << n) - 1)
        else:
            name, src, ib, fb, base = f; n = ib + fb
            v = max(0, min((1 << n) - 1, int((state.get(name, 0) - base) * (1 << fb) + 0.5)))
        bits |= v << o; o += n
    return bytes([0x10, 0x3c, 0, 0, 0, 0]) + frame.to_bytes(2, 'big') + bits.to_bytes(52, 'little')
