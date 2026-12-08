"""Damage, death and respawn for bots (Splatoon 2.12.1). See NOTES-damage.md for the evidence.

How the game does it (read from the RPX, and seen once live):

  * The ATTACKER's console decides hits. Its own bullets collide with its copies of the other
    players; for every hit it sends a damage event (clone element 4, 24 bytes) on its own player
    clone, naming the target player.
  * The VICTIM's console adds that damage to its own health. At 1.0 it dies and sends a player
    event (clone element 3, 32 bytes) of type 0 naming the attacker, later one of type 4 when it
    respawns. Bullet-spawn events (element 2) are only for drawing.

So a bot takes damage by listening for element 4 events aimed at it (Victim), and deals damage by
simulating its own bullets against the positions other players report and sending element 4
events itself (Attacker). Nothing here touches the network: methods return payloads (the bytes
after the 26-byte event header) for peer.send_events(0xd1 + my_index, element, [payload]).

Clock values are clone clock units, 2 per 60 Hz frame, as in the event header.
"""
import math, os, struct, sys
from dataclasses import dataclass

CLOCK_PER_FRAME = 2
EL_PAINT, EL_BULLET, EL_PLAYER_EVENT, EL_DAMAGE = 1, 2, 3, 4

# ------------------------------------------------------------------ element 3: player events
# struct (0x2679c68): float pos[3]; float vec[3]; u32 value; u8 type; s8 arg; 2 bytes padding
PE_DEATH_ATTACK = 0     # pos, vec, arg = attacker's player index, value = random seed for the splash
PE_DEATH_WATER = 1      # pos
PE_DEATH_FALL = 2       # pos, value (12 in every capture)
PE_RESPAWN_SPLAT = 3    # pos, facing, value = (timer_a << 16) | timer_b; back at the spawn point after a splat (seen live)
PE_RESPAWN = 4          # same fields; back at the spawn point after a fall (1v1 capture)
PE_NONE = 0x1a          # the value the senders start from; types 5..0x19 are other player actions
DEATH_TYPES = (PE_DEATH_ATTACK, PE_DEATH_WATER, PE_DEATH_FALL)
RESPAWN_TYPES = (PE_RESPAWN_SPLAT, PE_RESPAWN)

RESPAWN_INVULNERABLE_FRAMES = 120   # player+0x4e4, sent as the high half of the respawn value
RESPAWN_TIMER_B = 119               # player+0x4ec, the low half (meaning unknown)
FALL_VALUE = 12


def encode_player_event(type, pos=(0.0, 0.0, 0.0), vec=(0.0, 0.0, 0.0), value=0, arg=0):
    return struct.pack('>6fIBbxx', *pos, *vec, value & 0xffffffff, type, arg)


def decode_player_event(payload):
    x, y, z, vx, vy, vz, value, type, arg = struct.unpack('>6fIBbxx', payload[:32])
    return {'type': type, 'pos': (x, y, z), 'vec': (vx, vy, vz), 'value': value, 'arg': arg}


def death_event(pos, attacker, hit_dir=(0.0, 0.0, 0.0), seed=0):
    """Splatted by player `attacker` (their player index). `seed` only seeds the splash effect."""
    return encode_player_event(PE_DEATH_ATTACK, pos, hit_dir, seed, attacker)


def fall_event(pos): return encode_player_event(PE_DEATH_FALL, pos, value=FALL_VALUE)
def water_event(pos): return encode_player_event(PE_DEATH_WATER, pos)


def respawn_event(pos, facing, type=PE_RESPAWN):
    """facing = (x, z) unit vector. Byte-identical to the captured respawns for the same inputs."""
    return encode_player_event(type, pos, (facing[0], -0.0, facing[1]),
                               (RESPAWN_INVULNERABLE_FRAMES << 16) | RESPAWN_TIMER_B)


def as_events_dict(payload):
    """The same event as a dict for tools/pia/events.py encode()."""
    x, y, z, fx, fy, fz, value, type, arg, pad = struct.unpack('>6fIBbH', payload[:32])
    return {'element': 3, 'x': x, 'y': y, 'z': z, 'fx': fx, 'fy': fy, 'fz': fz,
            'value': value, 'type': type, 'arg': arg, 'pad': pad}


