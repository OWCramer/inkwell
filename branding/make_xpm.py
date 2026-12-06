"""Downscale branding/icon.png (as written by make_icon.py: RGBA, filter 0) to a 128px XPM
for Cemu's embedded window icon. Usage: make_xpm.py icon.png out.xpm"""
import struct, sys, zlib

src, out = sys.argv[1], sys.argv[2]
data = open(src, "rb").read()
w, h = struct.unpack(">II", data[16:24])
idat, pos = b"", 8
while pos < len(data):
    n, t = struct.unpack(">I4s", data[pos:pos + 8])
    if t == b"IDAT":
        idat += data[pos + 8:pos + 8 + n]
    pos += 12 + n
raw = zlib.decompress(idat)
stride = w * 4 + 1
S = 128
f = w // S
pal, rows = {}, []
for j in range(S):
    row = []
    for i in range(S):
        acc = [0, 0, 0, 0]
        for y in range(j * f, j * f + f):
            base = y * stride + 1
            for x in range(i * f, i * f + f):
                p = base + x * 4
                for c in range(4):
                    acc[c] += raw[p + c]
        r, g, b, a = (v // (f * f) for v in acc)
        key = None if a < 128 else (r & 0xF8, g & 0xF8, b & 0xF8)
        row.append(pal.setdefault(key, len(pal)))
    rows.append(row)
chars = "".join(chr(c) for c in range(35, 127) if chr(c) not in '"\\')
cpp = 1 if len(pal) <= len(chars) else 2
def code(k):
    return chars[k] if cpp == 1 else chars[k // len(chars)] + chars[k % len(chars)]
lines = [f'"{S} {S} {len(pal)} {cpp}",']
for key, k in pal.items():
    col = "None" if key is None else "#%02X%02X%02X" % key
    lines.append(f'"{code(k)} c {col}",')
for row in rows:
    lines.append('"' + "".join(code(k) for k in row) + '",')
lines[-1] = lines[-1].rstrip(",")
open(out, "w").write("/* XPM */\nconst char* M_WND_ICON128_xpm[] = {\n" + "\n".join(lines) + "\n};\n")
print(len(pal), "colours")
