#!/usr/bin/env python3
"""bot.py: a CPU-only bot player. Signs in, joins a Regular Battle session a real player hosts,
connects to the host over Pia, sits in the lobby, plays the battle (walks, shoots, paints) and
leaves cleanly on Ctrl-C / SIGTERM or after --matches battles.

    python bot.py --manifest https://<pod>-8790.proxy.runpod.net/manifest.json \
        --wua Splatoon.wua --update "<launcher titles dir>/0005000e10176900"
    python bot.py --manifest ... --stages bots-stages.bin      # stage data from extract_stages.py

Needs nintendoclients (NEX) and, for --wua, zstandard. nexjoin.py does the NEX part, peer.py
the Pia part, stage.py/stagefile.py/nav.py/brain.py the map and the movement. See NOTES-live.md.
daemon.py (the server's bot service, NOTES-server.md) runs many bots through play() below.
"""
import argparse, asyncio, logging, math, os, random, signal, socket, struct, sys, time, types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, '..', 'pia'))

import nexjoin
from nexjoin import log
from nintendo.nex import authentication, backend, common, matchmaking, nattraversal, secure, settings
import pia, peer as peerlib, state as statelib, events as eventlib
import damage, ink, nav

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
# r6 of the intro state: the index of the spawn point object the player stands on, per stage and
# team (NOTES-damage.md). A wrong one puts the bot's copy on the other team's spawn.
SPAWN_OBJECT = {'Fld_Pivot00': {0: 7, 1: 6}}
DEAD_GROUND = 5 << ink.R27_GROUND_SHIFT      # r27 bits seen through a death (0x17002 with the squid bit)
STATE_MAX_AGE = 1.0           # ignore another player's position when its last state is older (s)


PAINTABLE = 0x40              # collision flag of floors that take ink


class PaintableGround:
    """What the Shooter aims paint at: the floor under a point, only where it takes ink."""
    def __init__(self, ground): self.ground = ground
    def floor_below(self, x, y, z, step=8.0):
        f = self.ground.floor_below(x, y, z, step)
        return f if f and f[1] & PAINTABLE else None


class SafeGrid(nav.NavGrid):
    """One bot's view of a stage's walk grid (the grid itself is shared by every bot on the stage).
    Walk only on paintable floor (collision flag 0x40: every floor real players painted or stood on
    in the live matches had it; roofs and scenery around the stage do not), plus anything close to
    the spawn point so the bot can step off the spawn pad."""
    def __init__(self, base, ground, paint, spawn=None):
        self.cell, self.step, self.drop = base.cell, base.step, base.drop
        self.nodes, self.by_col = base.nodes, base.by_col
        self.ground, self.paint, self.spawn = ground, paint, spawn

    def ok(self, n):
        v = self.paint.get(n)
        if v is None:
            x, y, z = self.nodes[n]
            v = self.paint[n] = any(abs(h - y) < 0.01 and f & PAINTABLE for h, f in self.ground.heights(x, z))
        if not v and self.spawn is not None:
            x, y, z = self.nodes[n]
            v = math.hypot(x - self.spawn[0], z - self.spawn[2]) < 45 and abs(y - self.spawn[1]) < 12
        return v

    def neighbours(self, n):
        for m, w in super().neighbours(n):
            if self.ok(m): yield m, w


class StageStore:
    """Stage data for every bot in this process: respawn points of all stages at once, collision
    and walk grid of a stage when a bot first needs it (a second or two, in a thread)."""
    def __init__(self, log=log):
        self.log = log
        self.respawns = {}            # stage name -> [respawn dicts]
        self.stages = {}              # stage name -> (stage, NavGrid, {node: paintable})
        self.loading = {}             # stage name -> future
        self.failed = {}              # stage name -> error

    def read(self, name): raise NotImplementedError

    def has(self, name): return name in self.respawns and name not in self.failed

    def get(self, name): return self.stages.get(name)

    def load(self, name):
        t = time.time()
        st = self.read(name)
        xs = [v[0] for tri in st.triangles for v in tri[:3]]; zs = [v[2] for tri in st.triangles for v in tri[:3]]
        grid = nav.NavGrid(st.ground, ((min(xs), min(zs)), (max(xs), max(zs))))
        self.stages[name] = (st, grid, {})
        self.log('stage %s: %d triangles, %d walk cells, loaded in %.1f s' % (name, len(st.triangles), len(grid.nodes), time.time() - t))

    def want(self, name):
        if name in self.stages or name in self.loading or name not in self.respawns: return
        fut = self.loading[name] = asyncio.get_event_loop().run_in_executor(None, self.load, name)
        def done(f):
            self.loading.pop(name, None)
            if f.exception():
                self.failed[name] = f.exception()
                self.log('stage %s failed to load: %r' % (name, f.exception()))
        fut.add_done_callback(done)


