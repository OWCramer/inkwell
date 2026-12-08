#!/usr/bin/env python3
"""nexjoin.py: sign in as a bot and join (or create) a Regular Battle matchmake session
on the Inkwell Splatoon NEX server, the way a console does.

    python3 nexjoin.py --manifest https://<pod>-8790.proxy.runpod.net/manifest.json

Needs the `nintendoclients` package (kinnay's NintendoClients). See NOTES-nex.md.
Bot credentials are kept in .bot-accounts.json next to this file (do not commit it).
"""
import argparse
import asyncio
import hashlib
import base64
import json
import logging
import os
import secrets
import signal
import socket
import ssl
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from nintendo.nex import (
    authentication, backend, common, matchmaking, nattraversal, notification,
    prudp, secure, settings,
)

HERE = os.path.dirname(os.path.abspath(__file__))
ACCOUNTS_FILE = os.path.join(HERE, ".bot-accounts.json")

# --- Splatoon (Wii U) NEX constants: see NOTES-nex.md ---
ACCESS_KEY = "6f599f81"
NEX_VERSION = 30815              # 3.8.15, PRUDP v1
GAME_SERVER_ID = "10162B00"
TITLE_ID = "0005000010176900"    # any of the three regional title ids works
# NNAS client id/secret every Wii U sends (account server: middleware/client-header.ts)
NNAS_CLIENT_ID = "a2efa818a34fa16b8afbc8a74eba3eda"
NNAS_CLIENT_SECRET = "c91cdb5658bd4954ade78533a339cf9a"

# Regular Battle session, as consoles create it (matchmaking.matchmake_sessions rows).
REGULAR_GAME_MODE = 0
REGULAR_ATTRIBS = [0, 80, 0, 0, 395316882, 0]
REGULAR_SYSTEM_TYPE = 1
REGULAR_MIN, REGULAR_MAX = 1, 8
REGULAR_POLICY = 95
REGULAR_FLAGS = 2576             # 0xA10
REGULAR_PARAM = {"@SR": True, "@GIR": True}

NOTIFY = {
    3001: "participant joined", 3002: "participation cancelled",
    3007: "participant disconnected", 3008: "participant left",
    4000: "ownership changed", 109000: "gathering unregistered",
    110000: "host changed", 122000: "switched gathering",
}


def log(*a):
    print(time.strftime("[%H:%M:%S]"), *a, flush=True)


# ---------------------------------------------------------------- HTTP (via the proxy)

class Http:
    """All pretendo.cc hosts only exist behind the network's proxy; TLS is not verified."""

    def __init__(self, proxy, local=None):
        """local: "ip:port" of the server's own nginx. Every request then goes there over plain
        HTTP with the URL's host name as Host header (what the game proxy does), for code running
        on the server itself."""
        self.local = local
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers = [urllib.request.HTTPSHandler(context=ctx)]
        if proxy:
            handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
        self.opener = urllib.request.build_opener(*handlers)

    def request(self, method, url, headers=None, body=None):
        headers = dict(headers or {})
        if self.local:
            u = urllib.parse.urlsplit(url)
            headers["Host"] = u.netloc
            url = urllib.parse.urlunsplit(("http", self.local, u.path, u.query, ""))
        req = urllib.request.Request(url, data=body, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=20) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()


