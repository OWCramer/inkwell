#!/usr/bin/env python3
"""peer.py: a Pia peer that joins a Splatoon 2.12.1 session as a non-host station.

It does what tools/pia/NOTES-join.md lists under "What a bot must do": NAT probes, the station
handshake, the mesh join, the reliable layer, session clock, RTT, keep-alive, the Clone protocol
(pairing clones, reliable values, events, acks), Splatoon's lobby state message, and leaving.

The game logic on top (what to put in the player clone during a battle) is supplied by the
caller through the `app` object; see bot.py. Everything is driven by one 60 Hz tick, like the
game: at most one "connection" packet per station per frame.

Sessions with three or more stations (NOTES-multi.md): the peer keeps one `Link` per other
station. The host link does the mesh join; every other link is a plain station connection with
its own connection id, packet ids, timers and clone subscriptions. Several peers (bots) can share
one UDP socket through a `Hub`, which hands each packet to the peer it is meant for.
"""
import asyncio, os, random, socket, struct, sys, time, zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'pia'))
import pia

TICKS_PER_SEC = 62156250          # Wii U OSGetSystemTime units
FPS = 60.0
CLOCK_PER_SEC = 120               # clone clock units per second
MAX_PACKET = 1180                 # the game never sent more than 1208 bytes
def event_mask(stations):
    """The 8 bytes after an event's clock: two bits per station index, 01 for every station in the
    mesh and 11 for the rest (2 stations: ...f5, 3 stations: ...d5). A station that finds 11 in its
    own place acknowledges the event but does not act on it."""
    m = 0xffffffffffffffff
    for i in range(32):
        if stations >> i & 1: m &= ~(2 << (2 * i))
    return struct.pack('>Q', m)

# Sent by every player on its lobby clone (2 + station), element 1: weapon/gear ids (not decoded).
PLAYER_INFO = bytes.fromhex(
    '00000001000000000000008003f20066000000030000014c000100060001000b0004000400010002000700050004'
    '00040001000400060009000400040000310000000000000000ffff00110cffffffff00000000')


def u16(b, o): return struct.unpack_from('>H', b, o)[0]
def is_private(ip):
    """A LAN, link-local or loopback IPv4 address."""
    return ip.startswith(('192.168.', '10.', '127.', '169.254.')) or (ip.startswith('172.') and 16 <= int(ip.split('.')[1]) <= 31)
def u32(b, o): return struct.unpack_from('>I', b, o)[0]


def rec_unreliable(element, clock, value):
    """`10 len element clock value` (pia.rec_unreliable has the clock two bytes too late)."""
    return struct.pack('>BBHI', 0x10, 8 + len(value), element, clock & 0xffffffff) + value


def rec_event(element, index, batch, station, dest, clock, value):
    return (struct.pack('>BBHBHHBII', 0x30, 26 + len(value), element, 3, index & 0xffff, batch & 0xffff,
                        station, dest, clock & 0xffffffff) + event_mask(dest) + value)


class Sub:
    """One other station's view of one of our send clones."""
    def __init__(self):
        self.announced = 0.0      # when 0x81 (or 0x83 while closing) last went out
        self.acked = False        # 0x82 received
        self.subscribed = False   # its 0xa1 was accepted
        self.closed = False       # 0x84 received
        self.rel = {}             # element -> [time sent, acked, version sent]
        self.unacked = {}         # (element, index) -> [record, time sent]


class SendClone:
    def __init__(self, cid):
        self.id = cid
        self.closing = False
        self.reliable = {}        # element -> dict(value, clock, ver, stamp, period)
        self.event_index = {}     # element -> next index
        self.subs = {}            # Link -> Sub

    @property
    def subscribed(self): return any(s.subscribed for s in self.subs.values())

    @property
    def unacked(self):
        """Events some station has not acknowledged yet."""
        out = {}
        for s in self.subs.values(): out.update(s.unacked)
        return out


class Remote:
    """A receive clone (another station's send clone) or an atomic clone, seen from here over one link."""
    def __init__(self, cid, ctype):
        self.id, self.ctype = cid, ctype
        self.asked = 0.0          # when 0xa1 last went out
        self.clock = 0
        self.accepted = False     # 0xa2 received
        self.tries = 0
        self.values = {}          # element -> last reliable value
        self.seen_events = set()


class Link:
    """The connection to one other station."""
    def __init__(self, rvcid, pid=0, addrs=(), is_host=False):
        self.rvcid, self.pid, self.is_host = rvcid, pid, is_host
        self.addrs = [a for a in addrs]        # where it may be reached
        self.addr = None                       # the address that answered
        self.index = None                      # its station index
        self.name = None
        self.info = None                       # its connect request's locations
        # 'wait': it will start the handshake (it joined after us). 'probe': we start, after a NAT
        # probe reply. 'connect': handshake running. 'join': mesh join sent (host only). 'up'.
        self.state = 'wait'
        self.initiator = False
        self.conn_id = random.randrange(2, 256)   # ours, for this link
        self.their_conn = None
        self.packet_id = 0
        self.peer_timer = None                 # (their source timer, when it arrived)
        self.created = self.last_rx = time.monotonic()
        self.last_tx = 0.0
        self.out = []                          # connection messages for this frame
        self.data = {}                         # (ctype, station, clone id) -> [records] for this frame
        self.pending = {}                      # ack id -> [message bytes, last sent, protocol, port]
        self.got = set()
        self.probe_sent = 0.0
        self.probes = 0
        self.probe_ok = None
        # reliable (mesh port 1)
        self.rel_seq = pia.RELIABLE_FIRST_SEQ
        self.rel_expect = pia.RELIABLE_FIRST_SEQ
        self.rel_pending = {}                  # seq -> [data, last sent]
        self.rtt_sent = 0
        self.next_rtt = 0.0
        # clone protocol
        self.probed = None                     # when its NAT probe request arrived
        self.reprobe = None                    # [when, how many more] probes to the address its own probe came from
        self.clock_reqs = {}                   # tick -> time sent (clone clock requests to it)
        self.clock_rounds = 0
        self.next_clock_req = 0.0
        self.rx_part = False                   # its 0x31 (participate) was seen
        self.tx_part = False                   # our 0x31 was answered
        self.participate_sent = 0.0
        self.cloning = False                   # clones are being paired on this link
        self.battle_subs = False
        self.remotes = {}                      # clone id -> Remote
        self.lobby = None                      # its last lobby message

    def label(self):
        return 'station %s (rvcid %d%s)' % ('?' if self.index is None else self.index, self.rvcid, ', host' if self.is_host else '')


class App:
    """Callbacks from the peer. bot.py overrides these."""
    def on_joined(self, peer): pass
    def on_stations(self, peer, links): pass          # other stations we must connect to (ask NEX for probes)
    def on_link_up(self, peer, link): pass
    def on_link_down(self, peer, link, why): pass
    def on_reliable(self, peer, cid, element, value, station, clock): pass
    def on_unreliable(self, peer, cid, element, clock, value): pass
    def on_event(self, peer, cid, element, index, station, clock, value): pass
    def on_lobby(self, peer, info): pass
    def on_phase(self, peer, phase): pass
    def on_battle_clones(self, peer): pass
    def on_battle_closed(self, peer): pass
    def on_frame(self, peer): pass
    def on_closed(self, peer, why): pass