class GameStageStore(StageStore):
    """Stage data straight from the game files (.wua and update directory)."""
    def __init__(self, wua, update, log=log):
        super().__init__(log)
        import stage as stagelib
        from formats import sarc, byml
        t = time.time()
        self.stagelib = stagelib
        self.game = stagelib.GameFiles(wua, update)
        static = sarc.sarc(stagelib._unyaz(self.game.read('content/Pack/Static.pack')))
        for name in static.keys():
            if name.startswith('Map/Fld_') and name.endswith('_Vss.szs'):
                st = name[4:-8]
                lay = byml.byml(sarc.sarc(stagelib._unyaz(static[name]))['%s_Vss.byaml' % st])
                self.respawns[st] = [
                    {'team': o.get('Team'), 'pos': tuple(o['Translate'][k] for k in 'XYZ'), 'rot_y': o['Rotate']['Y']}
                    for o in lay['Objs'] if o.get('UnitConfigName') == 'RespawnPos']
        self.log('stage data: respawn points of %d stages read in %.1f s' % (len(self.respawns), time.time() - t))

    def read(self, name): return self.stagelib.Stage(self.game, name)


class FileStageStore(StageStore):
    """Stage data from the file extract_stages.py writes (no game files needed)."""
    def __init__(self, path, log=log):
        super().__init__(log)
        import stagefile
        self.file = stagefile.StageFile(path)
        self.respawns = self.file.respawns
        self.log('stage data: %d stages in %s' % (len(self.respawns), path))

    def read(self, name): return self.file.stage(name)


