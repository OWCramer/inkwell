#!/usr/bin/env python3
"""bot.py: a CPU-only bot player. Signs in, joins a Regular Battle session a real player hosts,
connects to the host over Pia, sits in the lobby, plays the battle (walks, shoots, paints) and
leaves cleanly on Ctrl-C / SIGTERM or after --matches battles.

    python bot.py --manifest https://<pod>-8790.proxy.runpod.net/manifest.json \
        --wua Splatoon.wua --update "<launcher titles dir>/0005000e10176900"

Needs nintendoclients (NEX) and zstandard (reading the .wua). nexjoin.py does the NEX part,
peer.py the Pia part, stage.py/nav.py/brain.py the map and the movement. See NOTES-live.md.
"""
import argparse, asyncio, logging, math, os, random, signal, socket, struct, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'pia'))

import nexjoin
from nexjoin import log
from nintendo.nex import authentication, backend, common, matchmaking, nattraversal, secure, settings
import pia, peer as peerlib, state as statelib, events as eventlib

# Lobby message stage byte -> stage file. Only values seen live are listed; anything else is
# found by matching the host's spawn position against every stage's respawn points.
STAGE_BYTES = {0x0b: 'Fld_Pivot00', 0x05: 'Fld_SeaPlant00'}
# Mush/MapInfo.byaml ids. The match info event (clone 1 element 3) carries this id at offset 4.
STAGE_IDS = {0: 'Fld_Crank00', 1: 'Fld_Warehouse00', 2: 'Fld_SeaPlant00', 3: 'Fld_UpDown00', 4: 'Fld_SkatePark00',
             5: 'Fld_Athletic00', 6: 'Fld_Amida00', 7: 'Fld_Maze00', 8: 'Fld_Tuzura00', 9: 'Fld_Ruins00',
             10: 'Fld_Kaisou00', 11: 'Fld_Jyoheki00', 12: 'Fld_Pivot00', 13: 'Fld_Office00', 14: 'Fld_Quarry00',
             15: 'Fld_Hiagari00'}

# What the game sends on the player clone before the battle starts (not a real position).
IDLE_STATE = bytes.fromhex('000c009d170002b0003c0078003c001e000f80071e78e00120000680001800024000000040000400000000022000030080000000')
WALK = dict(r6=0, r7=0, r8=0, r9=0, r27=0x13002, r15=0x1100, r13=1)      # walking, weapon lowered
FIRE = dict(r6=0, r7=0, r8=0, r9=0, r27=0x30c4, r15=0x2008, r13=3)       # walking and firing
DEAD = dict(r6=0, r7=0, r8=0, r9=0, r27=0x17002, r15=0x1100, r13=1)      # seen while dead
RESPAWN_CLOCK = 592           # clone clock units between death and respawn (capture: 591-633)
HIT_RADIUS = 9.0              # how close a bullet's path must pass to count as a hit
HITS_TO_DIE = 3


PAINTABLE = 0x40              # collision flag of floors that take ink


class PaintableGround:
    """What the Shooter aims paint at: the floor under a point, only where it takes ink."""
    def __init__(self, ground): self.ground = ground
    def floor_below(self, x, y, z, step=8.0):
        f = self.ground.floor_below(x, y, z, step)
        return f if f and f[1] & PAINTABLE else None