class Hub(asyncio.DatagramProtocol):
    """One UDP socket shared by one or more peers."""
    def __init__(self):
        self.transport = None
        self.peers = []

    def add(self, peer):
        self.peers.append(peer); peer.hub = self

    def remove(self, peer):
        if peer in self.peers: self.peers.remove(peer)

    def connection_made(self, transport): self.transport = transport

    def sendto(self, b, addr):
        if self.transport: self.transport.sendto(b, addr)

    def datagram_received(self, b, addr):
        if b[:4] != pia.MAGIC or len(b) < 28: return
        mine = [p for p in self.peers if not p.closed.done() and pia.sign(b[:-16], p.key) == b[-16:]]
        if not mine:
            for p in self.peers[:1]: p.log('bad HMAC from %s:%d (%d bytes)' % (addr[0], addr[1], len(b)))
            return
        hdr, msgs = pia.parse_packet(b)
        if len(mine) == 1:
            return mine[0].receive(b, addr, hdr, msgs)
        # Several peers of the same session share this socket (NOTES-multi.md).
        src = msgs[0]['src_id'] if msgs else None
        mine = [p for p in mine if p.rvcid != src]
        if hdr['conn_id'] not in (0, 1):
            # "on the connection": the sender's connection id for its link to one of us
            for p in mine:
                l = p.find_link(src, addr)
                if l is not None and l.their_conn == hdr['conn_id'] and l.addr == addr:
                    return p.receive(b, addr, hdr, msgs)
            for p in mine:
                if p.index != pia.STATION_INVALID and any(m['dst'] & (1 << p.index) for m in msgs):
                    return p.receive(b, addr, hdr, msgs)
            return
        # "to an address": ask each peer whether a message is for it
        for m in msgs:
            scored = [(p.claims(m, addr), p) for p in mine]
            best = max([c for c, p in scored] or [0])
            if not best: continue
            takers = [p for c, p in scored if c == best]
            if not (m['ptype'] == pia.NAT and m['port'] == 1): takers = takers[:1]
            for p in takers:
                p.receive(b, addr, hdr, [m])