class BotApp(peerlib.App):
    def __init__(self, args, rng, log=log, store=None):
        """args: matches, hunt, immortal, no_shoot and leave_unknown_stage (see options()).
        store: a StageStore shared with the other bots, or None (the bot joins and stands still)."""
        self.args, self.rng, self.log = args, rng, log
        self.store = store
        self.respawns = store.respawns if store else {}
        self.matches = 0
        self.missing_stage = None     # a stage the host picked that there is no data for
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
        self.walker = self.shooter = self.tactics = None
        self.tank = ink.Tank()
        self.lives = damage.LifeTracker()
        self.victim = self.attacker = None
        self.others = {}              # station -> (time, decoded state) of its last real state
        self.intro_r6 = {}            # team -> r6 a station of that team sent in the intro
        self.intro_logged = 0
        self.form = ink.HUMAN
        self.damage_in = self.damage_out = self.kills = 0
        self.status_at = 0
        self.next_state = 0
        self.later = []               # [(due clock, element, payload)]
        self.sent = {1: 0, 2: 0, 3: 0, 4: 0}
        self.host_events = {1: 0, 2: 0, 3: 0, 4: 0}
        self.other_events = {1: 0, 2: 0, 3: 0, 4: 0}
        self.finished = False
        self.result_sent = False
        self.host_result = None
        self.states_sent = 0
        self.battle_end_clock = None

    # ---------------------------------------------------------------- stage data

    def want_stage(self, name):
        if self.store is None: return
        if not self.store.has(name):
            if self.missing_stage != name:
                self.missing_stage = name
                self.log('no stage data for %s: the bot cannot play there%s' % (name, '; leaving' if self.args.leave_unknown_stage else ''))
                if self.args.leave_unknown_stage: self.done.set()
            return
        self.store.want(name)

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
            mine = pts[0]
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
            'other stations %d bullets, %d paint; damage events in %d (aimed at the bot %d), out %d; bot died %d times, splatted others %d times'
            % (self.states_sent, self.sent[2], self.sent[1], self.unacked(p), self.host_events[2], self.host_events[1],
               self.other_events[2], self.other_events[1], self.host_events[4] + self.other_events[4], self.damage_in,
               self.sent[4], self.victim.deaths if self.victim else 0, self.kills))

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
        st = cid - 0xd1
        if s['r6'] != 0:                            # standing on an object: the intro (and after a respawn)
            t = self.team_of(st)
            if t is not None and st not in self.first_pos and self.intro_r6.get(t) != s['r6']:
                self.intro_r6[t] = s['r6']
                self.log('station %d (team %d) stands on object %d in the intro' % (st, t, s['r6']))
            return
        pos = (s['px'], s['py'], s['pz'])
        self.others[st] = (time.monotonic(), s)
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
            sender = cid - 0xd1
            if cid == 0xd1 + h: self.host_events[el] = self.host_events.get(el, 0) + 1
            else: self.other_events[el] = self.other_events.get(el, 0) + 1
            if el == 1 and len(value) == 23 and self.tactics and self.spawn and self.team_of(sender) != self.spawn[2]:
                e = eventlib._unpack(eventlib.ELEMENT1, value)
                if e['type'] == 1: self.tactics.note_enemy_paint(e['x'], e['z'], e['radius'])
            elif el == 3 and len(value) == 32:
                self.on_player_event(p, sender, value, clock)
            elif el == 4 and len(value) == 24:
                self.on_damage(p, sender, value, clock)
        elif cid == 0xc9 + h and el == 0:
            self.host_result = value
            self.log('host result event: %s' % value.hex())
        elif cid == 1 and el == 3:
            self.log('match info event: %s' % value.hex())
            sid = struct.unpack_from('>H', value, 4)[0] if len(value) >= 6 else None
            name = STAGE_IDS.get(sid)
            if name:
                self.log('match info: stage id %d = %s' % (sid, name))
                self.info_stage = name
                self.want_stage(name)
            elif sid is not None:
                self.log('match info: stage id %d is not a stage this code knows' % sid)
                self.want_stage('stage id %d' % sid)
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
        st, base, paint = self.store.get(self.stage_name)
        self.stage = st
        pos, facing, team = self.spawn
        f = st.ground.floor_below(pos[0], pos[1] + 5, pos[2])
        start = (pos[0], f[0] if f else pos[1], pos[2])
        grid = SafeGrid(base, st.ground, paint, start)
        w = brain.Walker(grid, {}, start, self.rng)
        w.nav_ground = st.ground
        w.facing = facing
        self.walker = w
        self.shooter = brain.Shooter(w, PaintableGround(st.ground), p.index, team or 0, self.rng, tank=self.tank)
        self.tactics = brain.Tactics(w, self.shooter, self.tank, st.ground, self.rng, hunt=self.args.hunt)
        self.was_refilling = False; self.was_form = ink.HUMAN; self.was_target = None
        self.make_victim(p)
        self.log('bot walking from %s on %s' % (tuple(round(v) for v in start), self.stage_name))

    def state_value(self, fields):
        return statelib.encode(fields, 0)[8:]

    def idle_state(self):
        """The state before the battle starts: standing on the own team's spawn point object. The
        object index comes from a team mate's intro state, or the table; with neither the bot sends
        its real spawn position instead (never another team's object: NOTES-damage.md)."""
        team = self.spawn[2] if self.spawn else None
        s = statelib.decode(b'\x10\x3c' + bytes(6) + IDLE_STATE)
        r6 = self.intro_r6.get(team) or SPAWN_OBJECT.get(self.stage_name, {}).get(team)
        if team is None: r6 = None
        if r6 != self.intro_logged:
            self.intro_logged = r6
            self.log('intro state: team %s on %s, spawn object %s' % (team, self.stage_name, r6))
        if r6: s['r6'] = r6
        elif self.spawn:
            pos, facing, _ = self.spawn
            return self.standing_state(pos, facing, ink.state_fields(ink.SQUID))
        else: return None
        return self.state_value(s)

    def flags(self, firing=False):
        f = ink.state_fields(self.form, firing, self.shooter.shots if self.shooter else 0, self.tank.level)
        if self.victim: f.update(self.victim.state_fields())
        return f

    def moving_state(self, firing, flags=None):
        w = self.walker
        s = dict(flags or self.flags(firing))
        s.update(px=w.pos[0], py=w.pos[1], pz=w.pos[2], a0=w.vel[0], a1=w.vel[1], a2=w.vel[2],
                 v0=0.0, v1=1.0, v2=0.0, w0=w.facing[0], w1=0.0, w2=w.facing[1],
                 yaw=int(round(math.atan2(w.facing[0], w.facing[1]) / (2 * math.pi) * 2**32)) & 0xffffffff)
        return self.state_value(s)

    def standing_state(self, pos, facing, flags):
        s = dict(flags)
        s.update(px=pos[0], py=pos[1], pz=pos[2], v0=0.0, v1=1.0, v2=0.0, w0=facing[0], w1=0.0, w2=facing[1],
                 yaw=int(round(math.atan2(facing[0], facing[1]) / (2 * math.pi) * 2**32)) & 0xffffffff)
        return self.state_value(s)

    def make_victim(self, p):
        pos, facing, team = self.spawn
        self.victim = damage.Victim(p.index, pos, facing, self.rng)
        self.attacker = damage.Attacker(p.index, damage.SHOT_FIRST, self.lives)

    def send_all(self, p, out):
        for el, payload in out:
            p.send_events(0xd1 + p.index, el, [payload]); self.sent[el] = self.sent.get(el, 0) + 1

    def on_damage(self, p, sender, value, clock):
        """Another console says its player hit somebody (element 4). The victim's console decides
        what that does: if it is aimed at the bot, take it, and announce the death at 1.0."""
        d = damage.decode_damage(value)
        if d['target'] != p.index: return
        self.damage_in += 1
        v = self.victim
        if v is None or self.walker is None or self.args.immortal:
            self.log('damage %.2f from station %d ignored (%s)' % (d['damage'], sender, 'immortal' if self.args.immortal else 'not playing yet'))
            return
        before = v.health.damage; was_dead = v.dead
        w = self.walker
        out = v.on_damage(value, sender, p.clock(), (w.pos[0], w.pos[1], w.pos[2]))
        why = ('already dead' if was_dead else 'life %d, the bot is on %d' % (d['life'], v.life) if d['life'] != v.life
               else 'just respawned' if v.health.damage == before else '')
        self.log('damage %.2f from station %d (attacker %d, life %d, weapon %d)%s: bot damage %.2f -> %.2f'
            % (d['damage'], sender, d['attacker'], d['life'], d['weapon'], ' ignored: ' + why if why else '', before, v.health.damage))
        if out:
            self.send_all(p, out)
            self.dead_pos = tuple(w.pos); self.dead_facing = w.facing
            self.log('bot splatted by station %d at %s (death %d): sent type 0 event %s; respawn at clock %d'
                % (sender, tuple(round(c) for c in w.pos), v.deaths, out[0][1].hex(), v.respawn_at))

    def on_player_event(self, p, sender, value, clock):
        """Another player's element 3 event: deaths and respawns move its life counter."""
        e = self.lives.on_player_event(sender, value, p.clock())
        if self.attacker: self.attacker.finish.pop(sender, None); self.attacker.predicted.pop(sender, None)
        t = e['type']
        if t == damage.PE_DEATH_ATTACK:
            if e['arg'] == p.index: self.kills += 1
            self.log('station %d was splatted by player %d%s at %s (event %s)'
                % (sender, e['arg'], ' = THE BOT' if e['arg'] == p.index else '', tuple(round(c) for c in e['pos']), value.hex()))
        elif t in damage.DEATH_TYPES:
            self.log('station %d died (type %d) at %s' % (sender, t, tuple(round(c) for c in e['pos'])))
        elif t in damage.RESPAWN_TYPES:
            self.log('station %d respawned (type %d, value %#x) at clock %d: its life counter is now %d'
                % (sender, t, e['value'], clock, self.lives.life_of(sender)))
        else:
            self.log('station %d player event type %d: %s' % (sender, t, value.hex()))

    def enemies(self, p):
        """Living enemies with a fresh position: {station: {'pos', 'squid', 'damage'}}."""
        now = time.monotonic(); ck = p.clock(); out = {}
        if self.spawn is None: return out
        for st, (t, s) in self.others.items():
            if now - t > STATE_MAX_AGE or self.team_of(st) == self.spawn[2] or st == p.index: continue
            if self.lives.is_dead(st): continue
            out[st] = {'pos': (s['px'], s['py'], s['pz']), 'squid': bool(s['r27'] & ink.R27_SQUID), 'damage': s['d0'],
                       'safe': not self.lives.can_hit(st, ck)}
        return out

    def write_status(self, p, enemies):
        """--status FILE: positions for whoever drives the test player (JSON, rewritten with every state)."""
        now = time.monotonic()
        if not getattr(self, 'status_path', None) or now - self.status_at < 0.06: return
        self.status_at = now
        import json
        w, v = self.walker, self.victim
        d = {'time': time.time(), 'clock': p.clock(), 'index': p.index, 'phase': p.phase, 'stage': self.stage_name,
             'bot': {'pos': list(w.pos), 'dead': v.dead, 'damage': v.health.damage, 'ink': self.tank.level, 'form': self.form,
                     'deaths': v.deaths, 'kills': self.kills, 'target': self.tactics.target, 'sees': list(self.tactics.visible)},
             'stations': {str(st): {'pos': [s['px'], s['py'], s['pz']], 'yaw': s['yaw'], 'damage': s['d0'], 'ink': s['d1'],
                                    'age': now - t, 'team': self.team_of(st), 'dead': self.lives.is_dead(st), 'r27': s['r27']}
                          for st, (t, s) in self.others.items()}}
        tmp = self.status_path + '.tmp'
        with open(tmp, 'w') as f: json.dump(d, f)
        os.replace(tmp, self.status_path)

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
            idle = self.idle_state()
            if idle is not None:
                p.send_unreliable(cid, 0, idle); self.states_sent += 1
            return
        self.next_state = p.frame + 4
        if self.walker is None:
            if self.store and self.store.get(self.stage_name): self.make_walker(p)
            else:
                pos, facing, team = self.spawn
                p.send_unreliable(cid, 0, self.standing_state(pos, facing, self.flags())); self.states_sent += 1
                return
        w, sh, v = self.walker, self.shooter, self.victim
        out = v.tick(ck)
        if v.just_respawned:
            self.send_all(p, out)
            self.place_at_spawn()
            self.log('bot respawned at %s (life counter %d, respawn counter %d); sent respawn event %s'
                % (tuple(round(c) for c in w.pos), v.life, v.respawns & 3, out[0][1].hex()))
        enemies = self.enemies(p)
        self.write_status(p, enemies)
        if v.dead:
            f = ink.state_fields(ink.SQUID, ink=self.tank.level); f.update(v.state_fields()); f['r27'] |= DEAD_GROUND
            p.send_unreliable(cid, 0, self.standing_state(self.dead_pos, self.dead_facing, f)); self.states_sent += 1
            self.attacker.bullets = []
            return
        if self.args.no_shoot:
            w.hold = False; w.speed = ink.WALK_SPEED; w.step(); self.form, firing, evs = ink.HUMAN, False, []
        else:
            self.form, firing = self.tactics.step(enemies)
            evs = sh.events() if firing else []
        self.tank.tick(4, submerged=self.form == ink.SWIM)
        if self.tactics.refilling != self.was_refilling:
            self.was_refilling = self.tactics.refilling
            self.log('ink tank %.2f: %s' % (self.tank.level, 'going to refill in own ink' if self.was_refilling else 'refilled, back to shooting'))
        if self.form != self.was_form:
            if ink.SWIM in (self.form, self.was_form):
                self.log('%s at %s, ink tank %.2f' % ('swimming in own ink' if self.form == ink.SWIM else 'out of the ink',
                    tuple(round(c) for c in w.pos), self.tank.level))
            self.was_form = self.form
        if self.tactics.target != self.was_target:
            self.was_target = self.tactics.target
            if self.was_target is not None:
                self.log('shooting at station %d, %.0f away' % (self.was_target, math.dist(w.pos, enemies[self.was_target]['pos'])))
        p.send_unreliable(cid, 0, self.moving_state(bool(firing and (evs or self.tank.can_shoot())))); self.states_sent += 1
        for e in evs:
            if e['element'] == 2:
                p.send_events(cid, 2, [eventlib.encode(dict(e, index=0, clock=0))[26:]]); self.sent[2] += 1
                self.attacker.fire((e['x'], e['y'], e['z']), (e['vx'], e['vy'], e['vz']), ck)
            elif e['element'] == 1:
                self.tactics.note_paint(e)
                dist = math.hypot(e['x'] - w.pos[0], e['z'] - w.pos[2])
                self.later.append((ck + int(2 * dist / 22.0) + 2, eventlib.encode(dict(e, index=0, clock=0))[26:]))
        # the bot's own bullets against the enemies it can see: this console decides its hits
        hits = self.attacker.step(ck, {st: e for st, e in enemies.items() if st in self.tactics.visible})
        for payload in hits:
            d = damage.decode_damage(payload)
            p.send_events(cid, 4, [payload]); self.sent[4] += 1; self.damage_out += 1
            self.log('hit station %d: sent damage %.2f (life %d); it reports damage %.2f'
                % (d['target'], d['damage'], d['life'], enemies.get(d['target'], {}).get('damage', -1)))
        due = [x for x in self.later if ((ck - x[0]) & 0xffffffff) < 0x80000000]
        if due:
            self.later = [x for x in self.later if x not in due]
            p.send_events(cid, 1, [(v, c0) for c0, v in due[:15]]); self.sent[1] += len(due[:15])

    def place_at_spawn(self):
        pos, facing, team = self.spawn
        w = self.walker
        st = self.stage
        f = st.ground.floor_below(pos[0], pos[1] + 5, pos[2])
        w.pos = [pos[0], f[0] if f else pos[1], pos[2]]; w.path = []; w.facing = facing; w.vel = [0.0, 0.0, 0.0]
        self.tank.refill(); self.later = []
        if self.tactics: self.tactics.refilling = False; self.tactics.spot = None

    def send_final_state(self, p):
        cid = 0xd1 + p.index
        if self.walker is not None:
            self.walker.vel = [0.0, 0.0, 0.0]
            self.form = ink.HUMAN
            p.send_unreliable(cid, 0, self.moving_state(False))
        else:
            idle = self.idle_state()
            if idle is None: return
            p.send_unreliable(cid, 0, idle)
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
    def __init__(self, log=log):
        super().__init__(); self.probes = []; self.peer = None; self.log = log
        self.ask_back = None          # play() sets it: have a station probe us (RequestProbeInitiationExt)
        self.asked = set()            # rvcids asked that way
        self.ours = ()                # our own addresses: a station there is reached without asking
    async def initiate_probe(self, client, station_to_probe):
        self.log('NEX InitiateProbe: peer station %s' % station_to_probe)
        self.probes.append(station_to_probe)
        self.flush()
    def probe_us(self, u):
        """A station that joins after us: ask the server to have it probe us too, as real stations
        do. Its station URL is where NEX saw it, which need not be where its Pia socket is reached
        (NOTES-server.md), so our probe to that URL may never arrive, and without it the station
        never connects. Its own probe to our address shows where it really is (peer.on_nat)."""
        try: rvcid, addr = int(u['RVCID']), u['address']
        except Exception: return
        p = self.peer
        if (self.ask_back is None or p is None or p.state != 'mesh' or rvcid in self.asked or addr in self.ours
                or rvcid == p.hostlink.rvcid): return
        self.asked.add(rvcid)
        asyncio.ensure_future(self.ask_again(u, rvcid))
    async def ask_again(self, u, rvcid):
        for _ in range(3):
            await self.ask_back(u)
            await asyncio.sleep(3)
            l = self.peer.find_link(rvcid)
            if l is None or l.state != 'wait' or l.probed is not None or self.peer.leaving or self.peer.state != 'mesh': return
    def flush(self):
        if self.peer is None or self.peer.state != 'mesh': return
        for u in self.probes:
            try:
                self.peer.probe(int(u['RVCID']), int(u['PID']), (u['address'], int(u['port'])))
            except Exception as e:
                self.log('InitiateProbe %s: %r' % (u, e))
            self.probe_us(u)
        self.probes = []


