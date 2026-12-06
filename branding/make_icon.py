"""Render the Inkwell app icon (1024x1024 PNG) with no dependencies.

An ink splat in lime -> violet on a dark rounded square, matching the launcher.
Run: python3 branding/make_icon.py branding/icon.png
"""
import math, struct, sys, zlib

N = 1024
SS = 2  # supersampling per axis
BG = (0x12, 0x10, 0x1A)
LIME = (0xC6, 0xF4, 0x32)
VIOLET = (0x7B, 0x5C, 0xFF)

def blob_r(theta):
    # wobbly splat outline around the centre
    return 300 + 34 * math.sin(3 * theta + 0.4) + 22 * math.sin(5 * theta + 1.3) + 12 * math.sin(9 * theta)

DROPS = [(790, 250, 58), (860, 380, 28), (250, 820, 44), (180, 720, 20)]
CX, CY = 490, 500
CORNER = 220

def inside_square(x, y):
    m = 0
    dx = max(m + CORNER - x, 0, x - (N - m - CORNER))
    dy = max(m + CORNER - y, 0, y - (N - m - CORNER))
    return dx * dx + dy * dy <= CORNER * CORNER

V_CX, V_CY = 660, 660

def violet_r(theta):
    return 205 + 26 * math.sin(4 * theta + 2.1) + 14 * math.sin(7 * theta + 0.2)

def ink(x, y):
    """None for background, else the ink colour at (x, y). Lime splat over a violet one."""
    dx, dy = x - CX, y - CY
    if dx * dx + dy * dy <= (blob_r(math.atan2(dy, dx)) * 0.82) ** 2:
        t = max(0.0, min(1.0, (x + y - 500) / 900))
        return lerp((0xE4, 0xFF, 0x6A), LIME, t)
    vx, vy = x - V_CX, y - V_CY
    if vx * vx + vy * vy <= violet_r(math.atan2(vy, vx)) ** 2:
        return VIOLET
    for k, (px, py, r) in enumerate(DROPS):
        if (x - px) ** 2 + (y - py) ** 2 <= r * r:
            return VIOLET if k < 2 else LIME
    return None

def lerp(a, b, t):
    return tuple(a[i] + (b[i] - a[i]) * t for i in range(3))

rows = []
for j in range(N):
    row = bytearray([0])
    for i in range(N):
        r = g = b = a = 0.0
        for sj in range(SS):
            for si in range(SS):
                x = i + (si + 0.5) / SS
                y = j + (sj + 0.5) / SS
                if not inside_square(x, y):
                    continue
                c = ink(x, y)
                if c is None:
                    c = BG
                elif math.hypot(x - (CX - 95), y - (CY - 105)) < 46:
                    c = lerp(c, (255, 255, 255), 0.85)  # glossy highlight
                r += c[0]; g += c[1]; b += c[2]; a += 255
        k = SS * SS
        row += bytes((int(r / k), int(g / k), int(b / k), int(a / k)))
    rows.append(bytes(row))

def chunk(t, d):
    c = struct.pack(">I", len(d)) + t + d
    return c + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", N, N, 8, 6, 0, 0, 0))
png += chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")
open(sys.argv[1] if len(sys.argv) > 1 else "icon.png", "wb").write(png)
