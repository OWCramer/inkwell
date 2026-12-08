#!/usr/bin/env python3
"""daemon.py: the server's bot service. Fills Regular Battle lobbies that stay short of players.

One process, run by supervisord on the Inkwell server (server/pod). It watches the Splatoon
server's matchmaking tables; when a Regular Battle session a real player hosts has waited
INKWELL_BOT_FILL_DELAY seconds without filling up, it signs bots in and has them join that session
until it holds INKWELL_BOT_FILL_TO players. Bots only ever join: they leave when the host leaves
or the session ends. Every bot is bot.play() with its own account and UDP port. NOTES-server.md
has the design and what is tested.

Environment (all optional; the pod's entrypoint sets the server ones):

    INKWELL_BOTS             1/on or 0/off; unset = on when /data/bots/enabled exists
    INKWELL_BOT_FILL_DELAY   seconds a session waits before bots join (20)
    INKWELL_BOT_FILL_TO      players a session is filled up to, bots included (4, at most 8)
    INKWELL_BOT_MAX          bots playing at once, all sessions together (30)
    INKWELL_BOT_NAMES        comma separated player names for the bots
    INKWELL_BOT_VERBOSE      1 = log every shot, hit and notification of every bot
    INKWELL_BOT_DIR          /data/bots: enabled, accounts.json, stages.bin
    INKWELL_BOT_PORT_MAP     /run/inkwell-bot-ports: lines "private public" (UDP ports)
    INKWELL_BOT_STATUS       /run/inkwell-bots.json, read by `admin.sh bots status`
    PUBLIC_IP                the address players reach this server at
    PN_SPLATOON_POSTGRES_URI the Splatoon server's database (read only here)

    python daemon.py --check     # print the configuration and what is missing, then exit
"""
import asyncio, json, os, random, signal, socket, subprocess, sys, time, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
for d in (os.path.join(HERE, '..', 'pia'), os.path.join(HERE, 'pia')):
    if os.path.isdir(d): sys.path.insert(0, d)

DEFAULT_NAMES = ['Inky', 'Blot', 'Splotch', 'Squidley', 'Calamari', 'Tako', 'Nori', 'Wasabi', 'Krill', 'Barnacle',
                 'Dribble', 'Squirt', 'Mollusk', 'Kelpie', 'Bubbles', 'Gill', 'Urchin', 'Puddle', 'Drizzle', 'Smudge',
                 'Tempura', 'Anchovy', 'Sardine', 'Scallop', 'Limpet', 'Plankton', 'Dollop', 'Splish', 'Mackerel', 'Wobble']
REGULAR_GAME_MODE, REGULAR_SYSTEM_TYPE = 0, 1            # nexjoin.REGULAR_*
REGULAR_ATTRIBS = [0, 80, 0, 0, 395316882, 0]
MAX_PLAYERS = 8
STAGGER = 4.0                 # seconds between two bots joining one session (as tested: NOTES-multi.md)
JOIN_TIMEOUT = 75.0           # a bot that is not in the mesh by then is stopped
MAX_FAILURES = 3              # bots that failed in one session before it is left alone
# Per-shot and per-packet lines of a bot's log, left out unless INKWELL_BOT_VERBOSE is set.
NOISE = ('event on clone', 'damage ', 'hit station', 'station ', '  station ', 'shooting at', 'ink tank', 'swimming',
         'out of the ink', 'NEX InitiateProbe', 'host station URL', 'registered:', 'asked the server', 'update_mesh',
         'connection report', 'bot respawned', 'bot splatted', 'intro state', 'host result event', 'match info event',
         'battle start event', 'host data-file hash', 'probing a new station', 'NAT probe answered', 'connecting to')


def log(msg):
    print(time.strftime('[%H:%M:%S]') + ' [bots] ' + msg, flush=True)


def env_flag(v):
    """'1', 'on', 'true', 'yes' -> True; '0', 'off', 'false', 'no' -> False; anything else None."""
    v = (v or '').strip().lower()
    return True if v in ('1', 'on', 'true', 'yes') else False if v in ('0', 'off', 'false', 'no') else None


