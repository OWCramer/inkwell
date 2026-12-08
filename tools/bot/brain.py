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


CLOCK_PER_FRAME = 2            # event clock and state frame field: 2 units per 60 Hz frame
SHOT_INTERVAL = 10             # clock units between shots (one shot every 5 frames)
MUZZLE_HEIGHT = 10.3           # bullets start this far above the feet
BULLET_SPEED = 22.0            # units per frame, horizontal
INK_PER_SHOT = 0.008

class Shooter:
    """Fires the main weapon along the bot's facing: bullet spawn events (element 2) for other
    players to see, and paint events (element 1, type 1) where the shots land.

    Matches the recorded Splattershot-style pattern (bullet kind 5); other weapons need their own
    bullet kind and ranges. Events are dicts for events.encode() without index/batch/station/clock,
    which the sender fills in.
    """
    def __init__(self, walker, ground, player_index, team, rng=None, kind=5):
        self.w, self.ground, self.player, self.team, self.kind = walker, ground, player_index, team, kind
        self.rng = rng or random.Random(); self.shots = 0; self.clock_acc = 0; self.firing = True

    def events(self):
        out = []
        self.clock_acc += FRAMES_PER_RECORD * CLOCK_PER_FRAME
        if self.w.ink < 0.2: self.firing = False
        if self.w.ink > 0.95: self.firing = True
        if not self.firing:
            self.w.ink = min(1.0, self.w.ink + 0.02); self.clock_acc = 0; return out
        while self.clock_acc >= SHOT_INTERVAL:
            self.clock_acc -= SHOT_INTERVAL
            out += self._shot()
        return out

    def _shot(self):
        from events import spread_serial
        x, y, z = self.w.pos; fx, fz = self.w.facing
        spread = self.rng.uniform(-0.12, 0.12)
        c, s = math.cos(spread), math.sin(spread)
        dx, dz = fx * c - fz * s, fx * s + fz * c
        evs = [{'element': 2, 'x': x, 'y': y + MUZZLE_HEIGHT, 'z': z,
                'vx': dx * BULLET_SPEED, 'vy': 1.9, 'vz': dz * BULLET_SPEED,
                'player': self.player, 'kind': self.kind, 'serial': spread_serial(self.shots)}]
        self.shots += 1; self.w.ink = max(0.0, self.w.ink - INK_PER_SHOT)
        # where it lands: the first floor along the line from 110 to 160 units out
        dist = self.rng.uniform(110, 160)
        lx, lz = x + dx * dist, z + dz * dist
        f = self.ground.floor_below(lx, y + MUZZLE_HEIGHT, lz)
        if f:
            evs.append(self._paint(lx, f[0], lz, self.rng.uniform(18.5, 19.5), dx * 2, dz * 2))
        if self.rng.random() < 0.5:  # a drop along the way
            d2 = dist * self.rng.uniform(0.3, 0.7); f2 = self.ground.floor_below(x + dx * d2, y + MUZZLE_HEIGHT, z + dz * d2)
            if f2: evs.append(self._paint(x + dx * d2, f2[0], z + dz * d2, 13.2, 0.0, 0.0))
        return evs

    def _paint(self, x, y, z, radius, dx, dz):
        return {'element': 1, 'type': 1, 'owner': self.player, 'team': self.team, 'object': 254, 'face': 4,
                'x': x, 'y': y, 'z': z, 'radius': radius, 'dx': dx, 'dz': dz, 'scale': 1.0,
                'angle': 0, 'variant': self.rng.randrange(8)}