# ------------------------------------------------------------------ element 4: damage events
# struct (0x2679a00): float damage; s8 attacker; u8 flags; s16 target; u16 weapon; u16 kind; float vec[3]
# attacker: the attacking player's index. The victim copies it into its death event (0x26573d0 ->
# 0x2652568 -> health+0x38 -> 0x264f64c), so it is who gets the splat. Seen live.
DMG_FLAG_FINAL = 1       # set on every event from the bullet path (0x267b970 forces it)
DMG_FLAG_ATTR = 2        # an attack property bit; set on the captured shooter hits
FINISHER_DAMAGE = 9.99   # 0x100ea728, sent 10 frames after a predicted kill the victim has not confirmed
FINISHER_DELAY_FRAMES = 10
LIFE_MODULO = 15         # player+0x924: respawns so far, modulo 15


def encode_damage(damage, target, life, weapon_id=102, kind=3, attacker=0,
                  flags=DMG_FLAG_FINAL | DMG_FLAG_ATTR, vec=(0.0, 0.0, 0.0)):
    """target: victim's player index (0-7). attacker: the sender's own player index. life: victim's
    respawn count mod 15; the victim drops the event when it does not match (0x2657598)."""
    return struct.pack('>fbBhHH3f', damage, attacker, (flags & 3) | ((life % LIFE_MODULO) << 4),
                       target, weapon_id, kind, *vec)


def decode_damage(payload):
    damage, attacker, flags, target, weapon, kind, vx, vy, vz = struct.unpack('>fbBhHH3f', payload[:24])
    return {'damage': damage, 'attacker': attacker, 'flags': flags & 3, 'life': flags >> 4,
            'target': target, 'weapon': weapon, 'kind': kind, 'vec': (vx, vy, vz)}


# ------------------------------------------------------------------ weapons and bullets
@dataclass
class Weapon:
    """Parameter/NormalShot*.params values (Static.pack). Speeds per frame, times in frames."""
    name: str
    weapon_id: int            # Mush/WeaponInfo_Main.byaml Id, goes in the damage event
    bullet_kind: int          # element 2 'kind'
    damage_max: float
    damage_min: float
    damage_min_frame: int     # frames after the guide frame at which damage reaches damage_min
    guide_frame: int          # mGuideCheckCollisionFrame: full damage up to here
    init_vel: float
    straight_frames: int
    col_radius: float
    repeat_frames: int
    ink_consume: float
    ink_recover_stop: int
    move_speed: float         # walking speed while firing

SHOT_FIRST = Weapon('Shot_First', 102, 5, 0.28, 0.14, 15, 8, 22.0, 3, 2.0, 5, 0.005, 20, 0.72)    # Splattershot Jr.
SHOT_NORMAL = Weapon('Shot_Normal', 108, 5, 0.35, 0.175, 15, 8, 22.0, 4, 2.0, 6, 0.009, 20, 0.72)  # Splattershot (kind not confirmed)
WEAPONS = {w.name: w for w in (SHOT_FIRST, SHOT_NORMAL)}

# Flight after the straight phase, fitted to where 477 recorded shots landed (not read from code)
AIR_DRAG = 0.76           # horizontal speed multiplier per frame
MIN_SPEED = 2.0           # horizontal speed never drops below this
FALL_DRAG, FALL_ACCEL = 0.85, 0.545   # vy = vy * FALL_DRAG - FALL_ACCEL
BULLET_LIFE_FRAMES = 40

# The player's hit volume is a guess: a vertical capsule from the feet up
PLAYER_RADIUS = 5.0
PLAYER_HEIGHT = 14.0
SQUID_HEIGHT = 5.0


def bullet_damage(weapon, age_frames):
    """Damage of a bullet that has flown `age_frames` frames."""
    if age_frames <= weapon.guide_frame: return weapon.damage_max
    t = min(1.0, (age_frames - weapon.guide_frame) / weapon.damage_min_frame)
    return weapon.damage_max + (weapon.damage_min - weapon.damage_max) * t