def station_url(addr, port, pid, rvcid, type):
    return common.StationURL(scheme='prudp', address=addr, port=port, CID=0, PID=pid, RVCID=rvcid, natf=2, natm=1,
                             probeinit=1, sid=15, stream=0, type=type)


def options(**kw):
    """Everything play() and BotApp read, with the defaults. bot.py's command line fills it from
    its arguments, daemon.py from its configuration.

    sign_in       blocking callable -> (account, token) as nexjoin.nex_token gives it
    nex_auth      (host, port) of the NEX authentication server, instead of the token's public one
    nex_secure    (host, port) of the NEX secure server, instead of the one the login answer names
    gid           session to join; 0 = matchmake
    public        (ip, port) the bot's Pia socket is reached at from outside; default: the address
                  NEX saw with the Pia port (right without NAT or with a port-preserving one)
    lan_address   the bot's own address (private station); default: the one facing the NEX server
    remote_only   the bot is not on the players' network: never try a station's private address
                  unless that station is behind the bot's own public address (another bot)
    probe_wait    seconds to wait for the host's NAT probe before probing it first
    follow_host   leave when NEX says the host or owner changed or the session is gone
    quiet         do not log every NEX notification
    """
    o = types.SimpleNamespace(
        sign_in=None, nex_auth=None, nex_secure=None, gid=0, attribs=None, name='Bot',
        public=None, lan_address=None, host_address=None, remote_only=False, probe_wait=0.0,
        follow_host=False, trace=None, seconds=0, matches=0, no_shoot=False, immortal=False,
        hunt=False, leave_unknown_stage=False, on_state=None, quiet=False)
    for k, v in kw.items():
        if not hasattr(o, k): raise TypeError('unknown bot option %r' % k)
        setattr(o, k, v)
    return o


