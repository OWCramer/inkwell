"""Bot movement and decisions: walks a path over the stage, shoots, chases enemies in sight and
swims in its own ink to refill (Walker, Shooter, Tactics). 15 state records per second.

Fields we understand (position, velocity, facing, surface normal, aim yaw, ink tank) are computed.
Fields we don't understand yet are copied from a template: a real recorded state of a player in
the same situation (walking on the ground with the main weapon out).
"""
import math, random, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'pia'))
from state import decode, encode
import damage, ink

FRAMES_PER_RECORD = 4          # game runs at 60 fps, states go out at 15 per second
FRAME_FIELD_STEP = 8           # the record's frame counter advances 8 per state
WALK_SPEED = ink.WALK_SPEED    # units per frame on the ground

def yaw_of(dx, dz):
    return int(round(math.atan2(dx, dz) / (2 * math.pi) * 2**32)) & 0xffffffff

class Walker:
    def __init__(self, nav, template, start, rng=None):
        self.nav, self.rng = nav, rng or random.Random()
        self.t = dict(template)
        self.pos = list(start); self.vel = [0.0, 0.0, 0.0]
        self.facing = (0.0, 1.0); self.path = []; self.frame = template.get('frame', 0); self.ink = 1.0
        self.reachable = None; self.reach_set = set()
        self.speed = WALK_SPEED; self.hold = False

    def find_reachable(self):
        if self.reachable is None:
            start = self.nav.nearest(*self.pos); seen = {start}; todo = [start]
            while todo:
                n = todo.pop()
                for m, _ in self.nav.neighbours(n):
                    if m not in seen: seen.add(m); todo.append(m)
            self.reachable = list(seen); self.reach_set = seen

    def go_to(self, pos):
        """Path to the walkable cell nearest to pos. False when there is none."""
        self.find_reachable()
        pos = tuple(pos[:3])                                # callers also pass ink patches, (x, y, z, radius)
        goal = self.nav.nearest(pos[0], pos[1] + 4, pos[2])
        if goal is None or goal not in self.reach_set:      # not a cell the bot can stand on: the closest one that is
            if not self.reachable: return False
            goal = min(self.reachable, key=lambda n: math.dist(self.nav.nodes[n], pos))
        path = self.nav.path(self.nav.nearest(self.pos[0], self.pos[1] + 4, self.pos[2]), goal)
        if not path: return False
        self.path = path[1:] if len(path) > 1 else path
        return True

    def pick_goal(self):
        """A random reachable cell, so the bot roams (and paints) its side and the middle."""
        self.find_reachable()
        goal = self.rng.choice(self.reachable)
        return self.nav.path(self.nav.nearest(*self.pos), goal) or []

    def step(self):
        """Advance one record (4 frames) and return the state record bytes."""
        old = list(self.pos)
        if self.hold: budget = 0
        else:
            if not self.path: self.path = self.pick_goal()
            budget = self.speed * FRAMES_PER_RECORD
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
MUZZLE_HEIGHT = 10.3           # bullets start this far above the feet
BULLET_SPEED = 22.0            # units per frame, horizontal
CHEST = 7.0                    # aim this far above a target's feet


def aim_velocity(muzzle, target, weapon=damage.SHOT_FIRST):
    """Bullet velocity from `muzzle` that passes closest to the point `target`, or None when no
    climb angle gets within 4 units (out of range)."""
    dx, dz = target[0] - muzzle[0], target[2] - muzzle[2]; d = math.hypot(dx, dz)
    if d < 1e-3: return None
    ux, uz = dx / d, dz / d; best = None
    for i in range(-16, 17):
        vy = i * 0.5
        for age, p in damage.bullet_path(muzzle, (ux * weapon.init_vel, vy, uz * weapon.init_vel), weapon):
            run = math.hypot(p[0] - muzzle[0], p[2] - muzzle[2])
            if run >= d - weapon.init_vel / 2 or age > 30:
                miss = math.hypot(run - d, p[1] - target[1])
                if best is None or miss < best[0]: best = (miss, vy)
                if run >= d: break
    if best is None or best[0] > 12.0: return None
    return (ux * weapon.init_vel, best[1], uz * weapon.init_vel)


class Shooter:
    """Fires the main weapon: bullet spawn events (element 2) for other players to see, and paint
    events (element 1, type 1) where the shots land. Along the bot's facing, or at `aim` (a point)
    when that is set. Every shot is paid for from the ink tank.

    Matches the recorded Splattershot Jr. pattern (bullet kind 5); other weapons need their own
    bullet kind and ranges. Events are dicts for events.encode() without index/batch/station/clock,
    which the sender fills in.
    """
    def __init__(self, walker, ground, player_index, team, rng=None, kind=5, tank=None, weapon=damage.SHOT_FIRST):
        self.w, self.ground, self.player, self.team, self.kind = walker, ground, player_index, team, kind
        self.rng = rng or random.Random(); self.shots = 0; self.clock_acc = 0; self.firing = True
        self.tank = tank or ink.Tank(); self.weapon = weapon; self.aim = None

    def events(self):
        """Call once per state record. Returns this record's events (at most one shot)."""
        out = []
        if not self.firing:
            self.clock_acc = 0; return out
        self.clock_acc += FRAMES_PER_RECORD * CLOCK_PER_FRAME
        interval = self.weapon.repeat_frames * CLOCK_PER_FRAME
        if self.clock_acc >= interval:
            self.clock_acc -= interval
            if self.tank.shoot(): out += self._shot()
        return out

    def _shot(self):
        from events import spread_serial
        x, y, z = self.w.pos; fx, fz = self.w.facing
        muzzle = (x, y + MUZZLE_HEIGHT, z)
        vel = self.aim and aim_velocity(muzzle, self.aim, self.weapon)
        spread = self.rng.uniform(-AIM_ERROR, AIM_ERROR) if vel else self.rng.uniform(-0.12, 0.12)
        if vel: h = math.hypot(vel[0], vel[2]); fx, fz = vel[0] / h, vel[2] / h
        c, s = math.cos(spread), math.sin(spread)
        dx, dz = fx * c - fz * s, fx * s + fz * c
        evs = [{'element': 2, 'x': x, 'y': y + MUZZLE_HEIGHT, 'z': z,
                'vx': dx * BULLET_SPEED, 'vy': vel[1] if vel else 1.9, 'vz': dz * BULLET_SPEED,
                'player': self.player, 'kind': self.kind, 'serial': spread_serial(self.shots)}]
        self.shots += 1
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