def fetch_manifest(url):
    # RunPod's HTTP proxy answers 403 to the default Python user agent
    req = urllib.request.Request(url, headers={"User-Agent": "inkwell-bot/0.1"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


# ---------------------------------------------------------------- bot accounts

def random_password():
    # letters and digits, never three equal in a row (account server password rules)
    alphabet = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(16))
        if (any(c.isalpha() for c in pw) and any(c.isdigit() for c in pw)
                and not any(pw[i] == pw[i + 1] == pw[i + 2] for i in range(14))):
            return pw


def api_json(http, method, url, body=None, token=None):
    headers = {"User-Agent": "inkwell-bot/0.1", "Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    status, data = http.request(method, url, headers, json.dumps(body).encode() if body else None)
    try:
        parsed = json.loads(data)
    except ValueError:
        parsed = {}
    if status >= 300:
        raise RuntimeError("account API %s %s: %s %s" % (method, url, status, parsed.get("error", data[:200])))
    return parsed


def load_accounts():
    if os.path.exists(ACCOUNTS_FILE):
        with open(ACCOUNTS_FILE) as f:
            return json.load(f)
    return {}


def save_accounts(store):
    tmp = ACCOUNTS_FILE + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(store, f, indent=2)
    os.replace(tmp, ACCOUNTS_FILE)


def register_account(http, api, invite_code=None, mii_name="Bot"):
    """Sign a new bot account up with a generated name and password."""
    username = "bot-" + secrets.token_hex(4)          # 6-16 chars of [A-Za-z0-9_.-]
    acct = {"username": username, "email": username + "@bots.invalid", "password": random_password()}
    body = {"username": username, "email": acct["email"], "mii_name": mii_name,
            "password": acct["password"], "password_confirm": acct["password"]}
    if invite_code:
        body["invite_code"] = invite_code
    tokens = api_json(http, "POST", api + "/v1/register", body)
    profile = api_json(http, "GET", api + "/v1/user", token=tokens["access_token"])
    acct["pid"] = profile["pid"]
    return acct


def get_bot_account(http, api, index, invite_code=None):
    """Reuse bot number `index` for this account server, or sign one up."""
    store = load_accounts()
    bots = store.setdefault(api, [])
    if index < len(bots):
        return bots[index]
    if index > len(bots):
        raise SystemExit("bot %d does not exist yet; create bot %d first" % (index, len(bots)))
    acct = register_account(http, api, invite_code)
    bots.append(acct)
    save_accounts(store)
    log("created bot account %s (pid %d)" % (acct["username"], acct["pid"]))
    return acct


# ---------------------------------------------------------------- NNAS (what the console does)

def fake_device_cert():
    """The certificate Cemu sends with blank online files: ECDSA type, name NG00000000,
    not a Wii U issuer, signature invalid. Inkwell's account server lets exactly this through
    (with X-Nintendo-Device-ID: 0 and no serial number)."""
    cert = bytearray(0x180)
    struct.pack_into(">I", cert, 0, 0x00010005)
    cert[0x80:0x80 + 26] = b"Root-CA00000000-MS00000000"
    struct.pack_into(">I", cert, 0xC0, 2)
    cert[0xC4:0xC4 + 10] = b"NG00000000"
    return base64.b64encode(bytes(cert)).decode()


def nnas_headers(extra=None):
    h = {
        "X-Nintendo-Client-ID": NNAS_CLIENT_ID,
        "X-Nintendo-Client-Secret": NNAS_CLIENT_SECRET,
        "X-Nintendo-Platform-ID": "1",
        "X-Nintendo-Device-Type": "2",
        "X-Nintendo-Device-ID": "0",
        "X-Nintendo-System-Version": "0270",
        "X-Nintendo-Region": "2",
        "X-Nintendo-Country": "US",
        "X-Nintendo-Environment": "L1",
        "X-Nintendo-FPD-Version": "0000",
        "X-Nintendo-Title-ID": TITLE_ID,
        "X-Nintendo-Device-Cert": fake_device_cert(),
        "Accept-Language": "en",
        "Accept": "*/*",
    }
    h.update(extra or {})
    return h


def nnas_xml(status, data, what):
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise RuntimeError("%s: HTTP %s, not XML: %r" % (what, status, data[:200]))
    err = root if root.tag == "error" else root.find("error")
    if root.tag in ("errors", "error") and err is not None:
        raise RuntimeError("%s: NNAS error %s: %s" % (what, err.findtext("code"), err.findtext("message")))
    return root


def nex_token(http, act_url, acct):
    """OAuth password grant with the console's password hash, then the NEX token."""
    pw_hash = hashlib.sha256(struct.pack("<I", acct["pid"]) + b"\x02\x65\x43\x46" + acct["password"].encode()).hexdigest()
    body = urllib.parse.urlencode({
        "grant_type": "password", "user_id": acct["username"],
        "password": pw_hash, "password_type": "hash",
    }).encode()
    status, data = http.request("POST", act_url + "/v1/api/oauth20/access_token/generate",
                                nnas_headers({"Content-Type": "application/x-www-form-urlencoded"}), body)
    access = nnas_xml(status, data, "access_token").findtext("access_token/token")
    status, data = http.request("GET", act_url + "/v1/api/provider/nex_token/@me?game_server_id=" + GAME_SERVER_ID,
                                nnas_headers({"Authorization": "Bearer " + access}))
    t = nnas_xml(status, data, "nex_token")
    return {"host": t.findtext("host"), "port": int(t.findtext("port")), "pid": int(t.findtext("pid")),
            "password": t.findtext("nex_password"), "token": t.findtext("token")}


# ---------------------------------------------------------------- NEX

def _accept_server_syn(cls):
    """nex-go signs its SYN/ACK before it fills in the negotiated version option, so the
    signature never matches what it sends (when the client asks for a minor version above 0,
    as the console does). The console does not check it; neither do we."""
    original = cls.process_syn

    async def process_syn(self, packet):
        packet.signature = self._packet_encoder.calc_packet_signature(packet, b"", b"")
        await original(self, packet)

    cls.process_syn = process_syn


_accept_server_syn(prudp.PRUDPClient)


def _read_whole_session(cls):
    """The server answers with structure version 0 for sessions it loads from its database
    (anything we join or look up) yet still writes every NEX 3.8 field. NintendoClients keys
    the later fields on the structure version; always read them."""
    original = cls.load

    def load(self, stream, version):
        original(self, stream, 3)

    cls.load = load


_read_whole_session(matchmaking.MatchmakeSession)


class SearchCriteria(common.Structure):
    """MatchmakeSessionSearchCriteria in the NEX 3.8 layout. NintendoClients stops at
    vacant_participants for NEX 3.x, but the server (nex-protocols-go) also reads the
    3.6-3.8 fields and rejects the request without them."""

    def __init__(self):
        super().__init__()
        self.attribs = ["", "", "", "", "", ""]
        self.game_mode = ""
        self.min_participants = ""
        self.max_participants = ""
        self.matchmake_system = ""
        self.vacant_only = True
        self.exclude_locked = True
        self.exclude_non_host_pid = True
        self.selection_method = 0
        self.vacant_participants = 1
        self.param = matchmaking.MatchmakeParam()
        self.exclude_user_password = True
        self.exclude_system_password = True
        self.refer_gid = 0

    def max_version(self, settings):
        return 3

    def save(self, stream, version):
        stream.list(self.attribs, stream.string)
        stream.string(self.game_mode)
        stream.string(self.min_participants)
        stream.string(self.max_participants)
        stream.string(self.matchmake_system)
        stream.bool(self.vacant_only)
        stream.bool(self.exclude_locked)
        stream.bool(self.exclude_non_host_pid)
        stream.u32(self.selection_method)
        stream.u16(self.vacant_participants)
        stream.add(self.param)
        stream.bool(self.exclude_user_password)
        stream.bool(self.exclude_system_password)
        stream.u32(self.refer_gid)


class AutoMatchmakeParam(common.Structure):
    """AutoMatchmakeParam without the block list that NEX 4 added."""

    def __init__(self, session, criteria):
        super().__init__()
        self.session = session
        self.criteria = criteria

    def save(self, stream, version):
        stream.add(self.session)
        stream.list([], stream.pid)       # additional participants
        stream.u32(0)                     # gid for participation check
        stream.u32(0)                     # auto matchmake option
        stream.string("")                 # join message
        stream.u16(1)                     # participation count
        stream.list(self.criteria, stream.add)
        stream.list([], stream.u32)       # target gids


def regular_battle_param(attribs):
    s = matchmaking.MatchmakeSession()
    s.id = 0
    s.owner = 0
    s.host = 0
    s.min_participants = REGULAR_MIN
    s.max_participants = REGULAR_MAX
    s.participation_policy = REGULAR_POLICY
    s.policy_argument = 0
    s.flags = REGULAR_FLAGS
    s.state = 0
    s.description = ""
    s.game_mode = REGULAR_GAME_MODE
    s.attribs = list(attribs)
    s.open_participation = True
    s.matchmake_system = REGULAR_SYSTEM_TYPE
    s.application_data = b""
    s.num_participants = 0
    s.progress_score = 100
    s.session_key = b""
    s.option = 0
    s.param = matchmaking.MatchmakeParam()
    s.param.param = dict(REGULAR_PARAM)
    s.started_time = common.DateTime(0)
    s.user_password = ""
    s.refer_gid = 0
    s.user_password_enabled = False
    s.system_password_enabled = False

    c = SearchCriteria()
    # attribute 1 is only used for ordering; the server blanks attribute 4 before searching
    c.attribs = [str(attribs[0]), str(attribs[1]), str(attribs[2]), str(attribs[3]), "", str(attribs[5])]
    c.game_mode = str(REGULAR_GAME_MODE)
    c.min_participants = str(REGULAR_MIN)
    c.max_participants = str(REGULAR_MAX)
    c.matchmake_system = str(REGULAR_SYSTEM_TYPE)
    return AutoMatchmakeParam(s, [c])


def secure_server_at(be, host, port):
    """Make this BackEndClient reach the secure server at host:port instead of the address in
    the login answer (the public one, which a bot on the server itself need not go through)."""
    original = be._login_old

    async def login_old(username, auth_info):
        result = await original(username, auth_info)
        result.secure_station["address"] = host
        result.secure_station["port"] = port
        return result

    be._login_old = login_old


class Notifications(notification.NotificationServer):
    def __init__(self, state, log=log):
        super().__init__()
        self.state = state
        self.log = log

    async def process_notification_event(self, client, event):
        name = NOTIFY.get(event.type, "?")
        self.log("notification %d (%s): from pid %d, gid %d, param2 %d, param3 %d %r"
            % (event.type, name, event.pid, event.param1, event.param2, event.param3, event.text))
        st = self.state
        if event.param1 != st.get("gid"):
            return
        if event.type == 3001:
            st["participants"].add(event.param2)
        elif event.type in (3002, 3007, 3008):
            st["participants"].discard(event.param2)
        elif event.type in (4000, 110000):
            st["changed"].set()
        elif event.type == 109000:
            st["gone"] = True
            st["changed"].set()


class NatTraversal(nattraversal.NATTraversalServer):
    async def initiate_probe(self, client, station_to_probe):
        # A peer asked the server to make us punch a hole towards it: Pia's cue to connect.
        log("NAT probe request: peer station %s" % station_to_probe)


def local_ip_towards(host, port):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, port))
        return s.getsockname()[0]
    finally:
        s.close()