is_private = peerlib.is_private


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
    store = None
    if args.stages: store = FileStageStore(args.stages)
    elif args.wua: store = GameStageStore(args.wua, args.update)
    else: log('no --wua or --stages: the bots will join and stand still')
    tasks = [asyncio.ensure_future(run_bot(args, k, n, hubs[k % len(hubs)], socks[k % len(socks)].getsockname()[1], stop, store))
             for k in range(n)]
    codes = await asyncio.gather(*tasks, return_exceptions=True)
    for sock in socks: sock.close()
    for c in codes:
        if isinstance(c, BaseException): log('bot failed: %r' % c)
    log('disconnected')
    bad = [c for c in codes if c]
    return (bad[0] if isinstance(bad[0], int) else 1) if bad else 0


async def run_bot(args, k, n, hub, pia_port, stop, store):
    """The command line's bot number k of n."""
    tag = '[bot %d] ' % k if n > 1 else ''
    glog = globals()['log']
    def log(msg): glog(tag + msg)
    if k: await asyncio.sleep(k * args.stagger)
    def sign_in():
        manifest = nexjoin.fetch_manifest(args.manifest)
        net = manifest['network']
        http = nexjoin.Http(net.get('proxyServer'))
        acct = nexjoin.get_bot_account(http, net['accountApi'].rstrip('/'), args.bot + k, args.invite_code)
        return acct, nexjoin.nex_token(http, net['urls']['act'].rstrip('/'), acct)
    public = None
    if args.public_address:
        h, _, pt = args.public_address.partition(':')
        public = (h, int(pt) + k if pt else pia_port)
    o = options(sign_in=sign_in, gid=args.gid, attribs=args.attribs, name=args.name + (str(k + 1) if k else ''),
                public=public, lan_address=args.lan_address, host_address=args.host_address,
                trace=args.trace and args.trace + ('.%d' % k if k else ''), seconds=args.seconds, matches=args.matches,
                no_shoot=args.no_shoot, immortal=args.immortal, hunt=args.hunt,
                remote_only=args.remote_only, probe_wait=2.0 if args.remote_only else 0.0)
    app = BotApp(o, random.Random(None if args.seed is None else args.seed + k), log, store)
    app.status_path = args.status and args.status + ('.%d' % k if k else '')
    return await play(o, app, hub, pia_port, stop, log)