class Config:
    def __init__(self, env=os.environ):
        g = env.get
        self.dir = g('INKWELL_BOT_DIR', '/data/bots')
        self.switch = env_flag(g('INKWELL_BOTS'))
        self.fill_delay = float(g('INKWELL_BOT_FILL_DELAY') or 20)
        self.fill_to = max(2, min(MAX_PLAYERS, int(g('INKWELL_BOT_FILL_TO') or 4)))
        self.max_bots = max(0, int(g('INKWELL_BOT_MAX') or 30))
        self.names = [n.strip()[:10] for n in (g('INKWELL_BOT_NAMES') or '').split(',') if n.strip()] or DEFAULT_NAMES
        self.port_map = g('INKWELL_BOT_PORT_MAP', '/run/inkwell-bot-ports')
        self.status = g('INKWELL_BOT_STATUS', '/run/inkwell-bots.json')
        self.stages = g('INKWELL_BOT_STAGES') or os.path.join(self.dir, 'stages.bin')
        self.accounts = os.path.join(self.dir, 'accounts.json')
        self.enabled_file = os.path.join(self.dir, 'enabled')
        self.public_ip = g('INKWELL_BOT_PUBLIC_IP') or g('PUBLIC_IP') or g('INKWELL_PUBLIC_IP') or ''
        self.lan_ip = g('INKWELL_BOT_LAN_IP') or ''
        self.db = g('PN_SPLATOON_POSTGRES_URI') or ''
        # The bots reach the servers inside the container, not through the public address.
        self.nex_auth = ('127.0.0.1', int(g('PN_SPLATOON_AUTHENTICATION_SERVER_PORT') or 6006))
        self.nex_secure = ('127.0.0.1', int(g('PN_SPLATOON_SECURE_SERVER_PORT') or 6007))
        self.http_local = g('INKWELL_BOT_HTTP', '127.0.0.1:80')      # the server's nginx
        # For running the service somewhere else (tests on a LAN): INKWELL_BOT_OUTSIDE=<proxy URL>
        # signs in the way a player's game does, through the game proxy and the public NEX
        # address, and treats the players as being on the same network.
        self.outside = g('INKWELL_BOT_OUTSIDE') or ''
        if self.outside: self.nex_auth = self.nex_secure = None; self.http_local = ''
        self.account_api = g('INKWELL_BOT_ACCOUNT_API', 'https://api.pretendo.cc' if self.outside else 'http://api.pretendo.cc')
        self.act = g('INKWELL_BOT_ACT', 'https://account.pretendo.cc' if self.outside else 'http://account.pretendo.cc')
        self.invite_cmd = g('INKWELL_BOT_INVITE_CMD', '/opt/inkwell/admin.sh invite 1 bot')
        self.poll = float(g('INKWELL_BOT_POLL') or 2)
        self.verbose = bool(env_flag(g('INKWELL_BOT_VERBOSE')))

    def enabled(self):
        return self.switch if self.switch is not None else os.path.exists(self.enabled_file)


def read_port_map(path):
    """{private port: public port} from lines "private public"; {} when the file is missing."""
    out = {}
    try:
        with open(path) as f:
            for line in f:
                p = line.split()
                if len(p) == 2 and p[0].isdigit() and p[1].isdigit(): out[int(p[0])] = int(p[1])
    except OSError:
        pass
    return out


# -------------------------------------------------------------------- which sessions get bots

def is_regular(row):
    """A Regular Battle session as consoles create it and search for it (NOTES-nex.md): the
    attributes a search compares (not 1, which orders results, nor 4)."""
    a = row['attribs'] or []
    return (row['game_mode'] == REGULAR_GAME_MODE and row['system_type'] == REGULAR_SYSTEM_TYPE and len(a) == 6
            and all(a[i] == REGULAR_ATTRIBS[i] for i in (0, 2, 3, 5)) and not row.get('password'))