def bullet_path(pos, vel, weapon=SHOT_FIRST, frames=BULLET_LIFE_FRAMES):
    """Yield (age, (x, y, z)) for ages 1..frames, from the element 2 event's position and velocity."""
    x, y, z = pos; vx, vy, vz = vel
    for age in range(1, frames + 1):
        if age > weapon.straight_frames:
            h = math.hypot(vx, vz)
            if h > 1e-6:
                k = max(h * AIR_DRAG, MIN_SPEED) / h
                vx *= k; vz *= k
            vy = vy * FALL_DRAG - FALL_ACCEL
        x += vx; y += vy; z += vz
        yield age, (x, y, z)


def segment_hits_player(p0, p1, feet, radius, height):
    """Does the segment p0-p1 pass within `radius` of the vertical line feet..feet+height?"""
    ax, ay, az = feet; top = ay + height
    dx, dy, dz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
    best = None
    for i in range(9):                       # 8 steps of at most 22/8 units: fine for radius >= 2
        t = i / 8.0
        x, y, z = p0[0] + dx * t, p0[1] + dy * t, p0[2] + dz * t
        cy = min(max(y, ay), top)
        d = math.sqrt((x - ax) ** 2 + (y - cy) ** 2 + (z - az) ** 2)
        if best is None or d < best: best = d
    return best <= radius


def incoming_threat(bullet, my_pos, weapon=SHOT_FIRST, radius=PLAYER_RADIUS + 2.0, height=PLAYER_HEIGHT):
    """Would this received bullet event (dict from events._unpack) pass through me? Returns the
    age in frames at which it does, or None. For the bot's own decisions only (dodging): the game
    does not let the victim decide hits."""
    prev = (bullet['x'], bullet['y'], bullet['z'])
    for age, p in bullet_path(prev, (bullet['vx'], bullet['vy'], bullet['vz']), weapon):
        if segment_hits_player(prev, p, my_pos, radius, height): return age
        prev = p
    return None


# ------------------------------------------------------------------ health
RECOVER_STOP_FRAMES = 45      # Player_Spec_DamageRecovery_Up: RecoverStopFrm_HP
RECOVER_FULL_FRAMES = 480     # RecoverFullFrm_HP
DEAD_AT = 1.0


class Health:
    """Damage taken, 0.0 (healthy) to 1.0 (dead). This is what state field d0 carries."""
    def __init__(self): self.damage = 0.0; self.since_hit = 10 ** 6
    def hit(self, amount):
        self.damage += amount; self.since_hit = 0
        return self.dead
    @property
    def dead(self): return self.damage >= DEAD_AT - 1e-6
    def tick(self, frames=1):
        self.since_hit += frames
        if self.damage > 0 and self.since_hit > RECOVER_STOP_FRAMES and not self.dead:
            self.damage = max(0.0, self.damage - frames / RECOVER_FULL_FRAMES)
    def reset(self): self.damage = 0.0; self.since_hit = 10 ** 6


# ------------------------------------------------------------------ the bot as a victim
# Death to respawn event. Recorded: 295.5 frames (591 clock units, 5 of 8 falls) for players in
# the starting gear, whose shirt has Quick Respawn. The bot shows the same gear (its player info
# is a replay of one of them), so it uses the same time for every kind of death. With no Quick
# Respawn the parameters (Dying_AroudFrm 90 + Dying_ChaseFrm 270) suggest about 386. Not known:
# whether a splat by ink takes longer than a fall.
RESPAWN_FRAMES_FALL = 296
RESPAWN_FRAMES_SPLAT = 296
RESPAWN_FRAMES_NO_GEAR = 386