async def play(o, app, hub, pia_port, stop, log=log):
    """One bot from sign-in to leaving: NEX login, join session o.gid (or matchmake), connect to the
    host over Pia on `hub` (a peer.Hub on the UDP socket bound to pia_port), play until `stop` is
    set, app.done is set, the time is up or the session ends, then leave Pia and the session.
    Returns 0, or 3 when matchmaking made the bot a host (it leaves at once)."""
    state = o.on_state or (lambda what: None)
    acct, tok = await asyncio.get_event_loop().run_in_executor(None, o.sign_in)   # blocking HTTP: off the loop the other bots tick on
    nex_host, nex_port = o.nex_auth or (tok['host'], tok['port'])
    log('bot %s pid %d; NEX auth server %s:%d' % (acct['username'], tok['pid'], nex_host, nex_port))

    s = settings.default()
    s.configure(nexjoin.ACCESS_KEY, nexjoin.NEX_VERSION)
    s['prudp.version'] = 1; s['prudp.minor_version'] = 4; s['prudp.supported_functions'] = 1; s['nex.struct_header'] = 1
    auth = authentication.AuthenticationInfo()
    auth.token = tok['token']; auth.ngs_version = 3; auth.token_type = 1; auth.server_version = 0
    st = {'gid': None, 'host': 0, 'owner': 0, 'participants': {tok['pid']}, 'changed': asyncio.Event(), 'gone': False}
    natsrv = NatTraversal(log)

    async with backend.connect(s, nex_host, nex_port) as be:
        if o.nex_secure: nexjoin.secure_server_at(be, *o.nex_secure)
        async with be.login(str(tok['pid']), tok['password'], auth, [nexjoin.Notifications(st, (lambda m: None) if o.quiet else log), natsrv]) as client:
            sc = secure.SecureConnectionClient(client)
            mm = matchmaking.MatchMakingClient(client)
            mmx = matchmaking.MatchMakingClientExt(client)
            mme = matchmaking.MatchmakeExtensionClient(client)
            nat = nattraversal.NATTraversalClient(client)
            lan = o.lan_address or nexjoin.local_ip_towards(nex_host, nex_port)
            local = common.StationURL(scheme='prudp', address=lan, port=pia_port, natf=0, natm=0, pmp=0, sid=15, upnp=0)
            reg = await sc.register([local]); reg.result.raise_if_error()
            rvcid, public = reg.connection_id, reg.public_station
            log('registered: connection id (RVCID) %d, public station %s' % (rvcid, public))
            await mme.get_playing_session([tok['pid']])

            if o.gid:
                key = await mme.join_matchmake_session(o.gid, '')
                gid = o.gid
                log('joined session %d by id' % gid)
            else:
                attribs = [int(x) for x in o.attribs.split(',')] if o.attribs else nexjoin.REGULAR_ATTRIBS
                session = await mme.auto_matchmake_with_param_postpone(nexjoin.regular_battle_param(attribs))
                gid, key = session.id, session.session_key
                if session.host == tok['pid']:
                    log('no session to join: the server made a new one (%d) with the bot as host; leaving it' % gid)
                    await mmx.end_participation(gid, '')
                    return 3
                log('JOINED Regular Battle session %d (host pid %d, %d players)' % (gid, session.host, session.num_participants))
            st['gid'] = gid
            state('session')
            try:
                await nat.report_nat_properties(1, 2, 10)
                # Where the others reach this bot's Pia socket. NEX only saw the NEX socket.
                pub_addr, pub_port = o.public or (public['address'], pia_port)
                new_public = public.copy()
                new_public['address'] = pub_addr; new_public['port'] = pub_port; new_public['natm'] = 1; new_public['natf'] = 2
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
                host_addrs.sort(key=lambda a: 0 if is_private(a[0]) else 1)
                if o.remote_only:
                    far = [a for a in host_addrs if not is_private(a[0])]
                    if far: host_addrs = far
                if o.host_address:
                    h, _, pt = o.host_address.partition(':')
                    host_addrs.insert(0, (h, int(pt or host_addrs[0][1])))

                mine = dict(pid=tok['pid'], rvcid=rvcid, natm=1, natf=2)
                p = await peerlib.open_peer(
                    hub=hub, key=key, gid=gid, name=o.name,
                    public=dict(mine, addr=pub_addr, port=pub_port, type=3),
                    private=dict(mine, addr=lan, port=pia_port, type=0),
                    host_addrs=host_addrs, host_rvcid=host_rvcid or None, app=app, log=log,
                    trace=peerlib.make_trace(o.trace) if o.trace else None)
                p.host_probe_wait = o.probe_wait
                p.remote_only = o.remote_only
                # the session key decrypts the match's traffic: only for local test runs that trace it
                if o.trace: log('session key %s' % key.hex())
                log('Pia on UDP %d (public %s:%d); trying host at %s' % (pia_port, pub_addr, pub_port, host_addrs))
                natsrv.peer = p
                app.nat_flush = natsrv.flush
                # the peer is listening before the host is asked to probe, so its first probe is not lost
                try:
                    await nat.request_probe_initiation_ext(urls, new_public)
                    log('asked the server to have the host probe us')
                except Exception as e:
                    log('RequestProbeInitiationExt failed: %r' % e)
                my_urls = [station_url(lan, pia_port, tok['pid'], rvcid, 0),
                           station_url(pub_addr, pub_port, tok['pid'], rvcid, 3)]
                async def ask_probes(links):
                    targets = [station_url(l.addrs[0][0], l.addrs[0][1], l.pid, l.rvcid, 0) for l in links if l.addrs]
                    for mine_url in my_urls:
                        try:
                            await nat.request_probe_initiation_ext(targets, mine_url)
                        except Exception as e:
                            log('RequestProbeInitiationExt failed: %r' % e)
                    log('asked the server to have %d station(s) probe us' % len(links))
                app.ask_probes = ask_probes
                async def ask_back(u):
                    try:
                        for mine_url in (my_urls[1:] if o.remote_only else my_urls):
                            await nat.request_probe_initiation_ext([u], mine_url)
                        log('asked the server to have the station that is joining (rvcid %s) probe us' % u['RVCID'])
                    except Exception as e:
                        log('RequestProbeInitiationExt failed: %r' % e)
                natsrv.ours = (pub_addr, lan)
                natsrv.ask_back = ask_back
                ticker = asyncio.ensure_future(p.run())
                p.joined.add_done_callback(lambda f: f.result() and state('mesh'))
                waits = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(app.done.wait()), ticker]
                if o.seconds: waits.append(asyncio.ensure_future(asyncio.sleep(o.seconds)))
                if o.follow_host: waits.append(asyncio.ensure_future(st['changed'].wait()))
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                if o.follow_host and st['changed'].is_set():
                    log('session %d %s: leaving' % (gid, 'is gone' if st['gone'] else 'has a new host or owner'))
                if not ticker.done():
                    await p.leave()
                    await ticker
                for w in waits: w.cancel()
            finally:
                state('leaving')
                if not st['gone']:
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
    ap.add_argument('--public-address', help='ip[:port] the bot is reached at from outside (default: what the server saw, with the Pia port); with --bots the port counts up')
    ap.add_argument('--remote-only', action='store_true', help='as the server\'s bots: never use a station\'s private address, wait for the host\'s NAT probe')
    ap.add_argument('--host-address', help='ip[:port] to reach the host at, tried first')
    ap.add_argument('--wua', help='the game (.wua): stage collision and respawn points')
    ap.add_argument('--update', help='the game update directory (Pack/Static.pack)')
    ap.add_argument('--stages', help='stage data file from extract_stages.py, instead of --wua and --update')
    ap.add_argument('--matches', type=int, default=0, help='leave after this many battles (default: stay)')
    ap.add_argument('--seconds', type=float, default=0, help='leave after this long')
    ap.add_argument('--no-shoot', action='store_true')
    ap.add_argument('--immortal', action='store_true', help='ignore damage events aimed at the bot')
    ap.add_argument('--hunt', action='store_true', help='always walk toward the nearest enemy (for tests)')
    ap.add_argument('--status', help='write the bot\'s view of the battle to this JSON file while it plays')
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