class Peer:
    def __init__(self, key, gid, name, public, private, host_addrs, app=None, log=print, trace=None, host_rvcid=None, hub=None):
        """public/private: dicts for pia.build_location (addr, port, pid, rvcid, natm, natf, type).
        host_addrs: [(ip, port)] to try, from the host's station URLs."""
        self.key, self.gid, self.name = key, gid, name
        self.public, self.private = public, private
        self.pid, self.rvcid = public['pid'], public['rvcid']
        self.host_addrs = list(host_addrs)
        self.app = app or App()
        self.log, self.trace = log, trace
        self.hub = hub
        self.t0 = time.monotonic()
        self.timer_base = random.randrange(0x10000)
        self.index = pia.STATION_INVALID       # own station index
        self.host_index = 0
        self.stations = []                     # from the join response / update_mesh
        self.hostlink = Link(host_rvcid, is_host=True, addrs=host_addrs)
        self.hostlink.state = 'probe'; self.hostlink.initiator = True
        self.links = [self.hostlink]
        self.state = 'probe'
        self.closed = asyncio.get_event_loop().create_future()
        self.joined = asyncio.get_event_loop().create_future()
        self.frame = 0
        self.ack_id = random.randrange(1 << 32)
        self.got = set()
        self.mesh_counter = None
        self.report_sent = None                # (counter, bitmap) of the last connection report
        # clocks
        self.session_clock = None              # (host ms, local time)
        self.next_session_clock = 0.0
        self.clone_clock = None                # (clock, local time) with the smallest round trip
        self.clone_rtt = 9.0
        self.clock_rounds = 0                  # answered clone clock requests to the host
        # clone protocol
        self.cseq = 0
        self.send_clones = {}
        self.battle = False
        self.battle_started = 0.0
        self.locks = {}                        # clone id -> [clock, time sent, set of links that answered]
        self.seen_events = set()
        # Splatoon session state
        self.flags, self.phase = 0, 1
        self.flag_steps = []                   # [(frame, flags)]
        self.host_phase = 1
        self.host_flags = 0
        self.phase12_at = None
        self.start_clock = None
        self.info_frame = 0
        self.lobby_host = None                 # the host's last lobby message
        self.lobby_mine = None
        self.lobby_first = None                # frame of our first lobby message
        self.lobby_until = 0                   # keep sending until this frame
        self.lobby_seen_at = None
        self.join_clock = 0
        self.stage_id = None
        self.leaving = False
        self.host_gone = False                 # host_lost(): leaving without the host
        # for a bot that is not on the players' network (the server's bots):
        self.host_probe_wait = 0.0             # let the host's NAT probe arrive first, for this long
        self.remote_only = False               # private addresses only of stations behind our own public address

    # compatibility with the two-station code
    @property
    def host(self): return self.hostlink.addr
    @property
    def participating(self): return self.hostlink.cloning
    @property
    def remotes(self): return self.hostlink.remotes
    @property
    def host_info(self): return self.hostlink.info
    @property
    def host_name(self): return self.hostlink.name or '?'

    # ------------------------------------------------------------------ time

    def now(self): return time.monotonic()
    def timer(self): return (self.timer_base + int((self.now() - self.t0) * 1000)) & 0xffff
    def tick(self): return int((self.now() - self.t0) * TICKS_PER_SEC)

    def clock(self):
        """The host's clone clock (1/120 s), as well as we know it."""
        if self.clone_clock is None: return 0
        c, t = self.clone_clock
        return (c + int(round((self.now() - t) * CLOCK_PER_SEC))) & 0xffffffff

    def session_ms(self):
        if self.session_clock is None: return 0
        c, t = self.session_clock
        return c + int((self.now() - t) * 1000)

    def bitmap(self):
        b = 0
        for s in self.stations: b |= 1 << s['index']
        return b or (1 << self.host_index) | (1 << self.index)

    # ------------------------------------------------------------------ links

    def find_link(self, rvcid, addr=None):
        for l in self.links:
            if l.rvcid is not None and l.rvcid == rvcid: return l
        h = self.hostlink
        if h.rvcid is None and addr is not None and (addr == h.addr or addr in h.addrs): return h
        return None

    def up_links(self): return [l for l in self.links if l.state == 'up']
    def clone_links(self): return [l for l in self.links if l.state == 'up' and l.cloning]

    def add_link(self, rvcid, pid, addrs, initiator):
        l = Link(rvcid, pid, addrs)
        l.initiator = initiator
        l.state = 'probe' if initiator else 'wait'
        self.links.append(l)
        return l

    def drop_link(self, link, why):
        if link not in self.links or link.is_host: return
        self.links.remove(link)
        for c in self.send_clones.values(): c.subs.pop(link, None)
        for l in self.locks.values(): l[2].discard(link)
        self.log('%s is gone: %s' % (link.label(), why))
        self.app.on_link_down(self, link, why)

    def probe(self, rvcid, pid, addr):
        """NEX InitiateProbe: a station that is joining wants us to send it NAT probes."""
        # an address on somebody else's network is no use, but the station is known from now on:
        # its own probe may come before its public address does
        skip = self.remote_only and is_private(addr[0]) and addr[0] != self.private['addr']
        l = self.find_link(rvcid)
        if l is None:
            l = self.add_link(rvcid, pid, [] if skip else [addr], False)
            self.log('probing a new station: pid %d rvcid %d at %s:%d' % (pid, rvcid, addr[0], addr[1]))
        elif not skip and addr not in l.addrs: l.addrs.append(addr)
        if skip: return
        l.probes += 1
        for _ in range(2):
            self.send_addr(pia.NAT, 1, pia.build_nat_probe(self.rvcid, False, self.tick()), addr, flags=8)

    def claims(self, m, addr):
        """Hub, several peers on one socket: is this message of an address packet meant for this peer?
        0 = no, 1 = possibly (a re-send of something already handled), 2 = yes."""
        t, p = m['ptype'], m['payload']
        if m['src_id'] == self.rvcid: return 0                  # our own packet (bot to bot on one socket)
        l = self.find_link(m['src_id'], addr)
        if t == pia.NAT:
            if m['port'] == 1: return 2                         # every peer answers a probe request
            return 2 if l is not None and l.probe_ok is None and l.probes else 0
        if t == pia.STATION and p:
            d = pia.parse_station(p)
            k = d['type']
            if k == 'ack': return 2 if any(d['ack_id'] in x.pending for x in self.links) else 0
            if l is None:
                if k == 'disconnect_req': return 1 if self.state == 'mesh' else 0
                return 1 if k == 'connect_req' and d['inverse'] == 0 and not self.leaving and self.state == 'mesh' else 0
            if k == 'connect_req':
                if l.their_conn == d['conn_id'] and 'connect_req' in l.got: return 2 if l.state == 'connect' else 1
                if 'connect_req' in l.got: return 0
                if d['inverse']: return 2 if l.initiator and l.state == 'connect' else 0
                return 2 if not l.initiator and l.state == 'wait' and not self.leaving else 0
            if k in ('connect_resp', 'connect_denied'):
                if l.state == 'connect' and 'connect_req' in l.got and 'connect_resp' not in l.got: return 2
                return 1 if 'connect_resp' in l.got else 0
            if k == 'disconnect_resp': return 2 if self.leaving and 'disconnect_resp' not in l.got else 0
            if k == 'disconnect_req': return 1 if l.state == 'up' else 0
            return 0
        if l is None: return 0
        if t == pia.MESH and p and p[0] == pia.M_LEAVE_RESP: return 2 if self.leaving and 'leave_resp' not in self.got else 0
        return 1 if l.state != 'wait' else 0

    # ------------------------------------------------------------------ sending

    def _dst_timer(self, link):
        if link is None or link.peer_timer is None: return 0
        t, at = link.peer_timer
        return (t + int((self.now() - at) * 1000)) & 0xffff

    def _send(self, b, addr):
        if addr is None: return
        if self.trace: self.trace('S', addr, b)
        if self.hub: self.hub.sendto(b, addr)

    def send_addr(self, ptype, port, payload, to=None, flags=0):
        """A packet "to an address": connection id 1 before we have a station index, then 0.
        `to` is a Link, an address, or None for the host."""
        link = to if isinstance(to, Link) else (self.hostlink if to is None else None)
        addr = link.addr if link is not None else to
        m = pia.build_message(ptype, port, payload, self.index, self.rvcid, 0, flags)
        cid = 1 if self.index == pia.STATION_INVALID else 0
        self._send(pia.build_packet([m], self.key, cid, 0, self.timer(), self._dst_timer(link)), addr)

    def q(self, ptype, port, payload, link=None):
        """Queue a message for this frame's connection packet to one station (default: the host)."""
        (link or self.hostlink).out.append((ptype, port, payload))

    def q_all(self, ptype, port, payload):
        for l in self.up_links(): l.out.append((ptype, port, payload))

    def flush(self):
        for l in self.links:
            if l.state == 'up': self.flush_link(l)

    def flush_link(self, l):
        for hdr, recs in l.data.items():
            ctype, station, cid = hdr
            l.out.append((pia.CLONE, 0, pia.build_clone_data(self.frame, ctype, station, cid, recs)))
        l.data = {}
        if not l.out:
            if self.now() - l.last_tx > 0.1:
                l.out.append((pia.KEEP_ALIVE, 0, b''))
            else:
                return
        batch, size = [], 0
        dst = 1 << (l.index if l.index is not None else self.host_index)
        built = [pia.build_message(t, port, p, self.index, self.rvcid, dst) for t, port, p in l.out]
        for m in built + [None]:
            if m is None or (batch and size + len(m) > MAX_PACKET):
                l.packet_id = l.packet_id % 0xffff + 1
                self._send(pia.build_packet(batch, self.key, l.conn_id, l.packet_id, self.timer(), self._dst_timer(l)), l.addr)
                batch, size = [], 0
            if m is not None: batch.append(m); size += len(m)
        l.out = []
        l.last_tx = self.now()

    # ------------------------------------------------------------------ receiving

    def receive(self, b, addr, hdr, msgs):
        if self.closed.done(): return
        if self.trace: self.trace('R', addr, b)
        for m in msgs:
            link = self.find_link(m['src_id'], addr)
            if link is not None:
                if link.rvcid is None: link.rvcid = m['src_id']
                if link.addr is None or addr == link.addr:
                    link.last_rx = self.now()
                    link.peer_timer = (hdr['src_timer'], self.now())
            try:
                self.handle(m, addr, hdr, link)
            except Exception as e:
                self.log('error handling %s:%d %s: %r' % (pia.PROTO_NAMES.get(m['ptype']), m['port'], m['payload'][:24].hex(), e))
                import traceback; traceback.print_exc()

    def handle(self, m, addr, hdr, link):
        t, port, p = m['ptype'], m['port'], m['payload']
        if t == pia.NAT: return self.on_nat(p, port, addr, link)
        if t == pia.STATION: return self.on_station(p, addr, hdr, link, m)
        if link is None or link.state == 'wait':
            return
        if t == pia.MESH: return self.on_mesh(p, port, hdr, link)
        if t == pia.SYNC_CLOCK:
            d = pia.parse_clock(p)
            if d['type'] == 'clock_reply' and link.is_host: self.session_clock = (d['clock_ms'], self.now())
            return
        if t == pia.RTT:
            d = pia.parse_rtt(p)
            if d['type'] == 'rtt_req': self.q(pia.RTT, 0, pia.build_rtt(True, d['tick']), link)
            return
        if t == pia.KEEP_ALIVE: return
        if t == pia.UNRELIABLE and port == 1: return self.on_lobby_msg(p, link)
        if t == pia.CLONE: return self.on_clone(p, link)
        self.log('unhandled message %#x:%d from %s %s' % (t, port, link.label(), p[:32].hex()))

    # ------------------------------------------------------------------ NAT probes

    def on_nat(self, p, port, addr, link):
        if port == 1 and len(p) >= 16:      # request: answer with the same tick
            tick = struct.unpack_from('>Q', p, 8)[0]
            self.send_addr(pia.NAT, 2, pia.build_nat_probe(self.rvcid, True, tick), addr, flags=8)
            if link is None: link = self.find_link(u32(p, 0), addr)
            if link is not None and link.probed is None: link.probed = self.now()
            # Where the probe really came from is where that station's Pia socket is reached. Its
            # station URLs need not have it: the public one is the address NEX saw, which is the
            # station's NEX socket, another port than its Pia socket (seen live from the pod).
            if link is not None and link.addr is None and link.rvcid == u32(p, 0) and addr not in link.addrs:
                link.addrs.insert(0, addr)
                link.probe_sent = 0.0
                self.log('found %s at %s:%d: its NAT probe came from there, not from one of its station URLs' % (link.label(), addr[0], addr[1]))
                if link.state == 'wait':
                    # A station that joined after us sends its connect request only once our probe
                    # has reached it, and the probes sent to its station URL did not (seen live:
                    # a player joining a lobby of server bots left after 50 s). Probe it here.
                    link.probes += 1; link.reprobe = [self.now() + 0.5, 4]
                    for _ in range(2):
                        self.send_addr(pia.NAT, 1, pia.build_nat_probe(self.rvcid, False, self.tick()), addr, flags=8)
        elif port == 2 and len(p) >= 4:
            if link is None: link = self.find_link(u32(p, 0), addr)
            if link is not None and link.probe_ok is None:
                link.probe_ok = self.now()
                if link.addr is None: link.addr = addr
                if link.rvcid is None: link.rvcid = u32(p, 0)
                self.log('NAT probe answered by %s:%d (%s)' % (addr[0], addr[1], link.label()))

    def send_probes(self, link):
        link.probe_sent = self.now(); link.probes += 1
        for a in link.addrs:
            for _ in range(2):
                self.send_addr(pia.NAT, 1, pia.build_nat_probe(self.rvcid, False, self.tick()), a, flags=8)

    # ------------------------------------------------------------------ station protocol

    def station_request(self, link, ptype, port, build):
        """Send a message that carries an ack id; re-sent every 500 ms until the station ack comes."""
        aid = self.ack_id; self.ack_id = (self.ack_id + 1) & 0xffffffff
        payload = build(aid)
        link.pending[aid] = [payload, self.now(), ptype, port]
        self.send_addr(ptype, port, payload, link)

    def on_station(self, p, addr, hdr, link, m):
        d = pia.parse_station(p)
        k = d['type']
        if k == 'ack':
            for l in self.links: l.pending.pop(d['ack_id'], None)
            return
        if link is None:
            if k == 'disconnect_req':   # a station update_mesh already took away: it still wants its answer
                return self.send_addr(pia.STATION, 0, pia.build_disconnect_resp(), addr)
            if k != 'connect_req' or d['inverse'] or self.leaving or self.state != 'mesh': return
            # a station we have not heard of yet (its update_mesh is still on the way)
            pub = d['info']['public']
            link = self.add_link(pub['rvcid'], pub['pid'], [addr], False)
        if k == 'connect_req':
            if link.addr is None: link.addr = addr
            link.last_rx = self.now()
            self.send_addr(pia.STATION, 0, pia.build_station_ack(d['ack_id']), link)
            if 'connect_req' not in link.got:
                link.got.add('connect_req')
                link.their_conn = d['conn_id']
                link.info = d['info']
                if not link.pid: link.pid = d['info']['public']['pid']
                self.log('%s connect request: connection id %d, inverse %d, pid %d rvcid %d'
                         % ('host' if link.is_host else link.label(), d['conn_id'], d['inverse'], d['info']['public']['pid'], d['info']['public']['rvcid']))
                if d['inverse']:        # the answer to ours
                    self.station_request(link, pia.STATION, 0, lambda aid: pia.build_connect_resp(self.name, self.gid, aid))
                else:                   # it starts: answer with our own request
                    link.initiator = False; link.state = 'connect'
                    self.station_request(link, pia.STATION, 0, lambda aid: pia.build_connect_req(link.conn_id, 1, self.public, self.private, aid))
        elif k == 'connect_resp':
            self.send_addr(pia.STATION, 0, pia.build_station_ack(d['ack_id']), link)
            if 'connect_resp' not in link.got:
                link.got.add('connect_resp')
                link.name = d['name']
                self.log('%s connect response: result %d, name %r, gid %d' % ('host' if link.is_host else link.label(), d['result'], d['name'], d['gathering_id']))
                if link.is_host:
                    link.state = 'join'; self.state = 'join'
                    self.station_request(link, pia.MESH, 0, lambda aid: pia.build_join_req(self.public['addr'], self.public['port'], aid))
                else:
                    if not link.initiator:
                        self.station_request(link, pia.STATION, 0, lambda aid: pia.build_connect_resp(self.name, self.gid, aid))
                    self.link_up(link)
        elif k == 'connect_denied':
            self.log('%s refused the connection: result %d' % (link.label(), d['result']))
            if link.is_host: self.close('connection refused (%d)' % d['result'])
        elif k == 'disconnect_req':
            self.send_addr(pia.STATION, 0, pia.build_disconnect_resp(), link)
            if link.is_host: self.host_lost('host disconnected us')
            else: self.drop_link(link, 'it disconnected')
        elif k == 'disconnect_resp':
            link.got.add('disconnect_resp')
            if link.is_host: self.got.add('disconnect_resp')

    def link_up(self, link):
        link.state = 'up'
        now = self.now()
        link.next_rtt = now + 0.2
        link.last_tx = now
        if not link.next_clock_req: link.next_clock_req = now + 0.1
        if not link.is_host:
            self.log('connected to %s %r' % (link.label(), link.name))
            self.app.on_link_up(self, link)
            self.maybe_report()

    # ------------------------------------------------------------------ mesh

    def reliable_send(self, data, link=None):
        link = link or self.hostlink
        seq = link.rel_seq; link.rel_seq = (link.rel_seq + 1) & 0xffffffff
        link.rel_pending[seq] = [data, self.now()]
        self.q(pia.MESH, 1, pia.build_reliable(data, seq, link.rel_expect), link)

    def on_mesh(self, p, port, hdr, link):
        if port == 1:
            r = pia.parse_reliable(p)
            for seq in [s for s in link.rel_pending if 0 < ((r['ack'] - s) & 0xffffffff) < 0x80000000]:
                del link.rel_pending[seq]
            if not r['data']: return
            if r['seq'] == link.rel_expect:
                link.rel_expect = (link.rel_expect + 1) & 0xffffffff
                self.on_mesh_msg(r['data'], link)
            self.q(pia.MESH, 1, pia.build_reliable_ack(link.rel_expect), link)
            return
        self.on_mesh_msg(p, link)

    def set_stations(self, stations, first=False):
        """The host's station list (join response or update_mesh): one link per other station."""
        self.stations = stations
        listed = set()
        fresh = []
        for s in stations:
            pub, prv = s['public'], s['private']
            if s['index'] == self.index: continue
            listed.add(pub['rvcid'])
            l = self.find_link(pub['rvcid'])
            if s['index'] == self.host_index and l is None: l = self.hostlink; l.rvcid = pub['rvcid']
            if l is None:
                addrs = [(prv['addr'], prv['port']), (pub['addr'], pub['port'])]
                if self.remote_only and pub['addr'] != self.public['addr']: addrs = addrs[1:]
                # stations that were here before us wait for our connect request; later ones send theirs
                l = self.add_link(pub['rvcid'], pub['pid'], addrs, first)
                if first: fresh.append(l)
            l.index = s['index']
            if not l.pid: l.pid = pub['pid']
        for l in list(self.links):
            if not l.is_host and l.rvcid not in listed and (l.index is not None or self.now() - l.created > 5):
                self.drop_link(l, 'no longer in the mesh')
        if self.my_lobby_clone() in self.send_clones and getattr(self, 'published_n', None) != len(stations):
            if self.phase == 1 and self.flags == 2:
                # as the game does when the mesh changes: flags 0, then 2 again a moment later
                self.flags = 0; self.flag_steps = [(self.frame + 40, 2)]
            self.publish_state()
        if fresh:
            self.log('connecting to %d other station(s): %s' % (len(fresh), ', '.join(l.label() for l in fresh)))
            self.app.on_stations(self, fresh)

    def maybe_report(self):
        """connection_report (0x80), reliable, to the host: sent once every listed station is connected.
        80 00 | own index | number of connected stations | u32 mesh counter | u32 1 | 32 000000 |
        one byte per station index: 1 = connected (NOTES-multi.md)."""
        if self.mesh_counter is None or self.state != 'mesh': return
        conn = []
        for s in self.stations:
            if s['index'] == self.index: continue
            l = self.find_link(s['public']['rvcid'])
            if l is None or l.state != 'up': return
            conn.append(s['index'])
        if self.report_sent == (self.mesh_counter, conn): return
        self.report_sent = (self.mesh_counter, conn)
        r = bytearray(26)
        r[0], r[2], r[3] = 0x80, self.index, len(conn)
        struct.pack_into('>II', r, 4, self.mesh_counter, 1)
        r[12] = 0x32
        for i in conn:
            if 16 + i < len(r): r[16 + i] = 1
        self.reliable_send(bytes(r))
        self.log('connection report: mesh counter %d, connected to stations %s' % (self.mesh_counter, conn))

    def on_mesh_msg(self, p, link):
        d = pia.parse_mesh(p)
        k = d['type']
        if p[:1] == b'\x4a' and not link.is_host:
            # Sent to every station, every 0.5 s, by a real player whose game lost the host (seen 4 s
            # after the host's game was killed mid-battle): the start of a host migration. A bot
            # cannot host and does not answer it, so the player would wait on the bots until they
            # time out. Taken as such only when the host has gone quiet for this bot too.
            if self.now() - self.hostlink.last_rx > 2 and not self.leaving and not self.closed.done():
                self.log('%s lost the host (mesh message 0x4a %s)' % (link.label(), p.hex()))
                self.host_lost('a player lost the host')
            return
        if not link.is_host and k not in ('leave_req', 'leave_resp'):
            self.log('mesh message %s from %s: %s' % (k, link.label(), p[:40].hex()))
            return
        if k == 'join_resp':
            first = self.index == pia.STATION_INVALID
            self.index, self.host_index = d['your_index'], d['host_index']
            self.send_addr(pia.STATION, 0, pia.build_station_ack(d['ack_id']), link)
            if first:
                self.state = 'mesh'
                link.index = self.host_index
                self.log('joined the mesh: station %d of %d, host is station %d' % (self.index, d['num_stations'], self.host_index))
                for s in d['stations']:
                    self.log('  station %d: pid %d rvcid %d %s:%d / %s:%d' % (
                        s['index'], s['public']['pid'], s['public']['rvcid'], s['public']['addr'], s['public']['port'],
                        s['private']['addr'], s['private']['port']))
                self.set_stations(d['stations'], first=True)
                now = self.now()
                self.next_session_clock = now
                link.next_clock_req = now + 0.1
                self.lobby_first = self.frame + 9
                self.link_up(link)
                if not self.joined.done(): self.joined.set_result(True)
                self.app.on_joined(self)
        elif k == 'join_refused':
            self.log('mesh join refused: reason %s' % d['reason'])
            self.close('mesh join refused')
        elif k == 'update_mesh':
            if self.mesh_counter != d['counter']:
                self.mesh_counter = d['counter']
                self.log('update_mesh: %d stations, counter %d' % (d['num_stations'], d['counter']))
                self.set_stations(d['stations'])
                self.maybe_report()
        elif k == 'leave_resp':
            self.got.add('leave_resp')
        elif k == 'leave_req':
            self.log('station %d is leaving the mesh' % d['index'])
            if d['index'] == self.host_index: self.host_lost('host left')
        elif k == 'relay_route_directions':
            pass
        elif p[0] == 0x49:
            # Sent by the host when it leaves mid-session; it then goes silent. Bytes seen:
            # 49 00 02 00 | u32 3 | u32 1 | 01 fd fd fd.. : most likely "station 1 is the new host".
            self.log('host handed the session over (mesh message 0x49 %s); hosting is not supported' % p.hex())
            self.host_lost('host left')
        else:
            self.log('mesh message %s' % k)

    # ------------------------------------------------------------------ clone protocol: commands

    def clone_simple(self, mtype, extra=b'', link=None):
        self.cseq += 1
        self.q(pia.CLONE, 0, pia.build_clone_simple(mtype, self.frame, self.cseq, extra), link)

    def clone_cmd(self, link, mtype, ctype, cid, clock=None, count=None, participants=None):
        self.cseq += 1
        station = self.index if ctype == 2 else 0xfd
        self.q(pia.CLONE, 0, pia.build_clone_cmd(mtype, self.frame, ctype, station, cid, self.cseq, clock, count, participants), link)

    def add_send_clone(self, cid):
        c = self.send_clones[cid] = SendClone(cid)
        return c

    def announce(self, c, link):
        s = c.subs.get(link)
        if s is None: s = c.subs[link] = Sub()
        s.announced = self.now()
        self.clone_cmd(link, 0x81, 2, c.id)

    def subscribe(self, link, cid, ctype):
        """Ask for a station's send clone (ctype 1) or join an atomic clone (ctype 3) with it."""
        r = link.remotes.get(cid)
        if r is None: r = link.remotes[cid] = Remote(cid, ctype)
        r.asked = self.now(); r.clock = self.clock(); r.tries += 1
        self.clone_cmd(link, 0xa1, ctype, cid, clock=r.clock, count=1)
        return r

    def on_clone(self, p, link):
        mtype = p[1]
        if mtype == pia.CL_DATA: return self.on_clone_data(p, link)
        d = pia.parse_clone(p)
        if mtype == pia.CL_JOIN:                       # its participate
            self.clone_simple(pia.CL_NOT_JOINED, link=link)       # 0x33
            link.rx_part = True
            self.maybe_start_clones(link)
            return
        if mtype == pia.CL_NOT_JOINED:                 # answer to our participate
            link.tx_part = True
            self.maybe_start_clones(link)
            return
        if mtype == pia.CL_CLOCK_REPLY:
            sent = link.clock_reqs.pop(d['tick'], None)
            if sent is not None:
                rtt = self.now() - sent
                if link.is_host and rtt <= self.clone_rtt:      # the clone clock is the host's
                    self.clone_rtt = rtt
                    self.clone_clock = (d['clock'] + int(rtt / 2 * CLOCK_PER_SEC), self.now())
                link.clock_rounds += 1
                if link.is_host: self.clock_rounds = link.clock_rounds
            return
        if mtype == pia.CL_CLOCK_REQ:
            # A joining station asks every station for the clone clock, not only the host, and
            # repeats every other frame until it is answered.
            if self.clone_clock is not None:
                self.cseq += 1
                self.q(pia.CLONE, 0, pia.clone_header(pia.CL_CLOCK_REPLY, self.frame)
                       + struct.pack('>IIIQ', self.cseq, self.clock(), link.rvcid, d['tick']), link)
            return
        if mtype == pia.CL_LEAVE_ACK:
            link.got.add('exit_ack')
            if link.is_host: self.got.add('exit_ack')
            return
        if mtype == pia.CL_LEAVE:
            # the value is a bitmap of the stations still taking part once the leaver is out (host to
            # station 1 of 2: 1; to station 2 of 3: 3; to station 1 of 3: 5). A real station repeats
            # its 0x32 for as long as the value is something else.
            link.rx_part = False; link.cloning = False; link.remotes = {}
            left = 0 if self.index == pia.STATION_INVALID else 1 << self.index
            for l in self.links:
                if l is not link and l.rx_part and l.index is not None: left |= 1 << l.index
            self.clone_simple(pia.CL_LEAVE_ACK, struct.pack('>I', left), link=link)
            for c in self.send_clones.values(): c.subs.pop(link, None)
            for l in self.locks.values(): l[2].add(link)
            return
        if mtype < 0x80:
            self.log('clone message %#x %s' % (mtype, p.hex())); return
        cid, ctype = d['clone_id'], d['ctype']
        if mtype == 0x81:                              # its send clone exists
            self.clone_cmd(link, 0x82, 1, cid)
            if cid >= 0xc8 and not self.battle: self.start_battle_clones()
            r = link.remotes.get(cid)
            if r is None or not r.accepted: self.subscribe(link, cid, 1)
        elif mtype == 0x82:
            c = self.send_clones.get(cid)
            s = c and c.subs.get(link)
            if s: s.acked = True
        elif mtype == 0xa1:
            if cid >= 0xc8 and not self.battle: self.start_battle_clones()
            if ctype == 1:                             # its receive clone wants our send clone
                c = self.send_clones.get(cid)
                if c is None or c.closing:
                    self.clone_cmd(link, 0x91, 2, cid, clock=d['clock'])
                else:
                    self.clone_cmd(link, 0xa2, 2, cid, clock=d['clock'], count=0)
                    s = c.subs.get(link)
                    if s is None: s = c.subs[link] = Sub()
                    if not s.subscribed:
                        s.subscribed = True
                        s.rel = {}
            else:                                      # atomic clone
                self.clone_cmd(link, 0xa2, 3, cid, clock=d['clock'], count=1)
                if cid not in link.remotes: self.subscribe(link, cid, 3)
        elif mtype == 0xa2:
            r = link.remotes.get(cid)
            if r and not r.accepted:
                r.accepted = True
                self.on_accepted(r, link)
        elif mtype == 0x91:
            r = link.remotes.get(cid)
            if r: r.asked = self.now() - 0.07      # ask again soon
        elif mtype == 0x83:                            # its send clone closes
            self.clone_cmd(link, 0x84, 1, cid)
            link.remotes.pop(cid, None)
            if cid >= 0xc8 and self.battle and link.is_host: self.end_battle_clones()
        elif mtype == 0x84:
            c = self.send_clones.get(cid)
            s = c and c.subs.get(link)
            if s and c.closing: s.closed = True
        elif mtype == 0xb1:                            # lock request on an atomic clone
            self.clone_cmd(link, 0xc1, 3, cid, clock=d['clock'], count=1, participants=d['participants'])
        elif mtype == 0xc1:
            l = self.locks.get(cid)
            if l: l[2].add(link)
        else:
            self.log('clone command %#x for clone %#x from %s' % (mtype, cid, link.label()))

    def maybe_start_clones(self, link):
        """Both sides have sent `participate`: pair the clones with this station."""
        if link.cloning or not (link.rx_part and link.tx_part) or link.index is None: return
        link.cloning = True
        if link.is_host:
            self.log('clone protocol: participating (clone clock %d)' % self.clock())
        else:
            self.log('clone protocol: participating with %s' % link.label())
        mine = self.my_lobby_clone()
        if mine not in self.send_clones:
            self.add_send_clone(mine)
            self.flags, self.phase = 0, 1
            self.publish_state()
            self.flag_steps = [(self.frame + 26, 2)]
        for c in self.send_clones.values():
            if not c.closing: self.announce(c, link)
        self.subscribe(link, 2 + link.index, 1)
        self.subscribe(link, 0, 3)
        self.subscribe(link, 1, 3)

    def on_accepted(self, r, link):
        # Elements nobody has set yet: each side asks once ("op 1"), the other answers "op 4".
        if r.ctype == 3 and r.id in (1, 0xc8) and link.is_host:
            r.init_at = self.frame + 1

    # ------------------------------------------------------------------ clone protocol: data

    def put(self, link, ctype, cid, rec):
        station = self.index if ctype == 2 else 0xfd
        link.data.setdefault((ctype, station, cid), []).append(rec)

    def on_clone_data(self, p, link):
        ctype, station, cid = p[4], p[5], u32(p, 8)
        z = zlib.decompress(p[12:])
        o = 0
        reply = 1 if ctype == 2 else 3
        c = self.send_clones.get(cid)
        sub = c.subs.get(link) if c else None
        while o + 2 <= len(z):
            kind, ln = z[o], z[o + 1]
            if ln < 4: break
            r = z[o:o + ln]; o += ln
            el = u16(r, 2)
            if kind == 0x10:
                self.app.on_unreliable(self, cid, el, u32(r, 4), r[8:])
            elif kind == 0x20:
                op = r[4]
                if op == 3:
                    st, clock, value = r[5], u32(r, 10), r[14:]
                    self.put(link, reply, cid, pia.rec_reliable_ack(el, st, clock))
                    rem = link.remotes.get(cid)
                    if rem is not None: rem.values[el] = value
                    self.on_value(cid, ctype, el, value, st, clock, link)
                elif op == 5:
                    e = c and c.reliable.get(el)
                    s = sub and sub.rel.get(el)
                    if e and s and u32(r, 6) == e['clock'] and s[2] == e['ver']: s[1] = True
                elif op == 1:
                    self.put(link, 3, cid, struct.pack('>BBHBB', 0x20, 6, el, 4, 0))
                elif op == 4:
                    pass
                else:
                    self.log('clone %#x element %d: reliable op %d %s' % (cid, el, op, r.hex()))
            elif kind == 0x30:
                op = r[4]
                if op == 3:
                    index, st, clock, value = u16(r, 5), r[9], u32(r, 14), r[26:]
                    self.put(link, reply, cid, pia.rec_event_ack(el, index))
                    rem = link.remotes.get(cid)
                    key = (el, index)
                    if rem is not None:
                        if key in rem.seen_events: continue
                        rem.seen_events.add(key)
                    self.on_event(cid, el, index, st, clock, value)
                elif op == 4:
                    if sub: sub.unacked.pop((el, u16(r, 5)), None)
                else:
                    self.log('clone %#x element %d: event op %d %s' % (cid, el, op, r.hex()))
            else:
                self.log('clone %#x: record kind %#x %s' % (cid, kind, r.hex()))

    def set_reliable(self, cid, element, value, period=None):
        c = self.send_clones.get(cid)
        if c is None: return
        old = c.reliable.get(element)
        c.reliable[element] = dict(value=value, clock=self.clock(), ver=(old['ver'] + 1 if old else 1), stamp=self.now(), period=period)

    def _subs(self, c):
        return [(l, s) for l, s in c.subs.items() if s.subscribed and l.state == 'up']

    def send_unreliable(self, cid, element, value, clock=None):
        c = self.send_clones.get(cid)
        if c is None or c.closing: return False
        subs = self._subs(c)
        if not subs: return False
        rec = rec_unreliable(element, self.clock() if clock is None else clock, value)
        for l, s in subs: self.put(l, 2, cid, rec)
        return True

    def send_events(self, cid, element, values, clock=None):
        """Events of one element in this frame's message (they share the batch index)."""
        c = self.send_clones.get(cid)
        if c is None or c.closing or not values: return False
        subs = self._subs(c)
        if not subs: return False
        batch = c.event_index.get(element, 0)
        for i, v in enumerate(values):
            ck = v[1] if isinstance(v, tuple) else (self.clock() if clock is None else clock)
            vb = v[0] if isinstance(v, tuple) else v
            rec = rec_event(element, batch + i, batch, self.index, self.bitmap(), ck, vb)
            for l, s in subs:
                self.put(l, 2, cid, rec)
                s.unacked[(element, (batch + i) & 0xffff)] = [rec, self.now()]
        c.event_index[element] = batch + len(values)
        return True

    def pump_clones(self):
        now = self.now()
        links = self.clone_links()
        for c in list(self.send_clones.values()):
            for el, e in c.reliable.items():
                if e['period'] and now - e['stamp'] > e['period']:
                    e['stamp'] = now; e['clock'] = self.clock(); e['ver'] += 1
            if c.closing and all(s.closed for l, s in c.subs.items() if l in links):
                del self.send_clones[c.id]
                continue
            for l in links:
                s = c.subs.get(l)
                if c.closing:
                    if s and not s.closed and now - s.announced > 0.3: s.announced = now; self.clone_cmd(l, 0x83, 2, c.id)
                    continue
                if s is None: self.announce(c, l); continue
                if not s.acked and now - s.announced > 0.045: self.announce(c, l)
                if not s.subscribed: continue
                # the game repeats an event every other frame until it is acknowledged
                for k, e in s.unacked.items():
                    if now - e[1] > 0.05:
                        e[1] = now; self.put(l, 2, c.id, e[0])
                for el, e in c.reliable.items():
                    x = s.rel.get(el)
                    if x is None or x[2] != e['ver']: x = s.rel[el] = [now, False, e['ver']]
                    elif not x[1] and now - x[0] > 0.3: x[0] = now
                    else: continue
                    self.put(l, 2, c.id, pia.rec_reliable_set(el, self.index, self.bitmap(), e['clock'], e['value']))
        for l in links:
            for r in l.remotes.values():
                if not r.accepted and now - r.asked > 0.1 and r.tries < 50: self.subscribe(l, r.id, r.ctype)
                at = getattr(r, 'init_at', None)
                if at is not None and self.frame >= at:
                    r.init_at = None
                    if 1 not in r.values: self.put(l, 3, r.id, struct.pack('>BBHBB', 0x20, 6, 1, 1, 0))
        for cid, k in self.locks.items():
            if now - k[1] > 0.3:
                todo = [l for l in links if l not in k[2]]
                if todo: k[1] = now
                for l in todo: self.clone_cmd(l, 0xb1, 3, cid, clock=k[0], participants=self.bitmap())

    def close_send_clone(self, c):
        if c.closing: return
        c.closing = True
        for l, s in c.subs.items():
            s.announced = self.now()
            if l.state == 'up': self.clone_cmd(l, 0x83, 2, c.id)

    # ------------------------------------------------------------------ Splatoon: session clones

    def my_lobby_clone(self): return 2 + self.index

    def publish_state(self):
        # flags, phase, number of stations in the mesh (2 in a two-station session, 3 with three: a
        # station that cannot reach a new one keeps the old count)
        self.published_n = len(self.stations) or 2
        self.set_reliable(self.my_lobby_clone(), 0, struct.pack('>IHHI', self.flags, self.phase, self.published_n, 0), period=3.0)

    def set_phase(self, phase):
        if phase == self.phase: return
        self.phase = phase
        self.publish_state()
        self.log('phase %d' % phase)
        if phase == 12: self.phase12_at = self.now()
        self.app.on_phase(self, phase)

    def on_value(self, cid, ctype, el, value, station, clock, link=None):
        if cid == 2 + self.host_index and el == 0 and len(value) >= 6:
            flags, phase = u32(value, 0), u16(value, 4)
            if (flags, phase) != (self.host_flags, self.host_phase):
                self.host_flags, self.host_phase = flags, phase
                self.follow_host()
        elif cid == 1 and el == 0 and len(value) >= 2:
            ph = u16(value, 0)
            if ph != self.host_phase: self.host_phase = ph; self.follow_host()
        elif cid == 1 and el == 1 and len(value) >= 8:
            sc, frames = u32(value, 0), u32(value, 4)
            if sc != self.start_clock:
                self.log('battle starts at clone clock %d (now %d), %d frames' % (sc, self.clock(), frames))
            self.start_clock = sc
            self.battle_len = frames * 2
        self.app.on_reliable(self, cid, el, value, station, clock)

    def on_event(self, cid, el, index, station, clock, value):
        key = (cid, station, el, index, clock)
        if key in self.seen_events: return
        self.seen_events.add(key)
        if len(self.seen_events) > 20000: self.seen_events = set()
        self.app.on_event(self, cid, el, index, station, clock, value)

    def follow_host(self):
        ph = self.host_phase
        if ph == 5 and self.phase in (1, 12, 13):
            self.set_phase(5)
            f = self.frame
            self.flag_steps = [(f + 3, 0x12), (f + 13, 0x32), (f + 14, 0x72), (f + 21, 0xf2)]
        elif ph in (6, 7) and self.phase < ph: self.set_phase(ph)
        elif ph in (8, 9, 10) and 5 <= self.phase < ph: self.set_phase(ph)
        elif ph == 12 and self.phase != 12: self.set_phase(12)
        elif ph == 13 and self.phase != 13: self.set_phase(13)
        elif ph == 1 and self.phase != 1:
            self.set_phase(1); self.flag_steps = [(self.frame + 2, 2)]
        if self.phase >= 12 and self.host_flags == 0 and self.flags != 0:
            self.flags = 0; self.flag_steps = []; self.publish_state()

    def pump_session(self):
        if not self.participating: return
        while self.flag_steps and self.frame >= self.flag_steps[0][0]:
            self.flags = self.flag_steps.pop(0)[1]
            self.publish_state()
        # phases the game reaches by its own clock
        if self.start_clock is not None and 7 <= self.phase < 12:
            ck = self.clock()
            d = (ck - self.start_clock) & 0xffffffff
            if d >= 0x80000000: d -= 1 << 32
            if self.phase == 7 and d >= -180: self.set_phase(8)
            if self.phase == 8 and d >= 0: self.set_phase(9)
            if self.phase == 9 and d >= getattr(self, 'battle_len', 21600) - 7200: self.set_phase(10)
        if self.phase == 12 and self.phase12_at and self.now() - self.phase12_at > 25.2: self.set_phase(13)
        c = self.send_clones.get(self.my_lobby_clone())
        if c and c.subscribed and self.frame - self.info_frame >= 8:
            self.info_frame = self.frame
            self.send_unreliable(c.id, 1, PLAYER_INFO)

    # ------------------------------------------------------------------ Splatoon: battle clones

    def start_battle_clones(self):
        """The host started pairing the battle clones: make ours (announced in this frame's packet)."""
        self.battle = True
        self.battle_started = self.now()
        for base in (0xc9, 0xd1): self.add_send_clone(base + self.index)
        self._battle_setup = True

    def end_battle_clones(self):
        self.battle = False
        self.log('battle clones: closing')
        for base in (0xc9, 0xd1):
            c = self.send_clones.get(base + self.index)
            if c: self.close_send_clone(c)
        for l in self.links:
            l.battle_subs = False
            for cid in [k for k in l.remotes if k >= 0xc8]: del l.remotes[cid]
        self.locks = {}
        self.start_clock = None
        self.lock_at = None
        self.app.on_battle_closed(self)

    def pump_battle(self):
        if getattr(self, '_battle_setup', False):
            self._battle_setup = False
            self.log('battle clones: setting up (clone clock %d)' % self.clock())
            self.lock_at = self.frame + 33
            self.app.on_battle_clones(self)
        if not self.battle: return
        for l in self.clone_links():
            if l.battle_subs: continue
            l.battle_subs = True
            for cid, ctype in [(0xc8, 3), (0xc9 + l.index, 1), (0xd1 + l.index, 1)] + [(c, 3) for c in range(0xe9, 0x109)]:
                if cid not in l.remotes: self.subscribe(l, cid, ctype)
        if getattr(self, 'lock_at', None) and self.frame >= self.lock_at:
            self.lock_at = None
            ck = self.clock()
            for k in range(3):
                cid = 0xf1 + 3 * self.index + k
                self.locks[cid] = [ck, self.now(), set()]
                for l in self.clone_links(): self.clone_cmd(l, 0xb1, 3, cid, clock=ck, participants=self.bitmap())

    # ------------------------------------------------------------------ Splatoon: lobby state message

    def on_lobby_msg(self, p, link):
        if len(p) < 0x116: return
        if not link.is_host:
            if p != link.lobby:
                link.lobby = p
            return
        if p != self.lobby_host:
            self.lobby_host = p
            d = pia.parse_lobby(p)
            self.lobby_until = self.frame + 75
            if self.lobby_seen_at is None: self.lobby_seen_at = self.frame
            if d['decided'] and self.stage_id != d['stage']:
                self.stage_id = d['stage']
                self.log('lobby: match decided, stage byte %#x, rule %#x, flag %#x' % (d['stage'], d['rule'], d['flag']))
            if not d['decided']: self.stage_id = None
            self.log('lobby: host list version %d, members %s' % (d['list_version'], [m[0] for m in d['members']]))
            self.app.on_lobby(self, d)

    def build_lobby(self):
        if self.lobby_host is None or self.frame - self.lobby_seen_at < 12:
            # our own view until we have taken over the host's list: [us, host], 289-byte form
            b = bytearray(289)
            b[0:3] = b'\xfe\x01\x10'
            struct.pack_into('>I', b, 3, 2)
            struct.pack_into('>I', b, 0x0f, 2 if self.lobby_host is not None else 0)
            struct.pack_into('>I', b, 0x17, self.join_clock)
            host_pid = self.host_info['public']['pid']
            for i in range(pia.LOBBY_SLOTS):
                pid = (self.pid, host_pid)[i] if i < 2 else None
                struct.pack_into('>III', b, 0x24 + 12 * i, *((pid, 0, 0) if pid is not None else (0xfffffffd, 0xffffffff, 0)))
            b[0x108] = 0
            b[0x109:0x113] = b'\xff' * 10
            b[0x113:0x116] = b'\xfd\x00\x08'
            b[0x116:] = bytes.fromhex('0000000000000002ff0000')
            return bytes(b)
        # afterwards: the host's message with our "seen" version and join clock, short form
        b = bytearray(self.lobby_host[:0x116])
        b[0x0f:0x13] = b[3:7]
        struct.pack_into('>I', b, 0x17, self.join_clock)
        b[0x113:0x116] = b'\xff\x00\x00'
        return bytes(b)

    def pump_lobby(self):
        if self.lobby_first is None or self.frame < self.lobby_first: return
        if not self.join_clock:
            if self.session_clock is None: return
            self.join_clock = self.session_ms()
            self.lobby_until = self.frame + 80
        if self.frame > self.lobby_until: return
        m = self.build_lobby()
        if m != self.lobby_mine:
            self.lobby_mine = m
            self.lobby_until = max(self.lobby_until, self.frame + 62)
        self.q_all(pia.UNRELIABLE, 1, m)

    # ------------------------------------------------------------------ the frame loop

    def pump_link(self, l, now):
        """Handshake, re-sends and timeouts of one link."""
        if l.state == 'probe':
            if l.probe_ok is not None:
                if now - l.probe_ok > 0.035:
                    l.state = 'connect'
                    if l.is_host: self.state = 'connect'
                    self.log('connecting to %s:%d (%s)' % (l.addr[0], l.addr[1], l.label()))
                    self.station_request(l, pia.STATION, 0, lambda aid: pia.build_connect_req(l.conn_id, 0, self.public, self.private, aid))
            elif now - l.probe_sent > 0.25:
                # A real joiner probes a station about 0.25 s after that station's own probe arrived
                # (NEX InitiateProbe makes it send one); the host is probed straight away.
                since = now - (l.probed if l.probed is not None else l.created + 1.25)
                if l.is_host: go = l.probed is not None or now - l.created >= self.host_probe_wait
                else: go = since > 0.25
                if go: self.send_probes(l)
        elif l.state == 'wait' and l.reprobe and l.probe_ok is None and now >= l.reprobe[0]:
            # no answer yet from the address a later station's probe came from: a few more tries
            l.reprobe = [now + 0.5, l.reprobe[1] - 1] if l.reprobe[1] > 1 else None
            for _ in range(2):
                self.send_addr(pia.NAT, 1, pia.build_nat_probe(self.rvcid, False, self.tick()), l.addrs[0], flags=8)
        for aid, e in list(l.pending.items()):
            if now - e[1] > 0.5:
                e[1] = now; self.send_addr(e[2], e[3], e[0], l)
        if l.is_host: return
        if l.state == 'up' and now - l.last_rx > 10:
            self.drop_link(l, 'nothing heard for 10 s')
        elif l.state != 'up' and now - l.created > 20 and not getattr(l, 'warned', False):
            l.warned = True
            self.log('%s is still not connected after 20 s (state %s)' % (l.label(), l.state))

    def on_tick(self):
        now = self.now()
        self.frame += 1
        h = self.hostlink
        for l in list(self.links): self.pump_link(l, now)
        if self.state == 'probe':
            if now - self.t0 > 20: self.close('no answer to NAT probes')
            return
        if now - h.last_rx > 10 and not self.closed.done():
            if now - h.last_rx > 15: self.close('nothing heard from the host for 15 s')
            elif not self.leaving: self.host_lost('nothing heard from the host for 10 s')
            if self.closed.done(): return
            # else leaving: keep ticking so that the clone exit and disconnect go out
        if self.state != 'mesh':
            if now - self.t0 > 30: self.close('handshake timed out in state %s' % self.state)
            return
        for l in self.up_links():
            for seq, e in list(l.rel_pending.items()):
                if now - e[1] > 0.5:
                    e[1] = now; self.q(pia.MESH, 1, pia.build_reliable(e[0], seq, l.rel_expect), l)
            if now >= l.next_rtt:
                l.rtt_sent += 1
                l.next_rtt = now + (0.215 if l.rtt_sent < 16 else 2.0)
                self.q(pia.RTT, 0, pia.build_rtt(False, self.tick()), l)
        if now >= self.next_session_clock:
            self.next_session_clock = now + 2.0
            self.send_addr(pia.SYNC_CLOCK, 0, pia.build_clock_req(self.tick()))
        if not self.leaving:
            for l in self.up_links():
                # stations that were here before us: 11 clock rounds first, as the game does
                if l.initiator and l.clock_rounds < 11:
                    if now >= l.next_clock_req:
                        l.next_clock_req = now + 0.2
                        t = self.tick(); l.clock_reqs[t] = now
                        self.cseq += 1
                        self.q(pia.CLONE, 0, pia.build_clone_clock_req(self.frame, self.cseq, t), l)
                elif self.clock_rounds >= 11 and not l.tx_part and now - l.participate_sent > 0.5:
                    l.participate_sent = now
                    self.clone_simple(pia.CL_JOIN, link=l)
            self.pump_lobby()
            self.pump_session()
            self.pump_battle()
            try:
                self.app.on_frame(self)
            except Exception as e:
                self.log('app error: %r' % e)
                import traceback; traceback.print_exc()
        self.pump_clones()
        self.flush()

    async def run(self):
        """Tick at 60 Hz until the peer is closed."""
        next_t = self.now()
        while not self.closed.done():
            self.on_tick()
            next_t += 1 / FPS
            delay = next_t - self.now()
            if delay < -0.25: next_t = self.now(); delay = 0
            await asyncio.sleep(max(0, delay))
        return self.closed.result()

    def host_lost(self, why):
        """The host is gone. A bot cannot take over as host (no host migration), so it leaves at
        once, and properly: every other station is told (clone exit, disconnect) instead of being
        left to wait for a bot that has gone quiet. Seen live: a player in a battle whose host's
        game died, with three bots, got "The connection has been lost." when the bots stopped
        answering 10 s later."""
        if self.closed.done() or self.leaving: return
        others = [l for l in self.up_links() if not l.is_host]
        if self.state != 'mesh' or not others:
            self.close(why); return
        self.log('%s: leaving, telling %d other station(s)' % (why, len(others)))
        self.host_gone = True
        asyncio.ensure_future(self.leave(why))

    def close(self, why):
        if not self.closed.done():
            self.log('peer closed: %s' % why)
            self.closed.set_result(why)
            if not self.joined.done(): self.joined.set_result(False)
            if self.hub: self.hub.remove(self)
            self.app.on_closed(self, why)

    async def _wait(self, what, seconds):
        end = self.now() + seconds
        while self.now() < end:
            if what(): return True
            await asyncio.sleep(1 / FPS)
        return what()

    async def leave(self, why='left'):
        """Close our clones, end clone participation, leave the mesh, disconnect (run() keeps ticking)."""
        if self.leaving:                    # already on the way out (host_lost)
            await asyncio.shield(self.closed); return
        if self.closed.done() or self.state != 'mesh':
            self.close('left before joining'); return
        self.leaving = True
        self.log('leaving')
        for c in self.send_clones.values(): self.close_send_clone(c)
        ok1 = await self._wait(lambda: not self.send_clones, 0.6)
        parts = [l for l in self.up_links() if l.tx_part]
        if self.host_gone: parts = [l for l in parts if not l.is_host]
        for _ in range(3):                  # the host does not always answer the first one
            todo = [l for l in parts if 'exit_ack' not in l.got]
            if not todo: break
            for l in todo: self.clone_simple(pia.CL_LEAVE, link=l)
            await self._wait(lambda: all('exit_ack' in l.got for l in parts), 0.3)
        ok2 = all('exit_ack' in l.got for l in parts)
        if self.host_gone: ok3 = None      # nobody to answer a mesh leave request
        else:
            self.reliable_send(pia.build_leave_req(self.index, self.public['addr'], self.public['port']))
            ok3 = await self._wait(lambda: 'leave_resp' in self.got, 0.6)
        ups = [l for l in self.up_links() if not (self.host_gone and l.is_host)]
        for l in ups: self.send_addr(pia.STATION, 0, pia.build_disconnect_req(), l)
        ok4 = await self._wait(lambda: all('disconnect_resp' in l.got or l not in self.links for l in ups), 0.6)   # or it left first
        self.log('left: clones closed %s, exit ack %s, leave response %s, disconnect response %s' % (ok1, ok2, ok3, ok4))
        self.close(why)


async def open_hub(sock):
    hub = Hub()
    await asyncio.get_event_loop().create_datagram_endpoint(lambda: hub, sock=sock)
    return hub


async def open_peer(sock=None, hub=None, **kw):
    """A peer on its own socket, or on a hub shared with other peers."""
    if hub is None: hub = await open_hub(sock)
    peer = Peer(**kw)
    hub.add(peer)
    return peer


def make_trace(path):
    """A trace callback writing the same line format as tools/pia/udplog.c, so pia.py can read it."""
    f = open(path, 'w')
    def trace(direction, addr, b):
        f.write('%.6f %s 0 %s:%d %d %s\n' % (time.time(), direction, addr[0], addr[1], len(b), b.hex()))
        f.flush()
    return trace