ENGAGE_RANGE = 125.0           # shoot at an enemy this close (a flat shot lands 132 out)
KEEP_DISTANCE = 60.0           # stop walking toward it here
SEE_RANGE = 400.0              # with a clear line, walk toward an enemy this close
LOW_INK, FULL_INK = 0.1, 0.9   # stop to refill below, go back to work above
REACTION = 8                   # state records (0.5 s) an enemy must be in range before the bot aims at it
AIM_ERROR = 0.07               # radians either way on an aimed shot: about half miss at full range


class Tactics:
    """What the bot does in each state record: paint while roaming, go after an enemy it can see,
    shoot one in range, and when the tank is low go and sit as a squid in its own ink.

        form, firing = tactics.step(enemies)     # enemies: {index: {'pos': (x, y, z), ...}}, alive ones
        tactics.note_paint(event)                # own paint events, as sent
        tactics.note_enemy_paint(x, z, radius)   # anybody else's
    """
    def __init__(self, walker, shooter, tank, ground, rng=None, hunt=False, chase=0.5):
        self.w, self.sh, self.tank, self.ground = walker, shooter, tank, ground
        self.rng = rng or random.Random(); self.hunt = hunt; self.chase = chase
        self.own_ink = []              # [(x, y, z, radius)] newest last
        self.refilling = False; self.spot = None; self.target = None; self.visible = {}
        self.repath = 0; self.records = 0; self.chasing = None; self.in_range = {}

    def note_paint(self, e):
        if e.get('type') == 1 and e.get('radius', 0) >= 12:
            self.own_ink.append((e['x'], e['y'], e['z'], e['radius']))
            del self.own_ink[:-300]

    def note_enemy_paint(self, x, z, radius):
        self.own_ink = [s for s in self.own_ink if math.hypot(s[0] - x, s[2] - z) > radius + s[3] * 0.5]
        if self.spot is not None and self.spot not in self.own_ink: self.spot = None

    def sees(self, pos):
        x, y, z = self.w.pos
        return not self.ground.blocked((x, y + MUZZLE_HEIGHT, z), (pos[0], pos[1] + CHEST, pos[2]))

    def step(self, enemies):
        w, sh = self.w, self.sh
        self.records += 1
        w.hold = False; sh.aim = None; self.target = None
        near = sorted((math.dist(w.pos, e['pos']), i) for i, e in enemies.items())
        self.visible = {i: d for d, i in near if d < SEE_RANGE and self.sees(enemies[i]['pos'])}
        if self.tank.level < LOW_INK: self.refilling = True
        if self.refilling and self.tank.level >= FULL_INK: self.refilling = False; self.spot = None
        if self.refilling: return self.refill()
        for d, i in near:
            if i not in self.visible: continue
            e = enemies[i]; pos = e['pos']
            close = d <= ENGAGE_RANGE and abs(pos[1] - w.pos[1]) < 40
            self.in_range = {i: self.in_range.get(i, 0) + 1} if close else {}
            if close and self.in_range[i] > REACTION:
                self.target = i
                sh.aim = (pos[0], pos[1] + (2.5 if e.get('squid') else CHEST), pos[2])
            if d <= KEEP_DISTANCE: w.hold = True
            elif self.records >= self.repath:
                self.repath = self.records + 15
                if w.go_to(pos): self.chasing = i
            break
        else:
            self.in_range = {}
            # nobody in sight: roam, and some of the time head for where an enemy was last seen
            if near and (self.hunt or not w.path) and self.records >= self.repath:
                self.repath = self.records + (30 if self.hunt else 150)
                if self.hunt or self.rng.random() < self.chase:
                    if w.go_to(enemies[near[0][1]]['pos']): self.chasing = near[0][1]
        w.speed = ink.FIRING_WALK_SPEED
        sh.firing = True
        w.step()
        if sh.aim:
            dx, dz = sh.aim[0] - w.pos[0], sh.aim[2] - w.pos[2]; d = math.hypot(dx, dz)
            if d > 1e-3: w.facing = (dx / d, dz / d)
        return ink.HUMAN, True

    def refill(self):
        """Low tank: walk to the nearest patch of own ink and sit in it as a squid."""
        w = self.w; self.sh.firing = False
        if self.spot is None and self.own_ink:
            self.spot = min(self.own_ink[-120:], key=lambda s: math.dist(w.pos, s[:3]))
            if not w.go_to(self.spot):
                self.own_ink.remove(self.spot); self.spot = None
        if self.spot is None:
            w.hold = True; w.step()                       # no ink of its own to reach: wait as a human
            return ink.HUMAN, False
        if math.hypot(self.spot[0] - w.pos[0], self.spot[2] - w.pos[2]) < self.spot[3] * 0.5 or not w.path:
            w.hold = True; w.step()
            return ink.SWIM, False
        w.speed = WALK_SPEED; w.step()
        return ink.HUMAN, False