class BotApp(peerlib.App):
    def __init__(self, args, rng, log=log):
        self.args, self.rng, self.log = args, rng, log
        self.game = None
        self.respawns = {}            # stage name -> [respawn dicts]
        self.stages = {}              # stage name -> (Stage, NavGrid)
        self.loading = set()
        self.matches = 0
        self.done = asyncio.Event()
        self.ask_probes = self.nat_flush = None
        self.reset()

    def reset(self):
        self.stage_name = None
        self.host_pos = None
        self.first_pos = {}           # station -> first real position seen
        self.host_hash = None
        self.hash_sent = False
        self.spawn = None             # (x, y, z), (fx, fz), team
        self.walker = self.shooter = None
        self.next_state = 0
        self.later = []               # [(due clock, element, payload)]
        self.sent = {1: 0, 2: 0, 3: 0}
        self.host_events = {1: 0, 2: 0, 3: 0}
        self.other_events = {1: 0, 2: 0, 3: 0}
        self.hits = []
        self.dead_until = None
        self.deaths = 0
        self.finished = False
        self.result_sent = False
        self.host_result = None
        self.states_sent = 0
        self.battle_end_clock = None

    # ---------------------------------------------------------------- stage data

    def load_game(self):
        import stage as stagelib
        from formats import sarc, byml
        t = time.time()
        self.stagelib = stagelib
        self.game = stagelib.GameFiles(self.args.wua, self.args.update)
        static = sarc.sarc(stagelib._unyaz(self.game.read('content/Pack/Static.pack')))
        for name in static.keys():
            if name.startswith('Map/Fld_') and name.endswith('_Vss.szs'):
                st = name[4:-8]
                lay = byml.byml(sarc.sarc(stagelib._unyaz(static[name]))['%s_Vss.byaml' % st])
                self.respawns[st] = [
                    {'team': o.get('Team'), 'pos': tuple(o['Translate'][k] for k in 'XYZ'), 'rot_y': o['Rotate']['Y']}
                    for o in lay['Objs'] if o.get('UnitConfigName') == 'RespawnPos']
        self.log('stage data: respawn points of %d stages read in %.1f s' % (len(self.respawns), time.time() - t))

    def load_stage(self, name):
        """Collision and walk grid of one stage (a few seconds; run in a thread)."""
        SafeGrid = self.make_safe_grid()
        t = time.time()
        st = self.stagelib.Stage(self.game, name)
        xs = [v[0] for tri in st.triangles for v in tri[:3]]; zs = [v[2] for tri in st.triangles for v in tri[:3]]
        grid = SafeGrid(st.ground, ((min(xs), min(zs)), (max(xs), max(zs))))
        grid.ground = st.ground
        self.stages[name] = (st, grid)
        self.log('stage %s: %d triangles, %d walk cells, loaded in %.1f s' % (name, len(st.triangles), len(grid.nodes), time.time() - t))

    def make_safe_grid(self):
        import nav
        class SafeGrid(nav.NavGrid):
            """Walk only on paintable floor (collision flag 0x40: every floor real players painted or
            stood on in the live matches had it; roofs and scenery around the stage do not), plus
            anything close to the spawn point so the bot can step off the spawn pad."""
            ground = None; spawn = None; _ok = None
            def ok(self, n):
                if self._ok is None: self._ok = {}
                v = self._ok.get(n)
                if v is None:
                    x, y, z = self.nodes[n]
                    v = any(abs(h - y) < 0.01 and f & PAINTABLE for h, f in self.ground.heights(x, z))
                    if not v and self.spawn is not None:
                        v = math.hypot(x - self.spawn[0], z - self.spawn[2]) < 45 and abs(y - self.spawn[1]) < 12
                    self._ok[n] = v
                return v
            def neighbours(self, n):
                for m, w in super().neighbours(n):
                    if self.ok(m): yield m, w
        return SafeGrid

    def want_stage(self, name):
        if self.game is None or name in self.stages or name in self.loading: return
        self.loading.add(name)
        loop = asyncio.get_event_loop()
        fut = loop.run_in_executor(None, self.load_stage, name)
        fut.add_done_callback(lambda f: (self.loading.discard(name), f.exception() and self.log('stage %s failed to load: %r' % (name, f.exception()))))

    def match_stage(self, pos):
        """(stage, respawn) whose respawn point is nearest to a player's spawn position."""
        best = None
        for name, rs in self.respawns.items():
            for r in rs:
                d = math.dist(pos, (r['pos'][0], r['pos'][1] + 4, r['pos'][2]))
                if best is None or d < best[0] or (d == best[0] and name == self.stage_name): best = (d, name, r)
        return best

    # ---------------------------------------------------------------- peer callbacks

    def on_joined(self, p):
        self.log('in the mesh as station %d; host %r' % (p.index, getattr(p, 'host_name', '?')))
        if self.nat_flush: self.nat_flush()

    def on_stations(self, p, links):
        """Stations that were in the mesh before us: have NEX tell each of them to probe us, then the
        peer sends them its connect request (as a real joiner does)."""
        if self.ask_probes: asyncio.ensure_future(self.ask_probes(links))

    def on_lobby(self, p, d):
        if d['decided']:
            self.log('match decided: stage byte %#x (%s)' % (d['stage'], STAGE_BYTES.get(d['stage'], 'not seen before')))
            self.info_stage = None
            self.info_teams = None

    def on_phase(self, p, phase):
        if phase == 13 and self.finished:
            self.matches += 1
            self.log('match %d over' % self.matches)
            if self.args.matches and self.matches >= self.args.matches:
                asyncio.get_event_loop().call_later(3.0, self.done.set)

    def team_of(self, station):
        """Team (the stage file's respawn Team index) of a station, from the match info event: its
        u16 at offset 12 has one bit per station index, set = team 1 (NOTES-multi.md)."""
        t = getattr(self, 'info_teams', None)
        return None if t is None else (t >> station) & 1

    def on_battle_clones(self, p):
        self.reset()
        self.stage_name = getattr(self, 'info_stage', None) or STAGE_BYTES.get(p.stage_id)
        team = self.team_of(p.index)
        pts = [r for r in self.respawns.get(self.stage_name, []) if r['team'] == team]
        if pts:
            # one respawn point per player: take them in station order within the team
            mates = sorted(s['index'] for s in p.stations if self.team_of(s['index']) == team) or [p.index]
            mine = pts[mates.index(p.index) % len(pts)] if p.index in mates else pts[0]
            a = math.radians(mine['rot_y'])
            # teammates sharing a point stand side by side, 10 units apart, like the game spreads its players
            k = mates.index(p.index) if p.index in mates else 0
            side = ((k + 1) // 2) * (10.0 if k % 2 else -10.0)
            self.spawn = ((mine['pos'][0] + math.cos(a) * side, mine['pos'][1] + 4.0, mine['pos'][2] - math.sin(a) * side),
                          (math.sin(a), math.cos(a)), team)
            self.want_stage(self.stage_name)
            self.log('match info: teams bitmap %#x, stations %s: the bot (station %d) is on team %d of %s, spawns at %s'
                % (self.info_teams, [s['index'] for s in p.stations], p.index, team, self.stage_name, tuple(round(v) for v in self.spawn[0])))

    def on_battle_closed(self, p):
        self.log('battle over: sent %d states, %d bullets, %d paint events, %d unacknowledged; host sent %d bullets, %d paint; '
            'other stations %d bullets, %d paint; bot died %d times'
            % (self.states_sent, self.sent[2], self.sent[1], self.unacked(p), self.host_events[2], self.host_events[1],
               self.other_events[2], self.other_events[1], self.deaths))

    def unacked(self, p):
        c = p.send_clones.get(0xd1 + p.index)
        return len(c.unacked) if c else 0

    def on_reliable(self, p, cid, el, value, station, clock):
        if cid == 0xd1 + p.host_index and el == 9:
            self.host_hash = value
            self.log('host data-file hash %s: sending the same' % value.hex())

    def on_unreliable(self, p, cid, el, clock, value):
        if not 0xd1 <= cid < 0xdb or cid == 0xd1 + p.index or el != 0 or len(value) != 52: return
        s = statelib.decode(b'\x10\x3c' + struct.pack('>HI', 0, clock) + value)
        if s['r6'] != 0: return                     # the placeholder before the intro
        pos = (s['px'], s['py'], s['pz'])
        st = cid - 0xd1
        if st not in self.first_pos:
            self.first_pos[st] = pos
            m = self.match_stage(pos)
            self.log('station %d spawned at %s: %s team %s (%.0f from the respawn point); match info says team %s'
                % (st, tuple(round(v) for v in pos), m[1], m[2]['team'], m[0], self.team_of(st)))
        if cid != 0xd1 + p.host_index: return
        self.host_state = s
        if self.host_pos is None:
            self.host_pos = pos
            if self.spawn is None: self.pick_spawn(p, pos)
        self.host_now = pos

    def on_event(self, p, cid, el, index, station, clock, value):
        h = p.host_index
        if 0xd1 <= cid < 0xdb and cid != 0xd1 + p.index:
            if cid == 0xd1 + h: self.host_events[el] = self.host_events.get(el, 0) + 1
            else: self.other_events[el] = self.other_events.get(el, 0) + 1
            enemy = self.spawn is None or self.team_of(cid - 0xd1) != self.spawn[2] or self.team_of(cid - 0xd1) is None
            if el == 2 and len(value) == 19 and self.walker and enemy and not self.args.immortal:
                self.check_hit(p, eventlib._unpack(eventlib.ELEMENT2, value), clock)
            elif el == 3:
                self.log('station %d event 3 (death/respawn): %s' % (cid - 0xd1, value.hex()))
        elif cid == 0xc9 + h and el == 0:
            self.host_result = value
            self.log('host result event: %s' % value.hex())
        elif cid == 1 and el == 3:
            self.log('match info event: %s' % value.hex())
            name = STAGE_IDS.get(struct.unpack_from('>H', value, 4)[0]) if len(value) >= 6 else None
            if name:
                self.log('match info: stage id %d = %s' % (struct.unpack_from('>H', value, 4)[0], name))
                self.info_stage = name
                self.want_stage(name)
            if len(value) >= 14: self.info_teams = struct.unpack_from('>H', value, 12)[0]
        elif cid == 0xc8:
            self.log('battle start event (clone 0xc8 element %d): %s' % (el, value.hex()))
        else:
            self.log('event on clone %#x element %d: %s' % (cid, el, value.hex()))

    # ---------------------------------------------------------------- playing

    def pick_spawn(self, p, host_pos):
        d, name, r = self.match_stage(host_pos)
        if d > 60:
            self.log('host spawned at %s: no respawn point within 60 units (nearest %s, %.0f away); the bot stays put'
                % (tuple(round(v) for v in host_pos), name, d))
            return
        if self.stage_name != name:
            self.log('stage found from the host spawn: %s (stage byte %s): add it to STAGE_BYTES' % (name, p.stage_id is not None and hex(p.stage_id)))
        self.stage_name = name
        self.want_stage(name)
        mirror = (-r['pos'][0], r['pos'][1], -r['pos'][2])
        others = [o for o in self.respawns[name] if o['team'] != r['team']] or self.respawns[name]
        mine = min(others, key=lambda o: math.dist(o['pos'], mirror))
        a = math.radians(mine['rot_y'])
        self.spawn = ((mine['pos'][0], mine['pos'][1] + 4.0, mine['pos'][2]), (math.sin(a), math.cos(a)), mine['team'])
        self.log('host spawn %s is team %s of %s; bot spawns at %s, team %s'
            % (tuple(round(v) for v in host_pos), r['team'], name, tuple(round(v) for v in self.spawn[0]), mine['team']))

    def make_walker(self, p):
        import brain
        st, grid = self.stages[self.stage_name]
        pos, facing, team = self.spawn
        f = st.ground.floor_below(pos[0], pos[1] + 5, pos[2])
        start = (pos[0], f[0] if f else pos[1], pos[2])
        grid.spawn = start; grid._ok = None
        w = brain.Walker(grid, dict(WALK), start, self.rng)
        w.nav_ground = st.ground
        w.facing = facing
        self.walker = w
        self.shooter = brain.Shooter(w, PaintableGround(st.ground), p.index, team or 0, self.rng)
        self.log('bot walking from %s on %s' % (tuple(round(v) for v in start), self.stage_name))

    def state_value(self, fields):
        return statelib.encode(fields, 0)[8:]

    def moving_state(self, firing, flags=None):
        w = self.walker
        s = dict(flags or (FIRE if firing else WALK))
        s.update(px=w.pos[0], py=w.pos[1], pz=w.pos[2], a0=w.vel[0], a1=w.vel[1], a2=w.vel[2],
                 v0=0.0, v1=1.0, v2=0.0, w0=w.facing[0], w1=0.0, w2=w.facing[1],
                 yaw=int(round(math.atan2(w.facing[0], w.facing[1]) / (2 * math.pi) * 2**32)) & 0xffffffff, d1=w.ink)
        return self.state_value(s)

    def standing_state(self, pos, facing, flags):
        s = dict(flags)
        s.update(px=pos[0], py=pos[1], pz=pos[2], v0=0.0, v1=1.0, v2=0.0, w0=facing[0], w1=0.0, w2=facing[1],
                 yaw=int(round(math.atan2(facing[0], facing[1]) / (2 * math.pi) * 2**32)) & 0xffffffff, d1=1.0)
        return self.state_value(s)

    def check_hit(self, p, b, clock):
        """Did a host bullet pass close to the bot? (Damage rules are not known: three near passes
        within 3 s count as a splat.)"""
        if self.dead_until is not None: return
        w = self.walker
        ox, oy, oz = b['x'] - w.pos[0], b['y'] - (w.pos[1] + 6), b['z'] - w.pos[2]
        vx, vy, vz = b['vx'], b['vy'], b['vz']
        vv = vx * vx + vy * vy + vz * vz
        if vv < 1: return
        t = max(0.0, min(8.0, -(ox * vx + oy * vy + oz * vz) / vv))      # frames of flight, at most 8
        d = math.sqrt((ox + vx * t) ** 2 + (oy + vy * t) ** 2 + (oz + vz * t) ** 2)
        if d > HIT_RADIUS: return
        now = time.monotonic()
        self.hits = [h for h in self.hits if now - h < 3.0] + [now]
        if len(self.hits) >= HITS_TO_DIE: self.die(p)

    def die(self, p):
        w = self.walker
        self.deaths += 1; self.hits = []
        ck = p.clock()
        self.dead_until = ck + RESPAWN_CLOCK
        self.dead_pos = tuple(w.pos); self.dead_facing = w.facing
        ev = {'element': 3, 'index': 0, 'clock': 0, 'x': w.pos[0], 'y': w.pos[1] + 7.0, 'z': w.pos[2], 'fx': 0.0, 'fy': 0.0, 'fz': 0.0,
              'timer': 0, 'cause': 0, 'what': 12, 'end': b'\x02\x00\x00\x00'}
        p.send_events(0xd1 + p.index, 3, [eventlib.encode(ev)[26:]])
        self.sent[3] += 1
        self.log('bot splatted at %s (death %d); respawn at clock %d' % (tuple(round(v) for v in w.pos), self.deaths, self.dead_until))

    def respawn(self, p):
        pos, facing, team = self.spawn
        self.dead_until = None
        w = self.walker
        st = self.stages[self.stage_name][0]
        f = st.ground.floor_below(pos[0], pos[1] + 5, pos[2])
        w.pos = [pos[0], f[0] if f else pos[1], pos[2]]; w.path = []; w.facing = facing; w.ink = 1.0; w.vel = [0.0, 0.0, 0.0]
        ev = {'element': 3, 'index': 0, 'clock': 0, 'x': pos[0], 'y': pos[1], 'z': pos[2], 'fx': facing[0], 'fy': 0.0, 'fz': facing[1],
              'timer': 120, 'cause': 0, 'what': 119, 'end': b'\x04\x00\x00\x00'}
        p.send_events(0xd1 + p.index, 3, [eventlib.encode(ev)[26:]])
        self.sent[3] += 1
        self.log('bot respawned')

    def on_frame(self, p):
        if not p.battle: return
        cid = 0xd1 + p.index
        c = p.send_clones.get(cid)
        if c is None or not c.subscribed or c.closing: return
        # the data-file hash: only ever the value a real player sent (NOTES-hash.md)
        if self.host_hash is not None and not self.hash_sent:
            self.hash_sent = True
            p.set_reliable(cid, 9, self.host_hash)
        ck = p.clock()
        in_battle = p.phase in (9, 10) and p.start_clock is not None
        if in_battle:
            since = (ck - p.start_clock) & 0xffffffff
            length = getattr(p, 'battle_len', 21600)
            if since >= length and since < 0x80000000 and not self.finished:
                self.finished = True
                self.battle_end_clock = ck
                # "painting is over": one type 10 paint event, as every player sends at the end
                p.send_events(cid, 1, [eventlib.encode({'element': 1, 'index': 0, 'clock': 0, 'type': 10, 'object': 254, 'scale': 1.0})[26:]])
                self.log('battle time is up at clock %d' % ck)
        if self.finished or p.phase >= 12:
            self.send_result(p, ck)
            if p.phase < 12 and p.frame >= self.next_state:
                self.next_state = p.frame + 12
                self.send_final_state(p)
            return
        if p.frame < self.next_state: return
        if not in_battle or self.spawn is None or ((ck - p.start_clock) & 0xffffffff) < 60:
            self.next_state = p.frame + 12
            p.send_unreliable(cid, 0, IDLE_STATE)
            self.states_sent += 1
            return
        self.next_state = p.frame + 4
        if self.walker is None:
            if self.stage_name in self.stages: self.make_walker(p)
            else:
                pos, facing, team = self.spawn
                p.send_unreliable(cid, 0, self.standing_state(pos, facing, WALK)); self.states_sent += 1
                return
        if self.dead_until is not None:
            if ((ck - self.dead_until) & 0xffffffff) < 0x80000000: self.respawn(p)
            else:
                p.send_unreliable(cid, 0, self.standing_state(self.dead_pos, self.dead_facing, DEAD)); self.states_sent += 1
                return
        w, sh = self.walker, self.shooter
        w.step()
        evs = [] if self.args.no_shoot else sh.events()
        firing = sh.firing and not self.args.no_shoot
        p.send_unreliable(cid, 0, self.moving_state(firing)); self.states_sent += 1
        bullets = [eventlib.encode(dict(e, index=0, clock=0))[26:] for e in evs if e['element'] == 2]
        if bullets:
            p.send_events(cid, 2, bullets[:1]); self.sent[2] += 1
        for e in evs:
            if e['element'] == 1:
                dist = math.hypot(e['x'] - w.pos[0], e['z'] - w.pos[2])
                self.later.append((ck + int(2 * dist / 22.0) + 2, eventlib.encode(dict(e, index=0, clock=0))[26:]))
        due = [x for x in self.later if ((ck - x[0]) & 0xffffffff) < 0x80000000]
        if due:
            self.later = [x for x in self.later if x not in due]
            p.send_events(cid, 1, [(v, c0) for c0, v in due[:15]]); self.sent[1] += len(due[:15])

    def send_final_state(self, p):
        cid = 0xd1 + p.index
        if self.walker is not None:
            self.walker.vel = [0.0, 0.0, 0.0]
            p.send_unreliable(cid, 0, self.moving_state(False))
        else:
            p.send_unreliable(cid, 0, IDLE_STATE)
        self.states_sent += 1

    def send_result(self, p, ck):
        """The end-of-match event on clone 0xc9 + station: three u32. Real players agree on the last
        two (the teams' paint); the bot cannot count paint, so it repeats the host's."""
        if self.result_sent: return
        if self.host_result is None:
            if self.battle_end_clock is None or ((ck - self.battle_end_clock) & 0xffffffff) < 600: return
            self.log('no result event from the host after 5 s; sending zeros')
            self.host_result = bytes(12)
        # [own points, team 0 paint, team 1 paint]: the host's team totals, and as "own" the bot's
        # team total (right when the bot is alone on its team)
        own, t0, t1 = struct.unpack('>III', self.host_result[:12])
        team = self.spawn[2] if self.spawn else None
        mine = struct.pack('>III', (t0, t1)[team] if team in (0, 1) else 0, t0, t1)
        if p.send_events(0xc9 + p.index, 0, [mine]):
            self.result_sent = True
            self.log('sent result event %s (host: own %d, team 0 %d, team 1 %d; bot team %s)' % (mine.hex(), own, t0, t1, team))


# -------------------------------------------------------------------- NEX + glue

class NatTraversal(nattraversal.NATTraversalServer):
    """NEX tells us (InitiateProbe) when a station that is joining wants our NAT probes: the game
    only sends its connect request to a station after that station has probed it."""
    def __init__(self, log=log): super().__init__(); self.probes = []; self.peer = None; self.log = log
    async def initiate_probe(self, client, station_to_probe):
        self.log('NEX InitiateProbe: peer station %s' % station_to_probe)
        self.probes.append(station_to_probe)
        self.flush()
    def flush(self):
        if self.peer is None or self.peer.state != 'mesh': return
        for u in self.probes:
            try:
                self.peer.probe(int(u['RVCID']), int(u['PID']), (u['address'], int(u['port'])))
            except Exception as e:
                self.log('InitiateProbe %s: %r' % (u, e))
        self.probes = []


def station_url(addr, port, pid, rvcid, type):
    return common.StationURL(scheme='prudp', address=addr, port=port, CID=0, PID=pid, RVCID=rvcid, natf=2, natm=1,
                             probeinit=1, sid=15, stream=0, type=type)


async def run(args):
    """One or more bots (--bots N) in this process. --ports says how many UDP sockets they share:
    by default each bot has its own, because the game refuses a second station at an address:port
    it already knows (NOTES-multi.md). --ports 1 puts them all on one socket."""
    n = max(1, args.bots)
    socks, hubs = [], []
    for i in range(max(1, min(n, args.ports or n))):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(('0.0.0.0', args.pia_port + i if args.pia_port else 0))
        sock.setblocking(False)
        socks.append(sock); hubs.append(await peerlib.open_hub(sock))
    stop = asyncio.Event()
    loop = asyncio.get_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM): loop.add_signal_handler(sig, stop.set)
    tasks = [asyncio.ensure_future(run_bot(args, k, n, hubs[k % len(hubs)], socks[k % len(socks)].getsockname()[1], stop))
             for k in range(n)]
    codes = await asyncio.gather(*tasks, return_exceptions=True)
    for sock in socks: sock.close()
    for c in codes:
        if isinstance(c, BaseException): log('bot failed: %r' % c)
    log('disconnected')
    bad = [c for c in codes if c]
    return (bad[0] if isinstance(bad[0], int) else 1) if bad else 0