async def show_session(mm, state, session=None):
    gid = state["gid"]
    try:
        r = await mm.find_by_single_id(gid)
        if r.result:
            state["host"], state["owner"] = r.gathering.host, r.gathering.owner
            session = session or r.gathering
    except Exception as e:
        log("FindBySingleID failed: %s" % e)
    try:
        urls = await mm.get_session_urls(gid)
    except Exception as e:
        urls = []
        log("GetSessionURLs failed: %s" % e)
    print("  gid (session id) : %d" % gid)
    if session is not None:
        if session.session_key:
            state["key"] = session.session_key
        print("  session key      : %s" % state.get("key", b"").hex())
        print("  game mode/attribs: %d %s, system type %d, progress %d, open %s"
              % (session.game_mode, session.attribs, session.matchmake_system,
                 session.progress_score, session.open_participation))
        print("  participants     : %d of %d" % (session.num_participants, session.max_participants))
    print("  host pid         : %d   owner pid: %d" % (state["host"], state["owner"]))
    print("  known pids       : %s" % sorted(state["participants"] | {state["host"]}))
    print("  host station URLs:")
    for u in urls:
        print("    %s" % u)
    sys.stdout.flush()


async def run(args):
    manifest = fetch_manifest(args.manifest)
    net = manifest["network"]
    api = net["accountApi"].rstrip("/")
    act = net["urls"]["act"].rstrip("/")
    http = Http(net.get("proxyServer"))

    acct = get_bot_account(http, api, args.bot, args.invite_code)
    tok = nex_token(http, act, acct)
    log("bot %s pid %d; NEX auth server %s:%d" % (acct["username"], tok["pid"], tok["host"], tok["port"]))

    s = settings.default()
    s.configure(ACCESS_KEY, NEX_VERSION)
    # NintendoClients defaults are for the Switch; these are what the Wii U game sends.
    s["prudp.version"] = 1
    s["prudp.minor_version"] = 4
    s["prudp.supported_functions"] = 1
    s["nex.struct_header"] = 1

    auth = authentication.AuthenticationInfo()
    auth.token = tok["token"]
    auth.ngs_version = 3
    auth.token_type = 1
    auth.server_version = 0

    state = {"gid": None, "host": 0, "owner": 0, "participants": {tok["pid"]},
             "changed": asyncio.Event(), "gone": False}
    servers = [Notifications(state), NatTraversal()]

    # The UDP port our Pia endpoint will use. Held open so the port stays ours.
    pia = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    pia.bind(("0.0.0.0", args.pia_port))
    pia_port = pia.getsockname()[1]

    async with backend.connect(s, tok["host"], tok["port"]) as be:
        async with be.login(str(tok["pid"]), tok["password"], auth, servers) as client:
            log("logged in to the secure server")
            sc = secure.SecureConnectionClient(client)
            mm = matchmaking.MatchMakingClient(client)
            mmx = matchmaking.MatchMakingClientExt(client)
            mme = matchmaking.MatchmakeExtensionClient(client)
            nat = nattraversal.NATTraversalClient(client)

            local = common.StationURL(
                scheme="prudp", address=local_ip_towards(tok["host"], tok["port"]), port=pia_port,
                natf=0, natm=0, pmp=0, sid=15, upnp=0)
            reg = await sc.register([local])
            reg.result.raise_if_error()
            public = reg.public_station
            log("registered: connection id %d" % reg.connection_id)
            log("  local station : %s" % local)
            log("  public station: %s" % public)

            await mme.get_playing_session([tok["pid"]])

            attribs = [int(x) for x in args.attribs.split(",")] if args.attribs else REGULAR_ATTRIBS
            session = await mme.auto_matchmake_with_param_postpone(regular_battle_param(attribs))
            state["gid"] = session.id
            state["host"], state["owner"] = session.host, session.owner
            created = session.host == tok["pid"] and session.num_participants <= 1
            log("%s Regular Battle session %d" % ("CREATED" if created else "JOINED", session.id))

            # What the console does next: report NAT, then point the public URL at the Pia socket.
            await nat.report_nat_properties(args.natm, args.natf, 10)
            # The server only saw our NEX socket. Pia uses its own socket, so the port has to
            # change; without a NAT check we assume the NAT keeps the port (override with
            # --public-address).
            new_public = public.copy()
            new_public["port"] = pia_port
            if args.public_address:
                host, _, port = args.public_address.partition(":")
                new_public["address"] = host
                new_public["port"] = int(port or pia_port)
            new_public["natm"], new_public["natf"] = args.natm, args.natf
            await sc.replace_url(public, new_public)
            log("  public station now: %s" % new_public)

            await show_session(mm, state, session)

            deadline = time.monotonic() + args.seconds if args.seconds else None
            try:
                while not state["gone"]:
                    wait = 5.0
                    if deadline is not None:
                        wait = min(wait, deadline - time.monotonic())
                        if wait <= 0:
                            break
                    try:
                        await asyncio.wait_for(state["changed"].wait(), wait)
                    except asyncio.TimeoutError:
                        continue
                    state["changed"].clear()
                    if not state["gone"]:
                        log("session changed:")
                        await show_session(mm, state)
            except asyncio.CancelledError:
                pass
            finally:
                if state["gone"]:
                    log("session %d was closed by the server" % state["gid"])
                else:
                    try:
                        await asyncio.shield(mmx.end_participation(state["gid"], ""))
                        log("left session %d" % state["gid"])
                    except Exception as e:
                        log("EndParticipation failed: %s" % e)
    pia.close()
    log("disconnected")


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--manifest", required=True, help="URL of the network's manifest.json")
    p.add_argument("--bot", type=int, default=0, help="which stored bot account to use (next free number creates one)")
    p.add_argument("--seconds", type=float, default=0, help="leave after this long (default: stay until Ctrl-C)")
    p.add_argument("--invite-code", help="invite code, when the server is invite-only and a new account is needed")
    p.add_argument("--attribs", help="override the six session attributes, e.g. 0,80,0,0,395316882,0")
    p.add_argument("--pia-port", type=int, default=0, help="UDP port to advertise for Pia (default: any free port)")
    p.add_argument("--public-address", help="ip[:port] to advertise as the public station instead of what the server saw")
    p.add_argument("--natm", type=int, default=0, help="NAT mapping to report (0 unknown, 1 endpoint-independent, 2 endpoint-dependent)")
    p.add_argument("--verbose", action="store_true", help="log every NEX call and packet")
    p.add_argument("--natf", type=int, default=0, help="NAT filtering to report (0 unknown, 1 port-independent, 2 port-dependent)")
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.ERROR)

    loop = asyncio.new_event_loop()
    task = loop.create_task(run(args))
    # Ctrl-C or SIGTERM: leave the session, then disconnect. Explicit handlers, because a
    # process started in the background by a shell has SIGINT ignored.
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, task.cancel)
    try:
        loop.run_until_complete(task)
    except asyncio.CancelledError:
        pass
    finally:
        loop.close()


if __name__ == "__main__":
    main()
