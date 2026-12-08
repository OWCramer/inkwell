#!/usr/bin/env python3
"""peer.py: a Pia peer that joins a Splatoon 2.12.1 session as a non-host station.

It does what tools/pia/NOTES-join.md lists under "What a bot must do": NAT probes, the station
handshake, the mesh join, the reliable layer, session clock, RTT, keep-alive, the Clone protocol
(pairing clones, reliable values, events, acks), Splatoon's lobby state message, and leaving.

The game logic on top (what to put in the player clone during a battle) is supplied by the
caller through the `app` object; see bot.py. Everything is driven by one 60 Hz tick, like the
game: at most one "connection" packet per frame.

Only two-station meshes (host + this bot) have been seen; with more stations the peer talks to
the host only (see NOTES-live.md).
"""
import asyncio, os, random, socket, struct, sys, time, zlib

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'pia'))
import pia

TICKS_PER_SEC = 62156250          # Wii U OSGetSystemTime units
FPS = 60.0
CLOCK_PER_SEC = 120               # clone clock units per second
MAX_PACKET = 1180                 # the game never sent more than 1208 bytes
EVENT_MASK = bytes.fromhex('fffffffffffffff5')

# Sent by every player on its lobby clone (2 + station), element 1: weapon/gear ids (not decoded).
PLAYER_INFO = bytes.fromhex(
    '00000001000000000000008003f20066000000030000014c000100060001000b0004000400010002000700050004'
    '00040001000400060009000400040000310000000000000000ffff00110cffffffff00000000')


def u16(b, o): return struct.unpack_from('>H', b, o)[0]
def u32(b, o): return struct.unpack_from('>I', b, o)[0]


def rec_unreliable(element, clock, value):
    """`10 len element clock value` (pia.rec_unreliable has the clock two bytes too late)."""
    return struct.pack('>BBHI', 0x10, 8 + len(value), element, clock & 0xffffffff) + value


def rec_event(element, index, batch, station, dest, clock, value):
    return (struct.pack('>BBHBHHBII', 0x30, 26 + len(value), element, 3, index & 0xffff, batch & 0xffff,
                        station, dest, clock & 0xffffffff) + EVENT_MASK + value)


class SendClone:
    def __init__(self, cid):
        self.id = cid
        self.announced = 0.0      # when 0x81 last went out
        self.acked = False        # 0x82 received
        self.subscribed = False   # the other side's 0xa1 was accepted
        self.closing = False
        self.reliable = {}        # element -> dict(value, clock, acked, sent, period)
        self.event_index = {}     # element -> next index
        self.unacked = {}         # (element, index) -> time sent


class Remote:
    """A receive clone (the host's send clone) or an atomic clone, seen from here."""
    def __init__(self, cid, ctype):
        self.id, self.ctype = cid, ctype
        self.asked = 0.0          # when 0xa1 last went out
        self.clock = 0
        self.accepted = False     # 0xa2 received
        self.tries = 0
        self.values = {}          # element -> last reliable value
        self.seen_events = set()


class App:
    """Callbacks from the peer. bot.py overrides these."""
    def on_joined(self, peer): pass
    def on_reliable(self, peer, cid, element, value, station, clock): pass
    def on_unreliable(self, peer, cid, element, clock, value): pass
    def on_event(self, peer, cid, element, index, station, clock, value): pass
    def on_lobby(self, peer, info): pass
    def on_phase(self, peer, phase): pass
    def on_battle_clones(self, peer): pass
    def on_battle_closed(self, peer): pass
    def on_frame(self, peer): pass
    def on_closed(self, peer, why): pass