class Victim:
    """The bot's own life. Feed it damage events; it says what to send.

        v = Victim(my_index, spawn_pos, spawn_facing)
        for element, payload in v.on_damage(value, sender_index, clock, my_pos): send
        for element, payload in v.tick(clock): send          # every frame or every state
        state.update(v.state_fields())                        # d0 and r13
        if v.dead: stay put, do not shoot; after a respawn move to v.spawn_pos
    """
    def __init__(self, index, spawn_pos, spawn_facing=(0.0, 1.0), rng=None):
        self.index = index; self.spawn_pos = tuple(spawn_pos); self.spawn_facing = spawn_facing
        self.health = Health(); self.life = 0; self.respawns = 0
        self.dead = False; self.respawn_at = None; self.invulnerable_until = None
        self.deaths = 0; self.killer = None; self.just_respawned = False
        self.rng = rng; self.last_clock = None; self.death_type = None

    def invulnerable(self, clock):
        return self.invulnerable_until is not None and ((self.invulnerable_until - clock) & 0xffffffff) < 0x80000000 \
            and self.invulnerable_until != clock

    def on_damage(self, payload, sender, clock, pos):
        """A received element 4 event from player `sender`. Returns [(element, payload)] to send."""
        d = decode_damage(payload)
        if d['target'] != self.index or self.dead: return []
        if d['life'] != self.life % LIFE_MODULO: return []      # aimed at an earlier life
        if self.invulnerable(clock): return []
        if not self.health.hit(d['damage']): return []
        # the game names the player index the event carries, not the clone it came on
        return self.die(clock, pos, PE_DEATH_ATTACK, attacker=d['attacker'] if 0 <= d['attacker'] < 8 else sender, hit_dir=d['vec'])

    def die(self, clock, pos, type=PE_DEATH_ATTACK, attacker=0, hit_dir=(0.0, 0.0, 0.0)):
        self.dead = True; self.deaths += 1; self.killer = attacker if type == PE_DEATH_ATTACK else None
        self.death_type = type
        frames = RESPAWN_FRAMES_SPLAT if type == PE_DEATH_ATTACK else RESPAWN_FRAMES_FALL
        self.respawn_at = (clock + frames * CLOCK_PER_FRAME) & 0xffffffff
        if type == PE_DEATH_ATTACK:
            seed = self.rng.getrandbits(32) if self.rng else (clock * 2654435761) & 0xffffffff
            ev = death_event(pos, attacker, hit_dir, seed)
        elif type == PE_DEATH_FALL: ev = fall_event(pos)
        else: ev = water_event(pos)
        return [(EL_PLAYER_EVENT, ev)]

    def tick(self, clock):
        """Call at least once per state record. Returns [(element, payload)] (the respawn event)."""
        frames = 0 if self.last_clock is None else ((clock - self.last_clock) & 0xffffffff) // CLOCK_PER_FRAME
        if frames or self.last_clock is None: self.last_clock = clock
        self.just_respawned = False
        if not self.dead:
            self.health.tick(min(frames, 60)); return []
        if ((clock - self.respawn_at) & 0xffffffff) >= 0x80000000: return []
        self.dead = False; self.respawn_at = None; self.health.reset()
        self.life = (self.life + 1) % LIFE_MODULO; self.respawns += 1; self.just_respawned = True
        self.invulnerable_until = (clock + RESPAWN_INVULNERABLE_FRAMES * CLOCK_PER_FRAME) & 0xffffffff
        # a real console sends type 3 after a splat and type 4 after a fall, from the same point (runs d1, d4)
        type = PE_RESPAWN_SPLAT if self.death_type == PE_DEATH_ATTACK else PE_RESPAWN
        return [(EL_PLAYER_EVENT, respawn_event(self.spawn_pos, self.spawn_facing, type))]

    def state_fields(self):
        """d0 = damage taken; r13 low two bits = respawn count (other consoles watch it change)."""
        return {'d0': min(self.health.damage, 3.99), 'r13': self.respawns & 3}