class Track:
    """What the service remembers about one session."""
    def __init__(self, now, humans, host):
        self.humans = humans          # frozenset of real players' pids
        self.since = now              # when that set last changed
        self.host = host
        self.filled = None            # the real players in it when the first bots were sent
        self.no_more = False          # a real player joined after the bots: send no further bots
        self.failures = 0
        self.dead = None              # why this session gets no (more) bots


class Planner:
    """Decides, from the matchmaking rows, where bots go and which must leave. No I/O: decide()
    is called with the rows and what is running, and the daemon acts on its answer."""
    def __init__(self, cfg):
        self.cfg = cfg
        self.tracks = {}

    def decide(self, rows, bot_pids, running, now, free=None):
        """rows: [{'gid', 'host', 'max', 'participants', 'open', 'game_mode', 'system_type',
        'attribs', 'password'}]; bot_pids: every pool account's pid; running: {gid: number of
        this service's bots in or joining that session}; free: how many more bots may start
        (accounts and the global limit). Returns (joins {gid: count}, leaves {gid: reason})."""
        cfg = self.cfg
        joins, leaves = {}, {}
        if free is None: free = cfg.max_bots - sum(running.values())
        seen = set()
        for row in sorted(rows, key=lambda r: r['gid']):
            gid = row['gid']; seen.add(gid)
            parts = list(dict.fromkeys(row['participants'] or []))
            humans = frozenset(p for p in parts if p not in bot_pids)
            bots_in = len(parts) - len(humans)
            mine = running.get(gid, 0)
            t = self.tracks.get(gid)
            if t is None: t = self.tracks[gid] = Track(now, humans, row['host'])
            if humans != t.humans:
                if t.filled is not None and humans - t.filled: t.no_more = True
                t.humans, t.since = humans, now
            if row['host'] != t.host or row['host'] not in humans:
                # Bots cannot follow a session to a new host (no host migration in peer.py), and
                # a session whose host changed while bots were in it is left alone afterwards.
                if mine:
                    leaves[gid] = 'the host left'
                    t.dead = t.dead or 'the host left'
                elif t.filled is None:
                    t.host, t.since = row['host'], now
                continue
            if t.dead or t.no_more or not is_regular(row) or not row['open']: continue
            if bots_in > mine: continue                     # bots of an earlier run still listed: wait for the server to drop them
            if t.failures >= MAX_FAILURES:
                t.dead = '%d bots failed there' % t.failures
                continue
            if t.filled is None and now - t.since < cfg.fill_delay: continue
            want = min(cfg.fill_to, row['max'] or MAX_PLAYERS) - len(humans) - mine
            want = min(want, free)
            if want > 0:
                joins[gid] = want; free -= want
                if t.filled is None: t.filled = humans
        for gid in list(self.tracks):
            if gid not in seen:
                if running.get(gid): leaves[gid] = 'the session is gone'
                else: del self.tracks[gid]
        return joins, leaves

    def failed(self, gid):
        t = self.tracks.get(gid)
        if t: t.failures += 1

    def give_up(self, gid, why):
        t = self.tracks.get(gid)
        if t: t.dead = why


# -------------------------------------------------------------------- the database

SESSIONS_SQL = '''SELECT g.id, g.host_pid::bigint, g.max_participants, g.participants::bigint[],
    ms.open_participation, ms.game_mode, ms.matchmake_system_type, ms.attribs,
    (ms.user_password_enabled OR ms.system_password_enabled)
  FROM matchmaking.gatherings g JOIN matchmaking.matchmake_sessions ms ON ms.id = g.id
  WHERE g.registered = true AND g.type = 'MatchmakeSession' '''


def row_from_db(r):
    return {'gid': int(r[0]), 'host': int(r[1] or 0), 'max': r[2], 'participants': [int(p) for p in (r[3] or [])],
            'open': bool(r[4]), 'game_mode': r[5], 'system_type': r[6], 'attribs': [int(a) for a in (r[7] or [])],
            'password': bool(r[8])}


