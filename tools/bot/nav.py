"""Walkable grid over a stage's collision, with A* paths, for bot movement.

Cells are `cell` units apart; a cell is walkable where a floor exists. Neighbours connect when
the height difference is small enough to walk (`step`) or to drop down (`drop`). Layers (floors
above floors) are kept apart by height, so bridges and the ground under them are distinct nodes.
"""
import heapq, math

class NavGrid:
    def __init__(self, ground, bounds, cell=10.0, step=6.0, drop=60.0, top=2000.0):
        self.cell, self.step, self.drop = cell, step, drop
        (x0, z0), (x1, z1) = bounds
        self.nodes = {}  # (ix, iz, layer) -> (x, y, z)
        self.by_col = {}
        for ix in range(int(x0 // cell), int(x1 // cell) + 1):
            for iz in range(int(z0 // cell), int(z1 // cell) + 1):
                x, z = ix * cell, iz * cell
                hs = []
                for h, flags in ground.heights(x, z):
                    if not hs or hs[-1] - h > 20:  # need headroom between layers
                        hs.append(h)
                self.by_col[(ix, iz)] = hs
                for layer, h in enumerate(hs):
                    self.nodes[(ix, iz, layer)] = (x, h, z)

    def nearest(self, x, y, z):
        ix, iz = round(x / self.cell), round(z / self.cell)
        best = None
        for dx in (-1, 0, 1):
            for dz in (-1, 0, 1):
                for layer, h in enumerate(self.by_col.get((ix + dx, iz + dz), ())):
                    d = abs(h - y) + abs(dx) + abs(dz)
                    if h <= y + self.step and (best is None or d < best[0]):
                        best = (d, (ix + dx, iz + dz, layer))
        return best and best[1]

    def neighbours(self, n):
        ix, iz, layer = n; h = self.nodes[n][1]
        for dx, dz in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1)):
            for l2, h2 in enumerate(self.by_col.get((ix + dx, iz + dz), ())):
                if -self.drop <= h2 - h <= self.step:
                    yield (ix + dx, iz + dz, l2), math.hypot(dx, dz) * self.cell + max(0, h2 - h)

    def path(self, start, goal):
        if start is None or goal is None: return None
        gx, gy, gz = self.nodes[goal]
        def est(n):
            x, y, z = self.nodes[n]; return math.hypot(x - gx, z - gz)
        openq = [(est(start), 0.0, start)]; came = {start: None}; cost = {start: 0.0}
        while openq:
            _, c, n = heapq.heappop(openq)
            if n == goal:
                out = []
                while n is not None: out.append(self.nodes[n]); n = came[n]
                return out[::-1]
            if c > cost.get(n, 1e18): continue
            for m, w in self.neighbours(n):
                nc = c + w
                if nc < cost.get(m, 1e18):
                    cost[m] = nc; came[m] = n; heapq.heappush(openq, (nc + est(m), nc, m))
        return None