class Peer(asyncio.DatagramProtocol):
    def __init__(self, key, gid, name, public, private, host_addrs, app=None, log=print, trace=None):
        """public/private: dicts for pia.build_location (addr, port, pid, rvcid, natm, natf, type).
        host_addrs: [(ip, port)] to try, from the host's station URLs."""
        self.key, self.gid, self.name = key, gid, name
        self.public, self.private = public, private
        self.pid, self.rvcid = public['pid'], public['rvcid']
        self.host_addrs = list(host_addrs)
        self.host = None                       # the address that answered
        self.app = app or App()
        self.log, self.trace = log, trace
        self.transport = None
        self.t0 = time.monotonic()
        self.timer_base = random.randrange(0x10000)
        self.conn_id = random.randrange(2, 256)
        self.packet_id = 0
        self.index = pia.STATION_INVALID       # own station index
        self.host_index = 0
        self.host_conn_id = None
        self.stations = []                     # from the join response / update_mesh
        self.peer_timer = None                 # (their source timer, when it arrived)
        self.last_rx = time.monotonic()
        self.last_tx = 0.0
        self.state = 'probe'
        self.closed = asyncio.get_event_loop().create_future()
        self.joined = asyncio.get_event_loop().create_future()
        self.frame = 0
        self.out = []                          # connection messages for this frame
        self.data = {}                         # (ctype, station, clone id) -> [records] for this frame
        # station protocol
        self.ack_id = random.randrange(1 << 32)
        self.pending = {}                      # ack id -> [message bytes, last sent, protocol, port]
        self.got = set()
        self.probe_sent = 0.0
        self.probe_ok = None
        # reliable (mesh port 1)
        self.rel_seq = pia.RELIABLE_FIRST_SEQ
        self.rel_expect = pia.RELIABLE_FIRST_SEQ
        self.rel_pending = {}                  # seq -> [data, last sent]
        # clocks
        self.session_clock = None              # (host ms, local time)
        self.next_session_clock = 0.0
        self.rtt_sent = 0
        self.next_rtt = 0.0
        self.clone_clock = None                # (clock, local time) with the smallest round trip
        self.clone_rtt = 9.0
        self.clock_reqs = {}                   # tick -> time sent
        self.clock_rounds = 0
        self.next_clock_req = 0.0
        # clone protocol
        self.cseq = 0
        self.participating = False             # our 0x31 was answered
        self.participate_sent = 0.0
        self.send_clones = {}
        self.remotes = {}
        self.battle = False
        self.battle_started = 0.0
        self.locks = {}                        # clone id -> [clock, time sent, answered]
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

    # ------------------------------------------------------------------ sending

    def _dst_timer(self):
        if self.peer_timer is None: return 0
        t, at = self.peer_timer
        return (t + int((self.now() - at) * 1000)) & 0xffff

    def _send(self, b, addr):
        if self.trace: self.trace('S', addr, b)
        if self.transport: self.transport.sendto(b, addr)

    def send_addr(self, ptype, port, payload, addr=None, flags=0):
        """A packet "to an address": connection id 1 before we have a station index, then 0."""
        m = pia.build_message(ptype, port, payload, self.index, self.rvcid, 0, flags)
        cid = 1 if self.index == pia.STATION_INVALID else 0
        self._send(pia.build_packet([m], self.key, cid, 0, self.timer(), self._dst_timer()), addr or self.host)

    def q(self, ptype, port, payload):
        """Queue a message for this frame's connection packet."""
        self.out.append((ptype, port, payload))

    def flush(self):
        for hdr, recs in self.data.items():
            ctype, station, cid = hdr
            self.q(pia.CLONE, 0, pia.build_clone_data(self.frame, ctype, station, cid, recs))
        self.data = {}
        if not self.out:
            if self.now() - self.last_tx > 0.1:
                self.out.append((pia.KEEP_ALIVE, 0, b''))
            else:
                return
        batch, size = [], 0
        built = [pia.build_message(t, port, p, self.index, self.rvcid, 1 << self.host_index) for t, port, p in self.out]
        for m in built + [None]:
            if m is None or (batch and size + len(m) > MAX_PACKET):
                self.packet_id = self.packet_id % 0xffff + 1
                self._send(pia.build_packet(batch, self.key, self.conn_id, self.packet_id, self.timer(), self._dst_timer()), self.host)
                batch, size = [], 0
            if m is not None: batch.append(m); size += len(m)
        self.out = []
        self.last_tx = self.now()

    # ------------------------------------------------------------------ receiving

    def connection_made(self, transport): self.transport = transport

    def datagram_received(self, b, addr):
        if b[:4] != pia.MAGIC or len(b) < 28: return
        if pia.sign(b[:-16], self.key) != b[-16:]:
            self.log('bad HMAC from %s:%d (%d bytes)' % (addr[0], addr[1], len(b))); return
        if self.trace: self.trace('R', addr, b)
        hdr, msgs = pia.parse_packet(b)
        if self.host is not None and addr != self.host:
            if not all(m['ptype'] == pia.NAT for m in msgs): return
        self.last_rx = self.now()
        if self.host is not None and addr == self.host:
            self.peer_timer = (hdr['src_timer'], self.now())
        for m in msgs:
            try:
                self.handle(m, addr, hdr)
            except Exception as e:
                self.log('error handling %s:%d %s: %r' % (pia.PROTO_NAMES.get(m['ptype']), m['port'], m['payload'][:24].hex(), e))
                import traceback; traceback.print_exc()

    def handle(self, m, addr, hdr):
        t, port, p = m['ptype'], m['port'], m['payload']
        if t == pia.NAT: return self.on_nat(p, port, addr)
        if t == pia.STATION: return self.on_station(p, addr, hdr)
        if t == pia.MESH: return self.on_mesh(p, port, hdr)
        if t == pia.SYNC_CLOCK:
            d = pia.parse_clock(p)
            if d['type'] == 'clock_reply': self.session_clock = (d['clock_ms'], self.now())
            return
        if t == pia.RTT:
            d = pia.parse_rtt(p)
            if d['type'] == 'rtt_req': self.q(pia.RTT, 0, pia.build_rtt(True, d['tick']))
            return
        if t == pia.KEEP_ALIVE: return
        if t == pia.UNRELIABLE and port == 1: return self.on_lobby_msg(p)
        if t == pia.CLONE: return self.on_clone(p, m['src'])
        self.log('unhandled message %#x:%d %s' % (t, port, p[:32].hex()))

    # ------------------------------------------------------------------ NAT probes

    def on_nat(self, p, port, addr):
        if port == 1 and len(p) >= 16:      # request: answer with the same tick
            tick = struct.unpack_from('>Q', p, 8)[0]
            self.send_addr(pia.NAT, 2, pia.build_nat_probe(self.rvcid, True, tick), addr, flags=8)
            if self.host is None and self.probe_ok is None and addr in self.host_addrs:
                pass                        # the host can reach us; still wait for a reply to our own probe
        elif port == 2:
            if self.probe_ok is None:
                self.probe_ok = self.now()
                self.host = addr
                self.log('NAT probe answered by %s:%d' % addr)

    def send_probes(self):
        self.probe_sent = self.now()
        for a in self.host_addrs:
            for _ in range(2):
                self.send_addr(pia.NAT, 1, pia.build_nat_probe(self.rvcid, False, self.tick()), a, flags=8)

    # ------------------------------------------------------------------ station protocol

    def station_request(self, ptype, port, build):
        """Send a message that carries an ack id; re-sent every 500 ms until the station ack comes."""
        aid = self.ack_id; self.ack_id = (self.ack_id + 1) & 0xffffffff
        payload = build(aid)
        self.pending[aid] = [payload, self.now(), ptype, port]
        self.send_addr(ptype, port, payload)

    def on_station(self, p, addr, hdr):
        d = pia.parse_station(p)
        k = d['type']
        if k == 'ack':
            self.pending.pop(d['ack_id'], None)
        elif k == 'connect_req':
            self.send_addr(pia.STATION, 0, pia.build_station_ack(d['ack_id']))
            if 'connect_req' not in self.got:
                self.got.add('connect_req')
                self.host_conn_id = d['conn_id']
                self.host_info = d['info']
                self.log('host connect request: connection id %d, inverse %d, pid %d rvcid %d'
                         % (d['conn_id'], d['inverse'], d['info']['public']['pid'], d['info']['public']['rvcid']))
                self.station_request(pia.STATION, 0, lambda aid: pia.build_connect_resp(self.name, self.gid, aid))
        elif k == 'connect_resp':
            self.send_addr(pia.STATION, 0, pia.build_station_ack(d['ack_id']))
            if 'connect_resp' not in self.got:
                self.got.add('connect_resp')
                self.log('host connect response: result %d, name %r, gid %d' % (d['result'], d['name'], d['gathering_id']))
                self.host_name = d['name']
                self.state = 'join'
                self.station_request(pia.MESH, 0, lambda aid: pia.build_join_req(self.public['addr'], self.public['port'], aid))
        elif k == 'connect_denied':
            self.log('host refused the connection: result %d' % d['result'])
            self.close('connection refused (%d)' % d['result'])
        elif k == 'disconnect_req':
            self.send_addr(pia.STATION, 0, pia.build_disconnect_resp())
            self.close('host disconnected us')
        elif k == 'disconnect_resp':
            self.got.add('disconnect_resp')

    # ------------------------------------------------------------------ mesh

    def reliable_send(self, data):
        seq = self.rel_seq; self.rel_seq = (self.rel_seq + 1) & 0xffffffff
        self.rel_pending[seq] = [data, self.now()]
        self.q(pia.MESH, 1, pia.build_reliable(data, seq, self.rel_expect))

    def on_mesh(self, p, port, hdr):
        if port == 1:
            r = pia.parse_reliable(p)
            for seq in [s for s in self.rel_pending if 0 < ((r['ack'] - s) & 0xffffffff) < 0x80000000]:
                del self.rel_pending[seq]
            if not r['data']: return
            if r['seq'] == self.rel_expect:
                self.rel_expect = (self.rel_expect + 1) & 0xffffffff
                self.on_mesh_msg(r['data'])
            self.q(pia.MESH, 1, pia.build_reliable_ack(self.rel_expect))
            return
        self.on_mesh_msg(p)

    def on_mesh_msg(self, p):
        d = pia.parse_mesh(p)
        k = d['type']
        if k == 'join_resp':
            first = self.index == pia.STATION_INVALID
            self.index, self.host_index, self.stations = d['your_index'], d['host_index'], d['stations']
            self.send_addr(pia.STATION, 0, pia.build_station_ack(d['ack_id']))
            if first:
                self.state = 'mesh'
                self.log('joined the mesh: station %d of %d, host is station %d' % (self.index, d['num_stations'], self.host_index))
                for s in d['stations']:
                    self.log('  station %d: pid %d rvcid %d %s:%d / %s:%d' % (
                        s['index'], s['public']['pid'], s['public']['rvcid'], s['public']['addr'], s['public']['port'],
                        s['private']['addr'], s['private']['port']))
                if len(d['stations']) > 2:
                    self.log('  more than two stations: only the host is connected (untested)')
                now = self.now()
                self.next_session_clock = now
                self.next_clock_req = now + 0.1
                self.next_rtt = now + 0.2
                self.lobby_first = self.frame + 9
                if not self.joined.done(): self.joined.set_result(True)
                self.app.on_joined(self)
        elif k == 'join_refused':
            self.log('mesh join refused: reason %s' % d['reason'])
            self.close('mesh join refused')
        elif k == 'update_mesh':
            if not getattr(self, 'mesh_counter', None) == d['counter']:
                self.mesh_counter = d['counter']
                self.stations = d['stations']
                self.log('update_mesh: %d stations, counter %d' % (d['num_stations'], d['counter']))
                # connection report: [80, 0, own index, n, counter, counter, 0x32, .., 1, ..] for two stations
                if len(d['stations']) == 2 and self.index == 1 and d['counter'] == 1:
                    self.reliable_send(pia.CONN_REPORT_2STATIONS)
                else:
                    r = bytearray(pia.CONN_REPORT_2STATIONS)
                    r[2] = self.index; struct.pack_into('>II', r, 4, d['counter'], d['counter'])
                    self.reliable_send(bytes(r))
        elif k == 'leave_resp':
            self.got.add('leave_resp')
        elif k == 'leave_req':
            self.log('station %d is leaving the mesh' % d['index'])
            if d['index'] == self.host_index: self.close('host left')
        elif k == 'relay_route_directions':
            pass
        elif p[0] == 0x49:
            # Sent by the host when it leaves mid-session; it then goes silent. Bytes seen:
            # 49 00 02 00 | u32 3 | u32 1 | 01 fd fd fd.. : most likely "station 1 is the new host".
            self.log('host handed the session over (mesh message 0x49 %s); hosting is not supported' % p.hex())
            self.close('host left')
        else:
            self.log('mesh message %s' % k)

    # ------------------------------------------------------------------ clone protocol: commands

    def clone_simple(self, mtype, extra=b''):
        self.cseq += 1
        self.q(pia.CLONE, 0, pia.build_clone_simple(mtype, self.frame, self.cseq, extra))

    def clone_cmd(self, mtype, ctype, cid, clock=None, count=None, participants=None):
        self.cseq += 1
        station = self.index if ctype == 2 else 0xfd
        self.q(pia.CLONE, 0, pia.build_clone_cmd(mtype, self.frame, ctype, station, cid, self.cseq, clock, count, participants))

    def add_send_clone(self, cid):
        c = self.send_clones[cid] = SendClone(cid)
        return c

    def announce(self, c):
        c.announced = self.now()
        self.clone_cmd(0x81, 2, c.id)

    def subscribe(self, cid, ctype):
        """Ask for the host's send clone (ctype 1) or join an atomic clone (ctype 3)."""
        r = self.remotes.get(cid)
        if r is None: r = self.remotes[cid] = Remote(cid, ctype)
        r.asked = self.now(); r.clock = self.clock(); r.tries += 1
        self.clone_cmd(0xa1, ctype, cid, clock=r.clock, count=1)
        return r

    def on_clone(self, p, src=0):
        mtype = p[1]
        if mtype == pia.CL_DATA: return self.on_clone_data(p)
        d = pia.parse_clone(p)
        if mtype == pia.CL_JOIN:                       # the host's participate
            self.clone_simple(pia.CL_NOT_JOINED)       # 0x33
            return
        if mtype == pia.CL_NOT_JOINED:                 # answer to our participate
            if not self.participating:
                self.participating = True
                self.log('clone protocol: participating (clone clock %d)' % self.clock())
                self.start_session_clones()
            return
        if mtype == pia.CL_CLOCK_REPLY:
            sent = self.clock_reqs.pop(d['tick'], None)
            if sent is not None:
                rtt = self.now() - sent
                if rtt <= self.clone_rtt:
                    self.clone_rtt = rtt
                    self.clone_clock = (d['clock'] + int(rtt / 2 * CLOCK_PER_SEC), self.now())
                self.clock_rounds += 1
            return
        if mtype == pia.CL_LEAVE_ACK: self.got.add('exit_ack'); return
        if mtype == pia.CL_LEAVE:
            # the value is the leaver's station index (the capture's host answered station 1 with 1)
            self.clone_simple(pia.CL_LEAVE_ACK, struct.pack('>I', src)); return
        if mtype < 0x80:
            self.log('clone message %#x %s' % (mtype, p.hex())); return
        cid, ctype = d['clone_id'], d['ctype']
        if mtype == 0x81:                              # the host's send clone exists
            self.clone_cmd(0x82, 1, cid)
            if cid >= 0xc8 and not self.battle: self.start_battle_clones()
            r = self.remotes.get(cid)
            if r is None or not r.accepted: self.subscribe(cid, 1)
        elif mtype == 0x82:
            c = self.send_clones.get(cid)
            if c: c.acked = True
        elif mtype == 0xa1:
            if cid >= 0xc8 and not self.battle: self.start_battle_clones()
            if ctype == 1:                             # the host's receive clone wants our send clone
                c = self.send_clones.get(cid)
                if c is None or c.closing:
                    self.clone_cmd(0x91, 2, cid, clock=d['clock'])
                else:
                    self.clone_cmd(0xa2, 2, cid, clock=d['clock'], count=0)
                    if not c.subscribed:
                        c.subscribed = True
                        for e in c.reliable.values(): e['sent'] = 0.0; e['acked'] = False
            else:                                      # atomic clone
                self.clone_cmd(0xa2, 3, cid, clock=d['clock'], count=1)
                if cid not in self.remotes: self.subscribe(cid, 3)
        elif mtype == 0xa2:
            r = self.remotes.get(cid)
            if r and not r.accepted:
                r.accepted = True
                self.on_accepted(r)
        elif mtype == 0x91:
            r = self.remotes.get(cid)
            if r: r.asked = self.now() - 0.07      # ask again soon
        elif mtype == 0x83:                            # the host's send clone closes
            self.clone_cmd(0x84, 1, cid)
            self.remotes.pop(cid, None)
            if cid >= 0xc8 and self.battle: self.end_battle_clones()
        elif mtype == 0x84:
            c = self.send_clones.get(cid)
            if c and c.closing: del self.send_clones[cid]
        elif mtype == 0xb1:                            # lock request on an atomic clone
            self.clone_cmd(0xc1, 3, cid, clock=d['clock'], count=1, participants=d['participants'])
        elif mtype == 0xc1:
            l = self.locks.get(cid)
            if l: l[2] = True
        else:
            self.log('clone command %#x for clone %#x' % (mtype, cid))

    def on_accepted(self, r):
        # Elements nobody has set yet: each side asks once ("op 1"), the other answers "op 4".
        if r.ctype == 3 and r.id in (1, 0xc8):
            r.init_at = self.frame + 1

    # ------------------------------------------------------------------ clone protocol: data

    def put(self, ctype, cid, rec):
        station = self.index if ctype == 2 else 0xfd
        self.data.setdefault((ctype, station, cid), []).append(rec)

    def on_clone_data(self, p):
        ctype, station, cid = p[4], p[5], u32(p, 8)
        z = zlib.decompress(p[12:])
        o = 0
        reply = 1 if ctype == 2 else 3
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
                    self.put(reply, cid, pia.rec_reliable_ack(el, st, clock))
                    rem = self.remotes.get(cid)
                    if rem is not None: rem.values[el] = value
                    self.on_value(cid, ctype, el, value, st, clock)
                elif op == 5:
                    c = self.send_clones.get(cid)
                    e = c and c.reliable.get(el)
                    if e and u32(r, 6) == e['clock']: e['acked'] = True
                elif op == 1:
                    self.put(3, cid, struct.pack('>BBHBB', 0x20, 6, el, 4, 0))
                elif op == 4:
                    pass
                else:
                    self.log('clone %#x element %d: reliable op %d %s' % (cid, el, op, r.hex()))
            elif kind == 0x30:
                op = r[4]
                if op == 3:
                    index, st, clock, value = u16(r, 5), r[9], u32(r, 14), r[26:]
                    self.put(reply, cid, pia.rec_event_ack(el, index))
                    rem = self.remotes.get(cid)
                    key = (el, index)
                    if rem is not None:
                        if key in rem.seen_events: continue
                        rem.seen_events.add(key)
                    self.on_event(cid, el, index, st, clock, value)
                elif op == 4:
                    c = self.send_clones.get(cid)
                    if c: c.unacked.pop((el, u16(r, 5)), None)
                else:
                    self.log('clone %#x element %d: event op %d %s' % (cid, el, op, r.hex()))
            else:
                self.log('clone %#x: record kind %#x %s' % (cid, kind, r.hex()))

    def set_reliable(self, cid, element, value, period=None):
        c = self.send_clones.get(cid)
        if c is None: return
        c.reliable[element] = dict(value=value, clock=self.clock(), acked=False, sent=0.0, period=period)

    def send_unreliable(self, cid, element, value, clock=None):
        c = self.send_clones.get(cid)
        if c is None or not c.subscribed or c.closing: return False
        self.put(2, cid, rec_unreliable(element, self.clock() if clock is None else clock, value))
        return True

    def send_events(self, cid, element, values, clock=None):
        """Events of one element in this frame's message (they share the batch index)."""
        c = self.send_clones.get(cid)
        if c is None or not c.subscribed or c.closing or not values: return False
        batch = c.event_index.get(element, 0)
        for i, v in enumerate(values):
            ck = v[1] if isinstance(v, tuple) else (self.clock() if clock is None else clock)
            vb = v[0] if isinstance(v, tuple) else v
            rec = rec_event(element, batch + i, batch, self.index, self.bitmap(), ck, vb)
            self.put(2, cid, rec)
            c.unacked[(element, (batch + i) & 0xffff)] = [rec, self.now()]
        c.event_index[element] = batch + len(values)
        return True

    def pump_clones(self):
        now = self.now()
        for c in list(self.send_clones.values()):
            if c.closing:
                if now - c.announced > 0.3: c.announced = now; self.clone_cmd(0x83, 2, c.id)
                continue
            if not c.acked and now - c.announced > 0.045: self.announce(c)
            if not c.subscribed: continue
            # the game repeats an event every other frame until it is acknowledged
            for k, e in c.unacked.items():
                if now - e[1] > 0.05:
                    e[1] = now; self.put(2, c.id, e[0])
            for el, e in c.reliable.items():
                due = e['sent'] == 0.0 or (not e['acked'] and now - e['sent'] > 0.3)
                if not due and e['period'] and now - e['sent'] > e['period']:
                    due = True; e['clock'] = self.clock(); e['acked'] = False
                if due:
                    e['sent'] = now
                    self.put(2, c.id, pia.rec_reliable_set(el, self.index, self.bitmap(), e['clock'], e['value']))
        for r in self.remotes.values():
            if not r.accepted and now - r.asked > 0.1 and r.tries < 50: self.subscribe(r.id, r.ctype)
            at = getattr(r, 'init_at', None)
            if at is not None and self.frame >= at:
                r.init_at = None
                if 1 not in r.values: self.put(3, r.id, struct.pack('>BBHBB', 0x20, 6, 1, 1, 0))
        for cid, l in self.locks.items():
            if not l[2] and now - l[1] > 0.3:
                l[1] = now; self.clone_cmd(0xb1, 3, cid, clock=l[0], participants=self.bitmap())

    # ------------------------------------------------------------------ Splatoon: session clones

    def my_lobby_clone(self): return 2 + self.index

    def start_session_clones(self):
        c = self.add_send_clone(self.my_lobby_clone())
        self.announce(c)
        self.subscribe(2 + self.host_index, 1)
        self.subscribe(0, 3)
        self.subscribe(1, 3)
        self.flags, self.phase = 0, 1
        self.publish_state()
        self.flag_steps = [(self.frame + 26, 2)]

    def publish_state(self):
        self.set_reliable(self.my_lobby_clone(), 0, struct.pack('>IHHI', self.flags, self.phase, 2, 0), period=3.0)

    def set_phase(self, phase):
        if phase == self.phase: return
        self.phase = phase
        self.publish_state()
        self.log('phase %d' % phase)
        if phase == 12: self.phase12_at = self.now()
        self.app.on_phase(self, phase)

    def on_value(self, cid, ctype, el, value, station, clock):
        if cid == 2 + self.host_index and el == 0 and len(value) >= 6:
            flags, phase = u32(value, 0), u16(value, 4)
            if (flags, phase) != (self.host_flags, self.host_phase):
                self.host_flags, self.host_phase = flags, phase
                self.follow_host()
        elif cid == 1 and el == 0 and len(value) >= 2:
            ph = u16(value, 0)
            if ph != self.host_phase: self.host_phase = ph; self.follow_host()
        elif cid == 1 and el == 1 and len(value) >= 8:
            self.start_clock, frames = u32(value, 0), u32(value, 4)
            self.battle_len = frames * 2
            self.log('battle starts at clone clock %d (now %d), %d frames' % (self.start_clock, self.clock(), frames))
        self.app.on_reliable(self, cid, el, value, station, clock)

    def on_event(self, cid, el, index, station, clock, value):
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
            if c and not c.closing:
                c.closing = True; c.announced = self.now(); self.clone_cmd(0x83, 2, c.id)
        for cid in [k for k in self.remotes if k >= 0xc8]: del self.remotes[cid]
        self.locks = {}
        self.start_clock = None
        self.lock_at = None
        self.app.on_battle_closed(self)

    def pump_battle(self):
        if getattr(self, '_battle_setup', False):
            self._battle_setup = False
            self.log('battle clones: setting up (clone clock %d)' % self.clock())
            h = self.host_index
            for cid, ctype in [(0xc8, 3), (0xc9 + h, 1), (0xd1 + h, 1)] + [(c, 3) for c in range(0xe9, 0x109)]:
                if cid not in self.remotes: self.subscribe(cid, ctype)
            self.lock_at = self.frame + 33
            self.app.on_battle_clones(self)
        if self.battle and getattr(self, 'lock_at', None) and self.frame >= self.lock_at:
            self.lock_at = None
            ck = self.clock()
            for k in range(3):
                cid = 0xf1 + 3 * self.index + k
                self.locks[cid] = [ck, self.now(), False]
                self.clone_cmd(0xb1, 3, cid, clock=ck, participants=self.bitmap())

    # ------------------------------------------------------------------ Splatoon: lobby state message

    def on_lobby_msg(self, p):
        if len(p) < 0x116: return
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
        self.q(pia.UNRELIABLE, 1, m)

    # ------------------------------------------------------------------ the frame loop

    def on_tick(self):
        now = self.now()
        self.frame += 1
        if self.state == 'probe':
            if self.probe_ok is not None:
                if now - self.probe_ok > 0.035:
                    self.state = 'connect'
                    self.log('connecting to %s:%d' % self.host)
                    self.station_request(pia.STATION, 0, lambda aid: pia.build_connect_req(self.conn_id, 0, self.public, self.private, aid))
            elif now - self.probe_sent > 0.25:
                self.send_probes()
            if now - self.t0 > 20: self.close('no answer to NAT probes')
            return
        for aid, e in list(self.pending.items()):
            if now - e[1] > 0.5:
                e[1] = now; self.send_addr(e[2], e[3], e[0])
        if now - self.last_rx > 10 and not self.closed.done():
            self.close('nothing heard from the host for 10 s')
            return
        if self.state != 'mesh':
            if now - self.t0 > 30: self.close('handshake timed out in state %s' % self.state)
            return
        for seq, e in list(self.rel_pending.items()):
            if now - e[1] > 0.5:
                e[1] = now; self.q(pia.MESH, 1, pia.build_reliable(e[0], seq, self.rel_expect))
        if now >= self.next_session_clock:
            self.next_session_clock = now + 2.0
            self.send_addr(pia.SYNC_CLOCK, 0, pia.build_clock_req(self.tick()))
        if now >= self.next_rtt:
            self.rtt_sent += 1
            self.next_rtt = now + (0.215 if self.rtt_sent < 16 else 2.0)
            self.q(pia.RTT, 0, pia.build_rtt(False, self.tick()))
        if not self.participating and not self.leaving:
            if self.clock_rounds < 11:
                if now >= self.next_clock_req:
                    self.next_clock_req = now + 0.2
                    t = self.tick(); self.clock_reqs[t] = now
                    self.cseq += 1
                    self.q(pia.CLONE, 0, pia.build_clone_clock_req(self.frame, self.cseq, t))
            elif now - self.participate_sent > 0.5:
                self.participate_sent = now
                self.clone_simple(pia.CL_JOIN)
        if not self.leaving:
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

    def close(self, why):
        if not self.closed.done():
            self.log('peer closed: %s' % why)
            self.closed.set_result(why)
            if not self.joined.done(): self.joined.set_result(False)
            self.app.on_closed(self, why)

    async def _wait(self, what, seconds):
        end = self.now() + seconds
        while self.now() < end:
            if what(): return True
            await asyncio.sleep(1 / FPS)
        return what()

    async def leave(self):
        """Close our clones, end clone participation, leave the mesh, disconnect (run() keeps ticking)."""
        if self.closed.done() or self.state != 'mesh':
            self.close('left before joining'); return
        self.leaving = True
        self.log('leaving')
        for c in self.send_clones.values():
            if not c.closing:
                c.closing = True; c.announced = self.now(); self.clone_cmd(0x83, 2, c.id)
        ok1 = await self._wait(lambda: not self.send_clones, 0.6)
        ok2 = not self.participating
        for _ in range(3):                  # the host does not always answer the first one
            if ok2: break
            self.clone_simple(pia.CL_LEAVE)
            ok2 = await self._wait(lambda: 'exit_ack' in self.got, 0.3)
        self.reliable_send(pia.build_leave_req(self.index, self.public['addr'], self.public['port']))
        ok3 = await self._wait(lambda: 'leave_resp' in self.got, 0.6)
        self.send_addr(pia.STATION, 0, pia.build_disconnect_req())
        ok4 = await self._wait(lambda: 'disconnect_resp' in self.got, 0.6)
        self.log('left: clones closed %s, exit ack %s, leave response %s, disconnect response %s' % (ok1, ok2, ok3, ok4))
        self.close('left')


async def open_peer(sock, **kw):
    loop = asyncio.get_event_loop()
    peer = Peer(**kw)
    await loop.create_datagram_endpoint(lambda: peer, sock=sock)
    return peer


def make_trace(path):
    """A trace callback writing the same line format as tools/pia/udplog.c, so pia.py can read it."""
    f = open(path, 'w')
    def trace(direction, addr, b):
        f.write('%.6f %s 0 %s:%d %d %s\n' % (time.time(), direction, addr[0], addr[1], len(b), b.hex()))
        f.flush()
    return trace