class Database:
    """The Splatoon server's Postgres, read only: the registered matchmake sessions."""
    def __init__(self, uri):
        self.uri = uri; self.con = None

    def connect(self):
        import pg8000.native
        u = urllib.parse.urlsplit(self.uri)
        self.con = pg8000.native.Connection(
            user=urllib.parse.unquote(u.username or 'postgres'), password=urllib.parse.unquote(u.password or ''),
            host=u.hostname or '127.0.0.1', port=u.port or 5432, database=u.path.lstrip('/') or 'splatoon', timeout=10)
        self.con.run('SET default_transaction_read_only = on')

    def sessions(self):
        """Blocking; raises when the database or its tables are not there (yet)."""
        try:
            if self.con is None: self.connect()
            return [row_from_db(r) for r in self.con.run(SESSIONS_SQL)]
        except Exception:
            try:
                if self.con: self.con.close()
            except Exception: pass
            self.con = None
            raise


# -------------------------------------------------------------------- bot accounts

class Accounts:
    """The bots' own accounts: made by this service through the account server's sign-up, kept in
    accounts.json (mode 600) on the persistent volume. It never reads anybody else's credentials."""
    def __init__(self, cfg):
        self.cfg = cfg
        self.list = []
        self.busy = set()             # pids signed in right now
        if os.path.exists(cfg.accounts):
            with open(cfg.accounts) as f: self.list = json.load(f)['accounts']

    def save(self):
        os.makedirs(os.path.dirname(self.cfg.accounts), exist_ok=True)
        tmp = self.cfg.accounts + '.tmp'
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
            json.dump({'accounts': self.list}, f, indent=1)
        os.replace(tmp, self.cfg.accounts)

    def pids(self): return {a['pid'] for a in self.list}

    def http(self):
        import nexjoin
        return nexjoin.Http(self.cfg.outside or None, local=self.cfg.http_local or None)

    def invite(self):
        """An invite code from the server's own admin tool, for when sign-up is invite-only."""
        out = subprocess.run(self.cfg.invite_cmd, shell=True, capture_output=True, text=True, timeout=60)
        code = (out.stdout.strip().splitlines() or [''])[-1].strip()
        if out.returncode or not code: raise RuntimeError('could not make an invite code: %s' % (out.stderr.strip() or out.stdout.strip())[-200:])
        return code

    def create(self):
        """Blocking: sign one more account up."""
        import nexjoin
        name = self.cfg.names[len(self.list) % len(self.cfg.names)]
        http = self.http()
        try:
            acct = nexjoin.register_account(http, self.cfg.account_api, mii_name=name)
        except RuntimeError as e:
            if 'invite' not in str(e).lower(): raise
            acct = nexjoin.register_account(http, self.cfg.account_api, invite_code=self.invite(), mii_name=name)
        acct['name'] = name
        self.list.append(acct); self.save()
        log('made bot account %s (pid %d), player name %s' % (acct['username'], acct['pid'], name))
        return acct

    def take(self, avoid_names=()):
        """A free account, if possible with a player name nobody in the session has."""
        free = [a for a in self.list if a['pid'] not in self.busy]
        if not free: return None
        fresh = [a for a in free if a.get('name') not in avoid_names]
        a = random.choice(fresh or free)
        self.busy.add(a['pid'])
        return a

    def release(self, a): self.busy.discard(a['pid'])

    def sign_in(self, acct):
        import nexjoin
        return acct, nexjoin.nex_token(self.http(), self.cfg.act, acct)


# -------------------------------------------------------------------- the service

class BotRun:
    def __init__(self, gid, acct, port):
        self.gid, self.acct, self.port = gid, acct, port
        self.stop = asyncio.Event()
        self.state = 'waiting'
        self.started = time.time()
        self.in_mesh = False
        self.task = None
        self.app = None