async def run_bot(args, k, n, hub, pia_port, stop):
    tag = '[bot %d] ' % k if n > 1 else ''
    glog = globals()['log']
    def log(msg): glog(tag + msg)
    if k: await asyncio.sleep(k * args.stagger)
    rng = random.Random(None if args.seed is None else args.seed + k)
    app = BotApp(args, rng, log)
    if args.wua:
        app.load_game()
    else:
        log('no --wua: the bot will join and stand still')
    def sign_in():                  # blocking HTTP: keep it off the loop the other bots tick on
        manifest = nexjoin.fetch_manifest(args.manifest)
        net = manifest['network']
        http = nexjoin.Http(net.get('proxyServer'))
        acct = nexjoin.get_bot_account(http, net['accountApi'].rstrip('/'), args.bot + k, args.invite_code)
        return acct, nexjoin.nex_token(http, net['urls']['act'].rstrip('/'), acct)
    acct, tok = await asyncio.get_event_loop().run_in_executor(None, sign_in)
    log('bot %s pid %d; NEX auth server %s:%d' % (acct['username'], tok['pid'], tok['host'], tok['port']))

    s = settings.default()
    s.configure(nexjoin.ACCESS_KEY, nexjoin.NEX_VERSION)
    s['prudp.version'] = 1; s['prudp.minor_version'] = 4; s['prudp.supported_functions'] = 1; s['nex.struct_header'] = 1
    auth = authentication.AuthenticationInfo()
    auth.token = tok['token']; auth.ngs_version = 3; auth.token_type = 1; auth.server_version = 0
    st = {'gid': None, 'host': 0, 'owner': 0, 'participants': {tok['pid']}, 'changed': asyncio.Event(), 'gone': False}
    natsrv = NatTraversal(log)

    async with backend.connect(s, tok['host'], tok['port']) as be:
        async with be.login(str(tok['pid']), tok['password'], auth, [nexjoin.Notifications(st), natsrv]) as client:
            sc = secure.SecureConnectionClient(client)
            mm = matchmaking.MatchMakingClient(client)
            mmx = matchmaking.MatchMakingClientExt(client)
            mme = matchmaking.MatchmakeExtensionClient(client)
            nat = nattraversal.NATTraversalClient(client)
            lan = args.lan_address or nexjoin.local_ip_towards(tok['host'], tok['port'])
            local = common.StationURL(scheme='prudp', address=lan, port=pia_port, natf=0, natm=0, pmp=0, sid=15, upnp=0)
            reg = await sc.register([local]); reg.result.raise_if_error()
            rvcid, public = reg.connection_id, reg.public_station
            log('registered: connection id (RVCID) %d, public station %s' % (rvcid, public))
            await mme.get_playing_session([tok['pid']])

            if args.gid:
                key = await mme.join_matchmake_session(args.gid, '')
                gid = args.gid
                log('joined session %d by id' % gid)
            else:
                attribs = [int(x) for x in args.attribs.split(',')] if args.attribs else nexjoin.REGULAR_ATTRIBS
                session = await mme.auto_matchmake_with_param_postpone(nexjoin.regular_battle_param(attribs))
                gid, key = session.id, session.session_key
                if session.host == tok['pid']:
                    log('no session to join: the server made a new one (%d) with the bot as host; leaving it' % gid)
                    await mmx.end_participation(gid, '')
                    return 3
                log('JOINED Regular Battle session %d (host pid %d, %d players)' % (gid, session.host, session.num_participants))
            st['gid'] = gid
            joined_nex = True
            try:
                await nat.report_nat_properties(1, 2, 10)
                new_public = public.copy()
                new_public['port'] = pia_port; new_public['natm'] = 1; new_public['natf'] = 2
                await sc.replace_url(public, new_public)
                urls = await mm.get_session_urls(gid)
                host_addrs = []
                host_pid = host_rvcid = 0
                for u in urls:
                    log('host station URL: %s' % u)
                    a = (u['address'], int(u['port']))
                    if a not in host_addrs: host_addrs.append(a)
                    host_pid, host_rvcid = int(u['PID']), int(u['RVCID'])
                # the private (LAN) address first: that is the one a bot on the same network reaches
                host_addrs.sort(key=lambda a: 0 if a[0].startswith(('192.168.', '10.', '172.', '127.')) else 1)
                if args.host_address:
                    h, _, pt = args.host_address.partition(':')
                    host_addrs.insert(0, (h, int(pt or host_addrs[0][1])))
                try:
                    await nat.request_probe_initiation_ext(urls, new_public)
                    log('asked the server to have the host probe us')
                except Exception as e:
                    log('RequestProbeInitiationExt failed: %r' % e)

                mine = dict(pid=tok['pid'], rvcid=rvcid, natm=1, natf=2)
                p = await peerlib.open_peer(
                    hub=hub, key=key, gid=gid, name=args.name + (str(k + 1) if k else ''),
                    public=dict(mine, addr=new_public['address'], port=pia_port, type=3),
                    private=dict(mine, addr=lan, port=pia_port, type=0),
                    host_addrs=host_addrs, host_rvcid=host_rvcid or None, app=app, log=log,
                    trace=peerlib.make_trace(args.trace + ('.%d' % k if k else '')) if args.trace else None)
                log('session key %s; Pia on UDP %d; trying host at %s' % (key.hex(), pia_port, host_addrs))
                natsrv.peer = p
                app.nat_flush = natsrv.flush
                my_urls = [station_url(lan, pia_port, tok['pid'], rvcid, 0),
                           station_url(new_public['address'], pia_port, tok['pid'], rvcid, 3)]
                async def ask_probes(links):
                    targets = [station_url(l.addrs[0][0], l.addrs[0][1], l.pid, l.rvcid, 0) for l in links if l.addrs]
                    for mine_url in my_urls:
                        try:
                            await nat.request_probe_initiation_ext(targets, mine_url)
                        except Exception as e:
                            log('RequestProbeInitiationExt failed: %r' % e)
                    log('asked the server to have %d station(s) probe us' % len(links))
                app.ask_probes = ask_probes
                ticker = asyncio.ensure_future(p.run())
                waits = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(app.done.wait()), ticker]
                if args.seconds: waits.append(asyncio.ensure_future(asyncio.sleep(args.seconds)))
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                if not ticker.done():
                    await p.leave()
                    await ticker
                for w in waits: w.cancel()
            finally:
                if joined_nex and not st['gone']:
                    try:
                        await asyncio.shield(mmx.end_participation(gid, ''))
                        log('left session %d' % gid)
                    except Exception as e:
                        log('EndParticipation failed: %r' % e)
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--manifest', required=True)
    ap.add_argument('--bot', type=int, default=0, help='which stored bot account (tools/bot/.bot-accounts.json)')
    ap.add_argument('--bots', type=int, default=1, help='run this many bots (accounts --bot, --bot + 1, ...) in this process')
    ap.add_argument('--ports', type=int, default=0, help='UDP sockets the bots share (default: one each; 1 = all on one socket)')
    ap.add_argument('--stagger', type=float, default=4.0, help='seconds between the bots\' joins')
    ap.add_argument('--invite-code')
    ap.add_argument('--gid', type=int, default=0, help='join this session id instead of matchmaking')
    ap.add_argument('--attribs')
    ap.add_argument('--name', default='Bot', help='player name shown to the others')
    ap.add_argument('--pia-port', type=int, default=0)
    ap.add_argument('--lan-address', help='this machine\'s address on the LAN (default: the one facing the server)')
    ap.add_argument('--host-address', help='ip[:port] to reach the host at, tried first')
    ap.add_argument('--wua', help='the game (.wua): stage collision and respawn points')
    ap.add_argument('--update', help='the game update directory (Pack/Static.pack)')
    ap.add_argument('--matches', type=int, default=0, help='leave after this many battles (default: stay)')
    ap.add_argument('--seconds', type=float, default=0, help='leave after this long')
    ap.add_argument('--no-shoot', action='store_true')
    ap.add_argument('--immortal', action='store_true', help='ignore the host\'s bullets')
    ap.add_argument('--seed', type=int)
    ap.add_argument('--trace', help='write every Pia packet to this file (udplog format, readable by tools/pia/pia.py)')
    ap.add_argument('--verbose', action='store_true')
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.ERROR)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        code = loop.run_until_complete(run(args))
    finally:
        loop.close()
    sys.exit(code or 0)


if __name__ == '__main__':
    main()
