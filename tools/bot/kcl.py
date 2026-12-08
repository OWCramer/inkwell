"""Stage collision (.kcl) for bots: Splatoon uses the multi-model KCL (magic 0x02020000).

Each model is a classic KCL: vertex positions, normals and "prisms" (one triangle each).
`load(data)` returns triangles as (v1, v2, v3, normal, flags); `Ground` answers height queries.
"""
import struct, math
from collections import defaultdict

def _sub(a, b): return (a[0]-b[0], a[1]-b[1], a[2]-b[2])
def _add(a, b): return (a[0]+b[0], a[1]+b[1], a[2]+b[2])
def _mul(a, s): return (a[0]*s, a[1]*s, a[2]*s)
def _dot(a, b): return a[0]*b[0] + a[1]*b[1] + a[2]*b[2]
def _cross(a, b): return (a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0])

def _model(d, base):
    pos_off, nrm_off, tri_off, oct_off = struct.unpack_from('>IIII', d, base)
    # Splatoon's prisms are 0x14 bytes: the classic 0x10 plus a 32-bit triangle index
    tri_start = base + tri_off
    count = (base + oct_off - tri_start) // 0x14
    vec = lambda off, i: struct.unpack_from('>fff', d, base + off + i * 12)
    out = []
    for i in range(count):
        length, pi, fi, ai, bi, ci, flags = struct.unpack_from('>fHHHHHH', d, tri_start + i * 0x14)
        p = vec(pos_off, pi); fn = vec(nrm_off, fi)
        na, nb, nc = vec(nrm_off, ai), vec(nrm_off, bi), vec(nrm_off, ci)
        ca, cb = _cross(na, fn), _cross(nb, fn)
        try:
            v2 = _add(p, _mul(cb, length / _dot(cb, nc)))
            v3 = _add(p, _mul(ca, length / _dot(ca, nc)))
        except ZeroDivisionError:
            continue
        out.append((p, v2, v3, fn, flags))
    return out

def load(d):
    if struct.unpack_from('>I', d, 0)[0] != 0x02020000:
        return _model(d, 0)
    models_off, count = struct.unpack_from('>II', d, 0x08)
    tris = []
    for i in range(count):
        tris += _model(d, struct.unpack_from('>I', d, models_off + 4 * i)[0])
    return tris

class Ground:
    """Height queries over walkable (upward-facing) triangles, bucketed on a 2D grid."""
    def __init__(self, tris, cell=20.0, min_up=0.5):
        self.cell = cell; self.grid = defaultdict(list); self.walls = []; self.all = defaultdict(list)
        for t in tris:
            v1, v2, v3, n, flags = t
            xs = (v1[0], v2[0], v3[0]); zs = (v1[2], v2[2], v3[2])
            for gx in range(int(math.floor(min(xs) / cell)), int(math.floor(max(xs) / cell)) + 1):
                for gz in range(int(math.floor(min(zs) / cell)), int(math.floor(max(zs) / cell)) + 1):
                    self.all[(gx, gz)].append(t)
            if n[1] < min_up:
                self.walls.append(t); continue
            for gx in range(int(math.floor(min(xs) / cell)), int(math.floor(max(xs) / cell)) + 1):
                for gz in range(int(math.floor(min(zs) / cell)), int(math.floor(max(zs) / cell)) + 1):
                    self.grid[(gx, gz)].append(t)
    def heights(self, x, z):
        """Every walkable surface height at (x, z), highest first, with its triangle's flags."""
        out = []
        for v1, v2, v3, n, flags in self.grid.get((int(math.floor(x / self.cell)), int(math.floor(z / self.cell))), ()):
            # barycentric test in the xz plane
            d = (v2[2]-v3[2])*(v1[0]-v3[0]) + (v3[0]-v2[0])*(v1[2]-v3[2])
            if abs(d) < 1e-9: continue
            a = ((v2[2]-v3[2])*(x-v3[0]) + (v3[0]-v2[0])*(z-v3[2])) / d
            b = ((v3[2]-v1[2])*(x-v3[0]) + (v1[0]-v3[0])*(z-v3[2])) / d
            c = 1 - a - b
            if min(a, b, c) < -1e-6: continue
            out.append((a*v1[1] + b*v2[1] + c*v3[1], flags))
        return sorted(out, reverse=True)
    def floor_below(self, x, y, z, step=8.0):
        """Highest walkable height at (x, z) no higher than y + step, or None."""
        for h, flags in self.heights(x, z):
            if h <= y + step: return h, flags
        return None

    def blocked(self, p0, p1):
        """Does any triangle (wall or floor) cut the straight segment p0-p1? For lines of sight."""
        d = _sub(p1, p0); length = math.sqrt(_dot(d, d))
        if length < 1e-6: return False
        seen = set(); steps = int(length / (self.cell * 0.5)) + 1
        for i in range(steps + 1):
            t = i / steps
            key = (int(math.floor((p0[0] + d[0] * t) / self.cell)), int(math.floor((p0[2] + d[2] * t) / self.cell)))
            if key in seen: continue
            seen.add(key)
            for tri in self.all.get(key, ()):
                v1, v2, v3 = tri[0], tri[1], tri[2]
                e1, e2 = _sub(v2, v1), _sub(v3, v1)
                h = _cross(d, e2); a = _dot(e1, h)
                if abs(a) < 1e-9: continue
                f = 1.0 / a; sv = _sub(p0, v1); u = f * _dot(sv, h)
                if u < 0.0 or u > 1.0: continue
                q = _cross(sv, e1); v = f * _dot(d, q)
                if v < 0.0 or u + v > 1.0: continue
                tt = f * _dot(e2, q)
                if 0.0 < tt < 1.0: return True
        return False