class Service:
    def __init__(self, cfg):
        self.cfg = cfg
        self.planner = Planner(cfg)
        self.accounts = Accounts(cfg)
        self.db = Database(cfg.db)
        self.store = None; self.store_mtime = None
        self.hubs = {}                # private port -> peer.Hub
        self.ports = {}               # private port -> public port
        self.ports_mtime = None
        self.runs = []                # BotRun
        self.why = 'starting'         # why no session is being filled, for the status file
        self.said = None
        self.stopping = asyncio.Event()
        self.rows = []
        self.lan_ip = None

    def say(self, why):
        """Log a reason once, not at every poll."""
        self.why = why
        if why != self.said: self.said = why; log(why)

    # ---- things the bots need

    def load_stages(self):
        try: m = os.path.getmtime(self.cfg.stages)
        except OSError: m = None
        if m == self.store_mtime: return
        self.store_mtime = m
        if m is None:
            self.store = None; return
        import bot
        try:
            self.store = bot.FileStageStore(self.cfg.stages, log)
        except Exception as e:
            self.store = None
            log('stage data %s cannot be read: %r' % (self.cfg.stages, e)); return
        missing = sorted(set(bot.STAGE_IDS.values()) - set(self.store.respawns))
        if missing: log('no stage data for %s: bots leave a session when the host picks one of them' % ', '.join(missing))

    async def open_ports(self):
        """The UDP sockets, one per private port in the port map. Bots of one session never share
        one; bots of different sessions do (the hub tells them apart by session key)."""
        try: m = os.path.getmtime(self.cfg.port_map)
        except OSError: m = None
        if m == self.ports_mtime: return
        self.ports_mtime = m
        ports = read_port_map(self.cfg.port_map)
        if ports != self.ports:
            log('UDP ports (private -> public): %s' % (', '.join('%d -> %d' % kv for kv in sorted(ports.items())) or 'none'))
        self.ports = ports
        import peer as peerlib
        for port in sorted(ports):
            if port in self.hubs: continue
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.bind(('0.0.0.0', port))
            except OSError as e:
                log('cannot bind UDP port %d: %s' % (port, e)); sock.close(); continue
            sock.setblocking(False)
            self.hubs[port] = await peerlib.open_hub(sock)

    async def grow_pool(self):
        """Make accounts until there is one per bot that may play at once."""
        loop = asyncio.get_event_loop()
        while len(self.accounts.list) < self.cfg.max_bots and not self.stopping.is_set():
            try:
                await loop.run_in_executor(None, self.accounts.create)
            except Exception as e:
                self.say('cannot make bot accounts yet: %s' % e)
                return False
        return True

    def ready(self):
        """None when sessions can be filled, else the reason they cannot."""
        cfg = self.cfg
        if not cfg.enabled(): return 'bots are switched off (%s)' % ('INKWELL_BOTS' if cfg.switch is False else 'no %s; `admin.sh bots on`' % cfg.enabled_file)
        if cfg.max_bots < 1: return 'bots disabled: INKWELL_BOT_MAX is 0'
        if self.store is None: return 'bots disabled: no stage data at %s (make it with tools/bot/extract_stages.py)' % cfg.stages
        if not cfg.public_ip: return 'bots disabled: the public address is not known (PUBLIC_IP)'
        usable = [p for p in self.ports if p in self.hubs]
        if not usable: return 'bots disabled: no UDP port for them in %s (publish 7000-7006/udp)' % cfg.port_map
        if not cfg.db and type(self.db) is Database: return 'bots disabled: PN_SPLATOON_POSTGRES_URI is not set'
        return None

    # ---- one bot

    def start_bot(self, gid, k):
        used = {r.port for r in self.runs if r.gid == gid}
        free = [p for p in sorted(self.ports) if p in self.hubs and p not in used]
        if not free: return False
        load = {p: sum(1 for r in self.runs if r.port == p) for p in free}
        port = min(free, key=lambda p: (load[p], p))
        acct = self.accounts.take({r.acct.get('name') for r in self.runs if r.gid == gid})
        if acct is None: return False
        run = BotRun(gid, acct, port)
        self.runs.append(run)
        run.task = asyncio.ensure_future(self.run_bot(run, k * STAGGER))
        return True

    async def run_bot(self, run, delay):
        import bot, nexjoin
        cfg = self.cfg
        name = run.acct.get('name') or 'Bot'
        tag = '[session %d %s] ' % (run.gid, name)
        def blog(msg):
            if cfg.verbose or not msg.startswith(NOISE): print(time.strftime('[%H:%M:%S]') + ' [bots] ' + tag + msg, flush=True)
        def on_state(what):
            run.state = what
            if what == 'mesh': run.in_mesh = True
        why = None
        try:
            if delay:
                try: await asyncio.wait_for(run.stop.wait(), delay)
                except asyncio.TimeoutError: pass
            if run.stop.is_set(): return
            run.state = 'signing in'
            if self.lan_ip is None:
                try:    # this machine's own address, as a console reports its LAN address
                    self.lan_ip = cfg.lan_ip or nexjoin.local_ip_towards(cfg.public_ip if not bot.is_private(cfg.public_ip) else '192.0.2.1', 9)
                except OSError:
                    self.lan_ip = '127.0.0.1'
            o = bot.options(
                sign_in=lambda: self.accounts.sign_in(run.acct), nex_auth=cfg.nex_auth, nex_secure=cfg.nex_secure,
                gid=run.gid, name=name, public=(cfg.public_ip, self.ports[run.port]), lan_address=self.lan_ip,
                remote_only=not cfg.outside, probe_wait=0.0 if cfg.outside else 2.0, follow_host=True,
                leave_unknown_stage=True, on_state=on_state, quiet=not cfg.verbose)
            run.app = bot.BotApp(o, random.Random(), blog, self.store)
            await bot.play(o, run.app, self.hubs[run.port], run.port, run.stop, blog)
        except asyncio.CancelledError:
            why = 'stopped'
        except Exception as e:
            why = repr(e)
        finally:
            self.runs.remove(run)
            # the server keeps a pid's old connection for a moment: do not reuse the account at once
            asyncio.get_event_loop().call_later(40, self.accounts.release, run.acct)
            missing = run.app and run.app.missing_stage
            if missing:
                self.planner.give_up(run.gid, 'no stage data for %s' % missing)
                log('session %d plays %s, which there is no stage data for: no bots for it' % (run.gid, missing))
            elif not run.stop.is_set():
                # also when it was connected and dropped out: do not rejoin one session for ever
                self.planner.failed(run.gid)
                if why or not run.in_mesh: blog('failed: %s' % (why or 'never connected to the host'))
            log('%s left session %d (%d bots playing)' % (name, run.gid, len(self.runs)))

    async def watchdog(self):
        now = time.time()
        for r in list(self.runs):
            if not r.in_mesh and now - r.started > JOIN_TIMEOUT and not r.stop.is_set():
                log('session %d %s: not connected after %d s; stopping it' % (r.gid, r.acct.get('name'), JOIN_TIMEOUT))
                r.stop.set()
                asyncio.get_event_loop().call_later(15, r.task.cancel)

    # ---- the loop

    async def step(self):
        cfg = self.cfg
        self.load_stages()
        await self.open_ports()
        why = self.ready()
        if why is None:
            await self.grow_pool()
            if not self.accounts.list: why = self.why
        loop = asyncio.get_event_loop()
        try:
            self.rows = await loop.run_in_executor(None, self.db.sessions)
        except Exception as e:
            if why is None: self.say('cannot read the sessions yet: %s' % str(e).splitlines()[0][:200])
            return                                    # bots that are playing stay; the next poll tries again
        running = {}
        for r in self.runs: running[r.gid] = running.get(r.gid, 0) + 1
        free = min(cfg.max_bots - len(self.runs), len(self.accounts.list) - len(self.accounts.busy)) if why is None else 0
        joins, leaves = self.planner.decide(self.rows, self.accounts.pids(), running, time.monotonic(), free)
        for gid, reason in leaves.items():
            for r in self.runs:
                if r.gid == gid and not r.stop.is_set():
                    log('session %d: %s; %s leaves' % (gid, reason, r.acct.get('name'))); r.stop.set()
        if why is not None:
            self.say(why)
        else:
            self.say('filling sessions: up to %d players after %d s, at most %d bots' % (cfg.fill_to, cfg.fill_delay, cfg.max_bots))
            for gid, n in joins.items():
                row = next(r for r in self.rows if r['gid'] == gid)
                started = sum(1 for k in range(n) if self.start_bot(gid, k))
                log('session %d (host %d, %d players) has waited: sending %d bot%s' % (gid, row['host'], len(set(row['participants'])), started, '' if started == 1 else 's'))
        await self.watchdog()

    def write_status(self):
        cfg = self.cfg
        pids = self.accounts.pids()
        d = {'time': time.time(), 'enabled': cfg.enabled(), 'state': self.why, 'fill_delay': cfg.fill_delay, 'fill_to': cfg.fill_to,
             'max_bots': cfg.max_bots, 'accounts': len(self.accounts.list), 'public_ip': cfg.public_ip,
             'ports': {str(k): v for k, v in sorted(self.ports.items())},
             'stages': sorted(self.store.respawns) if self.store else [],
             'bots': [{'session': r.gid, 'name': r.acct.get('name'), 'account': r.acct['username'], 'port': r.port, 'state': r.state,
                       'seconds': int(time.time() - r.started), 'stage': r.app and r.app.stage_name} for r in self.runs],
             'sessions': [{'id': r['gid'], 'host': r['host'], 'open': r['open'], 'regular': is_regular(r),
                           'players': len(set(r['participants']) - pids), 'bots': len(set(r['participants']) & pids),
                           'note': getattr(self.planner.tracks.get(r['gid']), 'dead', None)} for r in self.rows]}
        try:
            tmp = cfg.status + '.tmp'
            with open(tmp, 'w') as f: json.dump(d, f)
            os.replace(tmp, cfg.status)
        except OSError:
            pass

    async def run(self):
        log('bot service started (stage data %s, accounts %s)' % (self.cfg.stages, self.cfg.accounts))
        while not self.stopping.is_set():
            try:
                await self.step()
            except Exception as e:
                import traceback; traceback.print_exc()
                log('error: %r' % e)
            self.write_status()
            try: await asyncio.wait_for(self.stopping.wait(), self.cfg.poll)
            except asyncio.TimeoutError: pass
        if self.runs:
            log('stopping: %d bots leave their sessions' % len(self.runs))
            for r in self.runs: r.stop.set()
            await asyncio.wait([r.task for r in self.runs], timeout=10)
        self.why = 'stopped'; self.write_status()
        log('bot service stopped')