# ------------------------------------------------------------------ other players' lives
class LifeTracker:
    """Follows every other player's element 3 events: who is dead, and each one's life counter,
    which damage events aimed at them must carry."""
    def __init__(self): self.life = {}; self.dead = {}; self.kills_by = {}; self.invulnerable_until = {}

    def on_player_event(self, sender, payload, clock=0):
        e = decode_player_event(payload)
        if e['type'] in DEATH_TYPES:
            self.dead[sender] = True
            if e['type'] == PE_DEATH_ATTACK: self.kills_by[e['arg']] = self.kills_by.get(e['arg'], 0) + 1
        elif e['type'] in RESPAWN_TYPES:
            self.dead[sender] = False
            self.life[sender] = (self.life.get(sender, 0) + 1) % LIFE_MODULO
            self.invulnerable_until[sender] = clock + RESPAWN_INVULNERABLE_FRAMES * CLOCK_PER_FRAME
        return e

    def life_of(self, player): return self.life.get(player, 0)
    def is_dead(self, player): return self.dead.get(player, False)
    def can_hit(self, player, clock):
        return not self.is_dead(player) and clock >= self.invulnerable_until.get(player, 0)


# ------------------------------------------------------------------ the bot as an attacker
class Attacker:
    """Hit detection for the bot's own bullets.

        a = Attacker(my_index, SHOT_FIRST, lives)       # lives: a LifeTracker fed by on_event
        a.fire(pos, vel, clock)                         # the element 2 event's numbers
        for payload in a.step(clock, targets): send on element 4
            targets = {player_index: {'pos': (x, y, z) feet, 'squid': bool, 'damage': d0}}
            (enemies only: the game never sends damage for team mates)
    """
    def __init__(self, index, weapon=SHOT_FIRST, lives=None):
        self.index, self.weapon = index, weapon
        self.lives = lives or LifeTracker()
        self.bullets = []          # [age, pos, vel-state generator, fired clock]
        self.predicted = {}        # target -> (damage we think they have, clock of our last hit)
        self.finish = {}           # target -> clock at which to send the finisher
        self.last_clock = None; self.hits = 0

    def fire(self, pos, vel, clock):
        self.bullets.append({'pos': tuple(pos), 'path': bullet_path(pos, vel, self.weapon), 'clock': clock})

    def step(self, clock, targets):
        frames = 1 if self.last_clock is None else ((clock - self.last_clock) & 0xffffffff) // CLOCK_PER_FRAME
        if frames or self.last_clock is None: self.last_clock = clock
        out = []
        for _ in range(min(frames, 30)):
            keep = []
            for b in self.bullets:
                try: age, p = next(b['path'])
                except StopIteration: continue
                hit = None
                for t, info in targets.items():
                    if t == self.index or not self.lives.can_hit(t, clock): continue
                    h = SQUID_HEIGHT if info.get('squid') else PLAYER_HEIGHT
                    if segment_hits_player(b['pos'], p, info['pos'], PLAYER_RADIUS + self.weapon.col_radius, h):
                        hit = t; break
                if hit is None:
                    b['pos'] = p; keep.append(b); continue
                d = (p[0] - b['pos'][0], p[1] - b['pos'][1], p[2] - b['pos'][2])
                n = math.sqrt(sum(c * c for c in d)) or 1.0
                out.append(self._damage(hit, bullet_damage(self.weapon, age), tuple(c / n * 0.4 for c in d),
                                        targets[hit], clock))
            self.bullets = keep
        for t, due in list(self.finish.items()):
            if self.lives.is_dead(t) or t not in targets: del self.finish[t]; self.predicted.pop(t, None); continue
            if clock >= due:
                del self.finish[t]; self.predicted.pop(t, None)
                out.append(encode_damage(FINISHER_DAMAGE, t, self.lives.life_of(t), self.weapon.weapon_id, attacker=self.index))
        return out

    def _damage(self, target, amount, vec, info, clock):
        self.hits += 1
        have, when = self.predicted.get(target, (0.0, clock))
        if clock - when > 2 * CLOCK_PER_FRAME * 60: have = 0.0
        have = max(have, info.get('damage', 0.0)) + amount
        self.predicted[target] = (have, clock)
        if have >= DEAD_AT and target not in self.finish:
            self.finish[target] = clock + FINISHER_DELAY_FRAMES * CLOCK_PER_FRAME
        return encode_damage(amount, target, self.lives.life_of(target), self.weapon.weapon_id, attacker=self.index, vec=vec)

    def on_player_event(self, sender, payload, clock=0):
        """Pass every other player's element 3 event here (or to the shared LifeTracker)."""
        e = self.lives.on_player_event(sender, payload, clock)
        if e['type'] in DEATH_TYPES + RESPAWN_TYPES:
            self.finish.pop(sender, None); self.predicted.pop(sender, None)
        return e


