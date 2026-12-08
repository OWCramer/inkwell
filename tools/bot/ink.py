"""Ink tank, squid form and swimming for bots (Splatoon 2.12.1). See NOTES-damage.md for the evidence.

    tank = Tank(SHOT_FIRST_INK)          # per-shot cost and refill delay of the weapon
    if tank.shoot(): fire                # False when the tank cannot pay for a shot
    tank.tick(4, submerged=swimming)     # once per state record (4 frames)
    state.update(state_fields(SWIM, ink=tank.level, ...))

Player state record fields this module fills (names from tools/pia/state.py):
    d1   ink tank, 0.0 to 1.0                      d0   damage taken, 0.0 to 1.0 (see damage.py)
    r27  action flags (squid, swimming, firing)    r15  weapon flags (trigger, shot counter)
    r13  respawn counter (low 2 bits)              r7   special gauge, 0 to 100
    r8   frames in the air, capped at 255          r6   index of the object the player stands on
"""
from dataclasses import dataclass

# ------------------------------------------------------------------ speeds (units per frame)
WALK_SPEED = 0.96            # Player_Spec_HumanMove_Up: MoveVel_Human_Low
SWIM_SPEED = 1.92            # Player_Spec_SquidMove_Up: MoveVel_Stealth_Low (recorded median 1.92)
SWIM_SPEED_HEAVY = 1.728     # MoveVel_Stealth_BigWeapon_Low
FIRING_WALK_SPEED = 0.72     # the weapon's mMoveSpeed (Splattershot Jr. and Splattershot)

# ------------------------------------------------------------------ tank
RECOVER_FULL_FRAMES_INK = 180.0     # Player_Spec_InkRecovery_Up: RecoverFullFrm_Ink_Low (submerged in own ink)
RECOVER_FULL_FRAMES_OUT = 600.0     # standing, walking or a squid on bare ground (recorded: 7/1024 per 4 frames)


@dataclass
class WeaponInk:
    consume: float           # mInkConsume: tank fraction per shot
    recover_stop: int        # mInkRecoverStop: frames after a shot before the tank refills
    repeat_frames: int       # mRepeatFrame: frames between shots

SHOT_FIRST_INK = WeaponInk(0.005, 20, 5)     # Splattershot Jr. (bullet kind 5 in the captures)
SHOT_NORMAL_INK = WeaponInk(0.009, 20, 6)    # Splattershot


class Tank:
    def __init__(self, weapon=SHOT_FIRST_INK, recover_full_frames=RECOVER_FULL_FRAMES_INK, consume_rate=1.0):
        """recover_full_frames: 180 with no Ink Recovery Up, 99 with the most.
        consume_rate: 1.0 with no Ink Saver (Main), 0.55 with the most."""
        self.weapon = weapon; self.level = 1.0; self.since_shot = 10 ** 6
        self.in_ink_rate = 1.0 / recover_full_frames; self.out_rate = 1.0 / RECOVER_FULL_FRAMES_OUT
        self.cost = weapon.consume * consume_rate

    def can_shoot(self): return self.level >= self.cost - 1e-9
    def shoot(self):
        if not self.can_shoot(): return False
        self.level = max(0.0, self.level - self.cost); self.since_shot = 0
        return True
    def tick(self, frames=1, submerged=False):
        for _ in range(frames):
            self.since_shot += 1
            if self.since_shot > self.weapon.recover_stop and self.level < 1.0:
                self.level = min(1.0, self.level + (self.in_ink_rate if submerged else self.out_rate))
    def refill(self): self.level = 1.0; self.since_shot = 10 ** 6
    def shots_left(self): return int(self.level / self.cost + 1e-9)
    def frames_to_full(self, submerged=True):
        return (1.0 - self.level) / (self.in_ink_rate if submerged else self.out_rate)