def check(cfg):
    print('switch       : %s' % ('on' if cfg.enabled() else 'off'))
    print('fill         : to %d players after %g s, at most %d bots' % (cfg.fill_to, cfg.fill_delay, cfg.max_bots))
    print('stage data   : %s (%s)' % (cfg.stages, 'present' if os.path.exists(cfg.stages) else 'MISSING'))
    print('accounts     : %s (%s)' % (cfg.accounts, 'present' if os.path.exists(cfg.accounts) else 'made at first start'))
    print('public IP    : %s' % (cfg.public_ip or 'NOT SET'))
    print('UDP ports    : %s' % (read_port_map(cfg.port_map) or 'none in %s' % cfg.port_map))
    print('database     : %s' % ('set' if cfg.db else 'NOT SET'))
    print('NEX          : %s' % ('%s:%d, secure %s:%d' % (cfg.nex_auth + cfg.nex_secure) if cfg.nex_auth else 'the public address, through proxy %s' % cfg.outside))


def main():
    cfg = Config()
    if '--check' in sys.argv[1:]:
        return check(cfg)
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    svc = Service(cfg)
    for sig in (signal.SIGINT, signal.SIGTERM): loop.add_signal_handler(sig, svc.stopping.set)
    try:
        loop.run_until_complete(svc.run())
    finally:
        loop.close()


if __name__ == '__main__':
    main()