# ------------------------------------------------------------------ self-test
def _selftest():
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'pia'))
    import events
    # element 4 seen live (bot run 4, host -> bot, clock 5828)
    live = bytes.fromhex('3e8f5c2900030001006600033ecbf3f5373e4000bc83c0cb')
    d = decode_damage(live)
    assert abs(d['damage'] - 0.28) < 1e-6 and d['target'] == 1 and d['weapon'] == 102 and d['life'] == 0 and d['flags'] == 3
    assert encode_damage(d['damage'], 1, 0, 102, d['kind'], d['attacker'], d['flags'], d['vec']) == live
    # element 3 payloads from the 1v1 capture and the bot logs
    fall = bytes.fromhex('c40b8b6042a45aeec3a678b40000000000000000000000000000000c02000000')
    resp = bytes.fromhex('c4110000431a0000c3e600003f7fffff80000000800000000078007704000000')
    water = bytes.fromhex('c346d1f8c20fb826438ee0f30000000000000000000000000000000001000000')
    e = decode_player_event(fall); assert e['type'] == PE_DEATH_FALL and e['value'] == 12 and fall_event(e['pos']) == fall
    e = decode_player_event(water); assert e['type'] == PE_DEATH_WATER and water_event(e['pos']) == water
    e = decode_player_event(resp); assert e['type'] == PE_RESPAWN and e['value'] == (120 << 16) | 119
    assert encode_player_event(e['type'], e['pos'], e['vec'], e['value'], e['arg']) == resp
    assert respawn_event((-580.0, 154.0, -460.0), (1.0, 0.0))[24:] == resp[24:]
    for p in (fall, resp, water, death_event((1.0, 2.0, 3.0), 1, (0.4, 0.0, 0.0), 0xdeadbeef)):
        rec = events.encode(dict(as_events_dict(p), index=0, clock=0))
        assert rec[26:] == p and len(rec) == 58
    # falloff and flight
    w = SHOT_FIRST
    assert bullet_damage(w, 1) == 0.28 and bullet_damage(w, 8) == 0.28 and abs(bullet_damage(w, 23) - 0.14) < 1e-9
    assert abs(bullet_damage(w, 15.5) - 0.21) < 1e-9 and bullet_damage(w, 99) == 0.14
    path = dict(bullet_path((0.0, 10.0, 0.0), (22.0, 1.9, 0.0), w))
    assert 130 < path[14][0] < 136 and -2.5 < path[14][1] < 2.5, path[14]     # recorded: 132.5 out when 10 lower, frame 14
    assert 144 < path[21][0] < 151 and 165 < path[32][0] < 173
    # victim: four close hits splat, an old life's event is ignored, respawn comes back invulnerable
    v = Victim(1, (580.0, 154.0, 460.0), (-1.0, 0.0)); pos = (10.0, 50.0, 20.0); out = []
    assert v.on_damage(encode_damage(0.28, 0, 0), 0, 1000, pos) == []          # not aimed at us
    assert v.on_damage(encode_damage(0.28, 1, 3), 0, 1000, pos) == []          # wrong life
    for i in range(4): out = v.on_damage(encode_damage(0.28, 1, 0), 0, 1000 + 10 * i, pos)
    assert v.dead and len(out) == 1 and out[0][0] == EL_PLAYER_EVENT
    e = decode_player_event(out[0][1]); assert e['type'] == PE_DEATH_ATTACK and e['arg'] == 0 and e['pos'] == pos
    # live, run d1: a real console's death and respawn after the bot's damage events
    e = decode_player_event(bytes.fromhex('c2b48c0142a51de942018644bbb92a803c5bc994bd7281cf6a79daea00000000')); assert e['type'] == PE_DEATH_ATTACK
    assert v.tick(1030 + 2 * RESPAWN_FRAMES_SPLAT - 2) == []
    out = v.tick(1030 + 2 * RESPAWN_FRAMES_SPLAT)
    assert not v.dead and v.life == 1 and decode_player_event(out[0][1])['type'] == PE_RESPAWN_SPLAT
    assert v.state_fields() == {'d0': 0.0, 'r13': 1}
    assert v.on_damage(encode_damage(0.28, 1, 1), 0, 1030 + 2 * RESPAWN_FRAMES_SPLAT + 100, pos) == [] and v.health.damage == 0
    assert v.on_damage(encode_damage(0.28, 1, 1), 0, 1030 + 2 * RESPAWN_FRAMES_SPLAT + 240, pos) == [] and v.health.damage > 0
    # health comes back: nothing for 45 frames, then 1/480 per frame
    h = Health(); h.hit(0.56); h.tick(45); assert h.damage == 0.56
    h.tick(48); assert abs(h.damage - 0.46) < 1e-9
    h.tick(480); assert h.damage == 0.0
    # attacker: a target 60 units ahead is hit on frame 3 for full damage; the 4th hit arms the finisher
    lives = LifeTracker(); a = Attacker(1, w, lives); tg = {0: {'pos': (60.0, 0.0, 0.0), 'damage': 0.0}}
    sent = []; clock = 0
    for shot in range(4):
        a.fire((0.0, 10.0, 0.0), (22.0, 0.0, 0.0), clock)
        for _ in range(5):
            clock += 2; sent += a.step(clock, tg)
    assert len(sent) == 4 and all(abs(decode_damage(s)['damage'] - 0.28) < 1e-6 and decode_damage(s)['target'] == 0 and decode_damage(s)['attacker'] == 1 for s in sent)
    for _ in range(12): clock += 2; sent += a.step(clock, tg)
    assert len(sent) == 5 and abs(decode_damage(sent[4])['damage'] - FINISHER_DAMAGE) < 1e-5
    a.fire((0.0, 10.0, 0.0), (22.0, 0.0, 0.0), clock)                          # a miss: target is 40 to the side
    for _ in range(40): clock += 2; assert a.step(clock, {0: {'pos': (60.0, 0.0, 40.0)}}) == []
    # the victim's death event cancels the finisher; its respawn bumps the life the next event carries
    a.predicted[0] = (0.9, clock); a.fire((0.0, 10.0, 0.0), (22.0, 0.0, 0.0), clock)
    for _ in range(5): clock += 2; sent += a.step(clock, tg)
    assert 0 in a.finish
    a.on_player_event(0, death_event((60.0, 0.0, 0.0), 1), clock); assert 0 not in a.finish and lives.is_dead(0)
    a.on_player_event(0, respawn_event((0.0, 0.0, 0.0), (1.0, 0.0)), clock); assert lives.life_of(0) == 1
    a.fire((0.0, 10.0, 0.0), (22.0, 0.0, 0.0), clock)
    for _ in range(5): clock += 2; assert a.step(clock, tg) == []               # invulnerable for 120 frames
    clock += 400; a.fire((0.0, 10.0, 0.0), (22.0, 0.0, 0.0), clock); got = []
    for _ in range(5): clock += 2; got += a.step(clock, tg)
    assert len(got) == 1 and decode_damage(got[0])['life'] == 1
    assert incoming_threat({'x': 0.0, 'y': 10.0, 'z': 0.0, 'vx': 22.0, 'vy': 0.0, 'vz': 0.0}, (60.0, 0.0, 0.0)) == 3
    assert incoming_threat({'x': 0.0, 'y': 10.0, 'z': 0.0, 'vx': 22.0, 'vy': 0.0, 'vz': 0.0}, (60.0, 0.0, 40.0)) is None
    print('damage.py self-test ok')


if __name__ == '__main__':
    _selftest()