# ------------------------------------------------------------------ state flags
# r27 (27 bits), from the writer at 0x26579c8 and the reader at 0x2655de4
R27_SQUID = 0x2              # squid form (state id in the squid set, 0x2631440)
R27_FIRE_A = 0x4             # trigger timer (player+0x1d0); with the next two = firing the main weapon
R27_FIRE_B = 0x8             # second trigger timer (player+0x1d4); not seen with the shooter
R27_SHOT_L = 0x40            # shot timers (player+0x4a0, +0x4a8); the reader holds them 30 frames
R27_SHOT_R = 0x80
R27_SPECIAL = 0x100          # special weapon in use (0x262d4e8)
R27_IN_INK = 0x800           # squid submerged in own ink: full swim speed, fast refill, hidden
R27_BASE = 0x3000            # bits 12-13: always 3 in every recorded state (a level, 3 = none)
R27_GROUND_SHIFT = 14        # bits 14-16 (player+0x8a8): 1 and 5 show up in the air, 4 on some ground
R27_JUMP_SHIFT = 17          # bits 17-18 (player+0x5b0): 1 to 3 around jumps
R27_FIRING = R27_FIRE_A | R27_SHOT_L | R27_SHOT_R        # 0xc4

# r15 (15 bits), from 0x26a1174
R15_TRIGGER = 0x8            # main weapon trigger held
R15_IDLE_MODE = 0x100        # bits 8-11: weapon mode; 1 when not firing, 0 while firing (shooter)
R15_SHOT_SHIFT = 12          # bits 12-14: shots fired modulo 7 (the spread pattern position)

HUMAN, SQUID, SWIM = 'human', 'squid', 'swim'


def state_fields(form=HUMAN, firing=False, shots=0, ink=1.0, damage=0.0, respawns=0,
                 special=0.0, air_frames=0):
    """Fields of the player state record for a bot in this situation. Merge over the template
    (dict.update), then set position, velocity, facing and yaw as before.

    form: HUMAN, SQUID (squid on bare ground or in the air) or SWIM (squid submerged in own ink).
    shots: main weapon shots fired so far (only read while firing).
    special: gauge 0.0-1.0.  air_frames: frames since the feet left the ground, 0 on the ground.
    """
    r27 = R27_BASE; r15 = R15_IDLE_MODE
    if form in (SQUID, SWIM): r27 |= R27_SQUID
    if form == SWIM: r27 |= R27_IN_INK
    if firing and form == HUMAN:
        r27 |= R27_FIRING
        r15 = R15_TRIGGER | ((shots % 7) << R15_SHOT_SHIFT)
    return {'r27': r27, 'r15': r15, 'r13': respawns & 3, 'r9': 0, 'r6': 0, 'c': 0.0,
            'r7': 100 if special >= 1.0 else max(0, min(99, int(special * 100))),
            'r8': max(0, min(255, int(air_frames))),
            'd0': max(0.0, min(3.99, damage)), 'd1': max(0.0, min(1.0, ink))}


def describe(state):
    """Read the same fields back from a decoded state (for logs and for watching other players)."""
    r27, r15 = state['r27'], state['r15']
    return {'squid': bool(r27 & R27_SQUID), 'swimming': bool(r27 & R27_IN_INK),
            'firing': bool(r15 & R15_TRIGGER), 'special_active': bool(r27 & R27_SPECIAL),
            'shot_step': (r15 >> R15_SHOT_SHIFT) & 7, 'ink': state['d1'], 'damage': state['d0'],
            'special': state['r7'] / 100.0, 'respawns': state['r13'] & 3, 'air_frames': state['r8'],
            'on_object': state['r6'], 'ground': (r27 >> R27_GROUND_SHIFT) & 7, 'jump': (r27 >> R27_JUMP_SHIFT) & 3}


def ripple_event(pos, vel, team, player_index=0):
    """The effect-only paint event (element 1, type 6) real players send every frame or two while
    they move through their own ink: at the feet, radius 6, dx/dz = velocity. Optional for a bot:
    the receiver puts it in a separate queue (0x244ee58) and it paints nothing."""
    return {'element': 1, 'type': 6, 'owner': 0, 'team': team, 'object': 254, 'face': 4,
            'x': pos[0], 'y': pos[1], 'z': pos[2], 'radius': 6.0, 'dx': vel[0], 'dz': vel[2],
            'scale': 1.0, 'angle': 0, 'variant': 0}


