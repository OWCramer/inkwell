"""Bot movement: walks a path over the stage and produces player state records (15 per second).

Fields we understand (position, velocity, facing, surface normal, aim yaw, ink tank) are computed.
Fields we don't understand yet are copied from a template: a real recorded state of a player in
the same situation (walking on the ground with the main weapon out).
"""
import math, random, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'pia'))
from state import decode, encode

FRAMES_PER_RECORD = 4          # game runs at 60 fps, states go out at 15 per second
FRAME_FIELD_STEP = 8           # the record's frame counter advances 8 per state
WALK_SPEED = 0.96              # units per frame on the ground (recorded players: median 0.52, max ~2)

def yaw_of(dx, dz):
    return int(round(math.atan2(dx, dz) / (2 * math.pi) * 2**32)) & 0xffffffff

class Walker:
    def __init__(self, nav, template, start, rng=None):
        self.nav, self.rng = nav, rng or random.Random()
        self.t = dict(template)
        self.pos = list(start); self.vel = [0.0, 0.0, 0.0]
        self.facing = (0.0, 1.0); self.path = []; self.frame = template.get('frame', 0); self.ink = 1.0
        self.reachable = None

    def pick_goal(self):
        """A random reachable cell, so the bot roams (and paints) its side and the middle."""
        if self.reachable is None:
            start = self.nav.nearest(*self.pos); seen = {start}; todo = [start]
            while todo:
                n = todo.pop()
                for m, _ in self.nav.neighbours(n):
                    if m not in seen: seen.add(m); todo.append(m)
            self.reachable = list(seen)
        goal = self.rng.choice(self.reachable)
        return self.nav.path(self.nav.nearest(*self.pos), goal) or []

    def step(self):
        """Advance one record (4 frames) and return the state record bytes."""
        if not self.path: self.path = self.pick_goal()
        budget = WALK_SPEED * FRAMES_PER_RECORD; old = list(self.pos)
        while budget > 0 and self.path:
            tx, ty, tz = self.path[0]
            dx, dz = tx - self.pos[0], tz - self.pos[2]; d = math.hypot(dx, dz)
            if d <= budget:
                self.pos = [tx, ty, tz]; self.path.pop(0); budget -= d
            else:
                self.pos[0] += dx / d * budget; self.pos[2] += dz / d * budget
                f = self.nav_floor(self.pos)
                if f is not None: self.pos[1] = f
                budget = 0
            if d > 1e-6: self.facing = (dx / d, dz / d)
        self.vel = [(self.pos[i] - old[i]) / FRAMES_PER_RECORD for i in range(3)]
        self.frame = (self.frame + FRAME_FIELD_STEP) & 0xffff
        s = dict(self.t)
        s.update(px=self.pos[0], py=self.pos[1], pz=self.pos[2],
                 a0=self.vel[0], a1=self.vel[1], a2=self.vel[2],
                 v0=0.0, v1=1.0, v2=0.0,
                 w0=self.facing[0], w1=0.0, w2=self.facing[1],
                 yaw=yaw_of(*self.facing), d1=self.ink,
                 r8=(self.t.get('r8', 0) + (self.frame // FRAME_FIELD_STEP) * FRAMES_PER_RECORD) & 0xff)
        return encode(s, self.frame)

    def nav_floor(self, p):
        f = self.nav_ground.floor_below(p[0], p[1], p[2]) if hasattr(self, 'nav_ground') else None
        return f and f[0]