# ------------------------------------------------------------------ self-test
def _selftest():
    t = Tank()
    n = 0
    while t.shoot(): n += 1
    assert n == 200 and t.level < 0.005, (n, t.level)                 # 0.005 per shot
    t.tick(20); assert t.level < 0.005                                # mInkRecoverStop
    t.tick(180, submerged=True); assert abs(t.level - 1.0) < 0.01     # 3 s in ink
    t = Tank(); [t.shoot() for _ in range(100)]; t.tick(20)
    t.tick(300); assert abs(t.level - 1.0) < 0.01                     # half a tank in 5 s out of ink
    t = Tank(SHOT_NORMAL_INK); assert t.shots_left() == 111
    # one burst as recorded: a shot every 5 frames loses 0.001 per frame
    t = Tank(); f = 0
    for f in range(1, 101):
        if f % 5 == 0: t.shoot()
        t.tick(1)
    assert abs(t.level - 0.9) < 1e-9
    # flag words seen in the 1v1 capture
    assert state_fields(HUMAN)['r27'] == 0x3000 and state_fields(HUMAN)['r15'] == 0x100
    assert state_fields(HUMAN, firing=True, shots=1)['r27'] == 0x30c4
    assert state_fields(HUMAN, firing=True, shots=1)['r15'] == 0x1008
    assert state_fields(HUMAN, firing=True, shots=13)['r15'] == 0x6008
    assert state_fields(SQUID)['r27'] == 0x3002 and state_fields(SWIM)['r27'] == 0x3802
    assert state_fields(SWIM, firing=True)['r15'] == 0x100            # a squid cannot fire
    s = state_fields(SWIM, ink=0.5, damage=0.28, respawns=5, special=0.47, air_frames=0)
    d = describe(s)
    assert d['squid'] and d['swimming'] and not d['firing'] and d['respawns'] == 1 and d['special'] == 0.47
    assert state_fields(special=1.0)['r7'] == 100 and state_fields(air_frames=999)['r8'] == 255
    print('ink.py self-test ok')


def _replay(path, clone_id):
    """Check the tank model against a capture: python ink.py <capture.log[.gz]> <clone id, e.g. d1>.
    Replays one player's shots and flags through Tank and compares with the level they reported."""
    import gzip, os, struct, sys, zlib
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'pia'))
    import pia, state as statelib
    rows = []; shots = 0
    for line in (gzip.open(path, 'rt') if path.endswith('.gz') else open(path)):
        f = line.split()
        if len(f) < 6 or f[1] != 'S' or not f[5].startswith('32ab9864'): continue
        for m in pia.parse_packet(bytes.fromhex(f[5]))[1]:
            p = m['payload']
            if m['ptype'] != 0x2400 or len(p) < 12 or p[1] != pia.CL_DATA: continue
            if struct.unpack_from('>I', p, 8)[0] != clone_id: continue
            for r in pia.parse_records(zlib.decompressobj().decompress(p[12:])):
                if r['kind'] == 0x30 and r.get('op') == 'event' and r['element'] == 2: shots += 1
                elif r['kind'] == 0x10 and r['element'] == 0 and len(r['raw']) == 60:
                    rows.append((statelib.decode(r['raw']), shots)); shots = 0
    # the recorded players wore the starting headgear (Ink Recovery Up): 152 frames, not 180
    best = None
    for full in (180.0, 152.0):
        t = Tank(recover_full_frames=full); err = []; prev = None
        for s, n in rows:
            if prev is not None:
                frames = ((s['frame'] - prev['frame']) & 0xffff) // 2
                if frames > 16 or s['d1'] >= 0.999 and prev['d1'] < 0.9:      # a gap, or a respawn refill
                    t.level = s['d1']; t.since_shot = 10 ** 6
                else:
                    for _ in range(n): t.shoot()
                    t.tick(frames, submerged=bool(prev['r27'] & R27_IN_INK))
                    err.append(abs(t.level - s['d1']))
                    if err[-1] > 0.05: t.level = s['d1']
            prev = s
        err.sort()
        print('refill in %3.0f frames: %d states, tank error median %.4f, 95%% %.4f, max %.4f'
              % (full, len(err), err[len(err) // 2], err[int(len(err) * 0.95)], err[-1]))


if __name__ == '__main__':
    import sys
    _selftest()
    if len(sys.argv) > 2: _replay(sys.argv[1], int(sys.argv[2], 16))
