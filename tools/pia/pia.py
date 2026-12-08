#!/usr/bin/env python3
"""Pia (Splatoon 2.12.1, Wii U) peer-to-peer messages: parsers, builders and a timeline printer.

    python3 pia.py p1.log [--key session_key_file] [--count 200] [--all]

Formats are the ones seen in the 2026-12-07 1v1 capture (see NOTES-join.md). Everything is
big-endian. Splatoon's Pia is an old one: station protocol version 5 (wiki "3.3 - 4.10" layouts),
packet header "up to 5.6", message header "up to 5.4".

Builders exist where the format is fully understood (packet, station, mesh join/leave, reliable
wrapper, clock, RTT, NAT probe, keep-alive, clone control). Anything marked "raw" is only split
into fields that were observed, not understood.
"""
import sys, os, struct, zlib, hmac, hashlib, collections, socket

MAGIC = b"\x32\xab\x98\x64"

# Protocol types (16-bit, message header offset 0xC).
KEEP_ALIVE, STATION, MESH, SYNC_CLOCK, NAT, RTT, UNRELIABLE, CLONE = 0x00c0, 0x0100, 0x0200, 0x0210, 0x0400, 0x0600, 0x2000, 0x2400
PROTO_NAMES = {KEEP_ALIVE: "keepalive", STATION: "station", MESH: "mesh", SYNC_CLOCK: "clock", NAT: "nat",
               RTT: "rtt", UNRELIABLE: "unreliable", CLONE: "clone"}

STATION_INVALID, STATION_HOST, STATION_ALL = 253, 254, 255

# ---------------------------------------------------------------- packets

def sign(packet_without_mac, key):
    """HMAC-MD5 over header + messages, keyed with the whole 32-byte NEX matchmake session key."""
    return hmac.new(key, packet_without_mac, hashlib.md5).digest()

def parse_packet(b, key=None):
    """Returns (header dict, [message dict]). The trailing 16 bytes are the HMAC."""
    if b[:4] != MAGIC: raise ValueError("not a Pia packet")
    enc, cid, pid, st, dt = struct.unpack_from(">BBHHH", b, 4)
    hdr = dict(encrypted=enc, conn_id=cid, packet_id=pid, src_timer=st, dst_timer=dt)
    if key is not None: hdr["mac_ok"] = sign(b[:-16], key) == b[-16:]
    body = b[12:-16]; o = 0; msgs = []
    while o + 20 <= len(body):
        fl, src, size, dst, srcid, ptype, port, res = struct.unpack_from(">BBHIIHHI", body, o)
        msgs.append(dict(flags=fl, src=src, size=size, dst=dst, src_id=srcid, ptype=ptype, port=port,
                         payload=body[o + 20:o + 20 + size]))
        o += 20 + ((size + 3) & ~3)
    return hdr, msgs

def build_message(ptype, port, payload, src, src_id, dst=0, flags=0):
    """One message. src = own station index (253 before the join response). src_id = own RVCID.
    dst = bitmap of station indexes (1 << index), 0 before the mesh is joined. flags 8 = don't bundle."""
    pad = b"\0" * (-len(payload) % 4)
    return struct.pack(">BBHIIHHI", flags, src, len(payload), dst, src_id, ptype, port, 0) + payload + pad

def build_packet(messages, key, conn_id, packet_id, src_timer, dst_timer):
    """conn_id/packet_id are 0 for packets sent "to an address" (NAT probes, station handshake, clock
    requests); otherwise conn_id is the id we put in our own connection request and packet_id counts
    from 1 (skipping 0 on wrap). Timers are milliseconds & 0xffff (dst_timer 0 = nothing heard yet)."""
    b = MAGIC + struct.pack(">BBHHH", 1, conn_id, packet_id, src_timer & 0xffff, dst_timer & 0xffff) + b"".join(messages)
    return b + sign(b, key)

# ---------------------------------------------------------------- common types

def ip(b): return socket.inet_ntoa(b)

def parse_station_address(b):
    """8 bytes: IPv4, port, extension id (0)."""
    return dict(addr=ip(b[:4]), port=struct.unpack_from(">H", b, 4)[0], ext=struct.unpack_from(">H", b, 6)[0])

def build_station_address(addr, port, ext=0):
    return socket.inet_aton(addr) + struct.pack(">HH", port, ext)

LOC_SIZE = 27
def parse_location(b):
    """StationLocation, 27 bytes (wiki "up to 4.10"). Fields come from the NEX station URL."""
    pid, cid, rvcid, urltype, sid, stream, natm, natf, typ, probeinit = struct.unpack_from(">IIIBBBBBBB", b, 8)
    d = parse_station_address(b[:8])
    d.update(pid=pid, cid=cid, rvcid=rvcid, urltype=urltype, sid=sid, stream=stream, natm=natm, natf=natf,
             type=typ, probeinit=probeinit)
    return d

def build_location(addr, port, pid, rvcid, cid=0, urltype=1, sid=15, stream=0, natm=1, natf=2, type=3, probeinit=0, ext=0):
    return build_station_address(addr, port, ext) + struct.pack(">IIIBBBBBBB", pid, cid, rvcid, urltype, sid, stream,
                                                           natm, natf, type, probeinit)

def parse_conn_info(b):
    """StationConnectionInfo: public location then private location (54 bytes)."""
    return dict(public=parse_location(b[:27]), private=parse_location(b[27:54]))

def build_conn_info(public, private):
    return build_location(**public) + build_location(**private)

def loc_str(l): return f"{l['addr']}:{l['port']} pid={l['pid']:#x} rvcid={l['rvcid']} natm={l['natm']} natf={l['natf']} type={l['type']}"

# ---------------------------------------------------------------- station protocol (0x0100, port 0)

ST_CONNECT_REQ, ST_CONNECT_RESP, ST_DISCONNECT_REQ, ST_DISCONNECT_RESP, ST_ACK = 1, 2, 3, 4, 5
STATION_VERSION = 5

def parse_station(p):
    t = p[0]
    if t == ST_CONNECT_REQ:
        return dict(type="connect_req", conn_id=p[1], version=p[2], inverse=p[3], info=parse_conn_info(p[4:58]),
                    ack_id=struct.unpack_from(">I", p, 58)[0])
    if t == ST_CONNECT_RESP:
        if len(p) < 80: return dict(type="connect_denied", result=p[1], version=p[2])
        name = p[36:68].decode("utf-16-be")[:p[68]]
        return dict(type="connect_resp", result=p[1], version=p[2], platform=p[3], token=p[4:36].rstrip(b"\0").decode(),
                    name=name, language=p[69], gathering_id=struct.unpack_from(">I", p, 70)[0],
                    ack_id=struct.unpack_from(">I", p, 76)[0])
    if t == ST_DISCONNECT_REQ: return dict(type="disconnect_req")
    if t == ST_DISCONNECT_RESP: return dict(type="disconnect_resp")
    if t == ST_ACK: return dict(type="ack", ack_id=struct.unpack_from(">I", p, 4)[0])
    return dict(type=f"station_{t}", raw=p.hex())

def build_connect_req(conn_id, inverse, public, private, ack_id):
    """62 bytes. conn_id: random 2..255, becomes the packet header connection id once connected.
    inverse: 0 for the station that starts, 1 for the answer going the other way."""
    return struct.pack(">BBBB", ST_CONNECT_REQ, conn_id, STATION_VERSION, inverse) + build_conn_info(public, private) + struct.pack(">I", ack_id)

def build_connect_resp(name, gathering_id, ack_id, token="0_0_1", language=0, platform=3):
    """80 bytes. token is the 32-byte identification token ("0_0_1" in the capture)."""
    n = name.encode("utf-16-be")[:32]
    return (struct.pack(">BBBB", ST_CONNECT_RESP, 0, STATION_VERSION, platform) + token.encode().ljust(32, b"\0") +
            n.ljust(32, b"\0") + struct.pack(">BBIHI", len(n) // 2, language, gathering_id, 0, ack_id))

def build_station_ack(ack_id): return struct.pack(">BxxxI", ST_ACK, ack_id)
def build_disconnect_req(): return bytes([ST_DISCONNECT_REQ])
def build_disconnect_resp(): return bytes([ST_DISCONNECT_RESP])

# ---------------------------------------------------------------- reliable sliding window (mesh port 1)

RELIABLE_FIRST_SEQ = 0xfffff82f   # both stations started here in the capture

def parse_reliable(p):
    """24-byte wrapper: flags, payload size, pad, sequence id, ack id (= next sequence expected), 8 bytes
    of extra acks. flags 3 = data (one whole message), flags 0 with size 0 = pure ack."""
    flags, size, pad, seq, ack, extra = struct.unpack_from(">HHIIIQ", p, 0)
    return dict(flags=flags, seq=seq, ack=ack, extra=extra, data=p[24:24 + size])

def build_reliable(data, seq, ack, flags=3):
    return struct.pack(">HHIIIQ", flags, len(data), 0, seq, ack, 0) + data

def build_reliable_ack(ack): return struct.pack(">HHIIIQ", 0, 0, 0, 0, ack, 0)

# ---------------------------------------------------------------- mesh / session protocol (0x0200)

M_JOIN_REQ, M_JOIN_RESP, M_LEAVE_REQ, M_LEAVE_RESP, M_UPDATE, M_CONN_REPORT, M_RELAY_ROUTE = 1, 2, 4, 8, 0x20, 0x80, 0x81
STATION_INFO_SIZE = 56

def parse_station_infos(b, n):
    out = []
    for i in range(n):
        e = b[i * 56:i * 56 + 56]
        if len(e) < 56: break
        d = parse_conn_info(e); d["index"] = e[54]; out.append(d)
    return out

def build_station_info(public, private, index): return build_conn_info(public, private) + bytes([index, 0])

def parse_mesh(p):
    t = p[0]
    if t == M_JOIN_REQ:
        return dict(type="join_req", index=p[1], address=parse_station_address(p[4:12]), ack_id=struct.unpack_from(">I", p, 12)[0])
    if t == M_JOIN_RESP:
        if len(p) < 12: return dict(type="join_refused", reason=p[4] if len(p) > 4 else None)
        n = p[6]
        return dict(type="join_resp", num_stations=p[1], host_index=p[2], your_index=p[3], fragments=p[4], fragment=p[5],
                    count=n, base=p[7], max_stations=p[8], stations=parse_station_infos(p[12:], n),
                    ack_id=struct.unpack_from(">I", p, 12 + 56 * n)[0])
    if t in (M_LEAVE_REQ, M_LEAVE_RESP):
        return dict(type="leave_req" if t == M_LEAVE_REQ else "leave_resp", index=p[1], address=parse_station_address(p[4:12]))
    if t == M_UPDATE:
        n = p[10]   # the message always carries max_stations (10) slots; only the first n are filled
        return dict(type="update_mesh", num_stations=p[1], host_index=p[2], counter=struct.unpack_from(">I", p, 4)[0],
                    fragments=p[8], fragment=p[9], count=n, base=p[11], stations=parse_station_infos(p[12:], n))
    if t == M_CONN_REPORT: return dict(type="connection_report", raw=p.hex())
    if t == M_RELAY_ROUTE: return dict(type="relay_route_directions", raw=p.hex())
    return dict(type=f"mesh_{t:#x}", raw=p.hex())

def build_join_req(public_addr, public_port, ack_id):
    """16 bytes, sent on port 0 (unreliable, acked with a station ack)."""
    return struct.pack(">BBH", M_JOIN_REQ, STATION_INVALID, 0) + build_station_address(public_addr, public_port) + struct.pack(">I", ack_id)

def build_leave_req(index, public_addr, public_port):
    """12 bytes, sent on port 1 inside the reliable wrapper."""
    return struct.pack(">BBH", M_LEAVE_REQ, index, 0) + build_station_address(public_addr, public_port)

# Sent once by the joiner right after the first update_mesh (port 1, reliable). 2-station capture only.
CONN_REPORT_2STATIONS = bytes.fromhex("8000010100000001000000013200000001000000000000000000")

# ---------------------------------------------------------------- sync clock (0x0210), RTT (0x0600), NAT (0x0400)

def parse_clock(p):
    tick, clock = struct.unpack(">QQ", p[:16])
    return dict(type="clock_reply" if clock else "clock_req", tick=tick, clock_ms=clock)

def build_clock_req(tick): return struct.pack(">QQ", tick, 0)
def build_clock_reply(tick, clock_ms): return struct.pack(">QQ", tick, clock_ms)   # host only

def parse_rtt(p):
    kind, pad, tick = struct.unpack(">IIQ", p[:16])
    return dict(type="rtt_reply" if kind else "rtt_req", tick=tick)

def build_rtt(reply, tick): return struct.pack(">IIQ", 1 if reply else 0, 0, tick)

def parse_nat(p, port):
    """port 1 = probe request, port 2 = probe reply, port 3 = "Dummy" (5 ascii bytes, sent to the NAT
    check server to keep the mapping open). Bytes 5-7 of a probe are uninitialised."""
    if port == 3: return dict(type="dummy", text=p.decode("ascii", "replace"))
    rvcid, kind = struct.unpack_from(">IB", p, 0)
    return dict(type="probe_reply" if port == 2 else "probe_req", rvcid=rvcid, kind=kind, tick=struct.unpack_from(">Q", p, 8)[0])

def build_nat_probe(rvcid, reply, tick):
    """Send with flags=8, port 1 (request, own tick) or port 2 (reply, the tick from the request)."""
    return struct.pack(">IBxxxQ", rvcid, 1 if reply else 0, tick)

# ---------------------------------------------------------------- clone protocol (0x2400, port 0)

CLONE_VERSION = 3
CL_CLOCK_REQ, CL_CLOCK_REPLY, CL_JOIN, CL_LEAVE, CL_NOT_JOINED, CL_LEAVE_ACK, CL_DATA = 0x11, 0x22, 0x31, 0x32, 0x33, 0x41, 0xd3
CLONE_TYPES = {1: "recv", 2: "send", 3: "atomic"}
# Command families (high nibble = which extra fields follow the 16-byte base) and sub types (low nibble).
CL_SUB = {1: "req", 2: "ack", 3: "end", 4: "end_ack"}

def parse_clone(p):
    ver, typ, frame = struct.unpack_from(">BBH", p, 0)
    d = dict(mtype=typ, frame=frame)
    if typ in (CL_JOIN, CL_LEAVE, CL_NOT_JOINED):
        d.update(type={CL_JOIN: "participate", CL_LEAVE: "participate_end", CL_NOT_JOINED: "participate_ack"}[typ],
                 seq=struct.unpack_from(">I", p, 4)[0])
    elif typ == CL_LEAVE_ACK:
        d.update(type="exit_ack", seq=struct.unpack_from(">I", p, 4)[0], value=struct.unpack_from(">I", p, 8)[0])
    elif typ == CL_CLOCK_REQ:
        d.update(type="clock_req", seq=struct.unpack_from(">I", p, 4)[0], tick=struct.unpack_from(">Q", p, 8)[0])
    elif typ == CL_CLOCK_REPLY:
        seq, clock, rvcid, tick = struct.unpack_from(">IIIQ", p, 4)
        d.update(type="clock_reply", seq=seq, clock=clock, rvcid=rvcid, tick=tick)
    elif typ >> 4 >= 8:
        ctype, station, pad, clone_id = struct.unpack_from(">BBHI", p, 4)
        d.update(ctype=ctype, station=station, clone_id=clone_id)
        fam, sub = typ >> 4, typ & 15
        if typ == CL_DATA:
            d.update(type="data", records=parse_records(zlib.decompress(p[12:])))
        else:
            d.update(type=f"cmd_{CL_SUB.get(sub, sub)}", family=fam, seq=struct.unpack_from(">I", p, 12)[0])
            o = 16
            if fam >= 9: d["clock"] = struct.unpack_from(">I", p, o)[0]; o += 4
            if fam in (0xa, 0xc): d["count"] = p[o]; o += 4          # 1 byte + 3 uninitialised
            if fam in (0xb, 0xc): d["participants"] = struct.unpack_from(">I", p, o)[0]; o += 4
    else:
        d.update(type=f"clone_{typ:#x}", raw=p.hex())
    return d

def clone_header(mtype, frame): return struct.pack(">BBH", CLONE_VERSION, mtype, frame & 0xffff)

def build_clone_simple(mtype, frame, seq, extra=b""):
    """participate (0x31), participate_ack (0x33), participate_end (0x32), exit_ack (0x41, extra = u32 1)."""
    return clone_header(mtype, frame) + struct.pack(">I", seq) + extra

def build_clone_clock_req(frame, seq, tick): return clone_header(CL_CLOCK_REQ, frame) + struct.pack(">IQ", seq, tick)

def build_clone_cmd(mtype, frame, ctype, station, clone_id, seq, clock=None, count=None, participants=None):
    """0x81..0x84, 0x91, 0xa1/0xa2, 0xb1, 0xc1. ctype: 1 receive (station 0xfd), 2 send (own station index),
    3 atomic (station 0xfd)."""
    b = clone_header(mtype, frame) + struct.pack(">BBHII", ctype, station, 0, clone_id, seq)
    if clock is not None: b += struct.pack(">I", clock)
    if count is not None: b += struct.pack(">Bxxx", count)
    if participants is not None: b += struct.pack(">I", participants)
    return b

def parse_records(z):
    """Records inside a data message: kind (0x10 unreliable, 0x20 reliable, 0x30 event), length, element id, body."""
    out = []; o = 0
    while o + 2 <= len(z):
        kind, ln = z[o], z[o + 1]
        if ln < 2: break
        r = z[o:o + ln]; o += ln
        d = dict(kind=kind, element=struct.unpack_from(">H", r, 2)[0] if ln >= 4 else None, raw=r)
        if kind == 0x10 and ln >= 10:
            d.update(op="value", clock=struct.unpack_from(">I", r, 6)[0], value=r[10:])
        elif kind == 0x20 and ln >= 6:
            op = r[4]; d["station"] = r[5]
            if op == 3: d.update(op="set", dest=struct.unpack_from(">I", r, 6)[0], clock=struct.unpack_from(">I", r, 10)[0], value=r[14:])
            elif op == 5: d.update(op="ack", clock=struct.unpack_from(">I", r, 6)[0])
            elif op == 1: d.update(op="init_req")
            elif op == 4: d.update(op="init_ack")
            else: d.update(op=f"op{op}")
        elif kind == 0x30 and ln >= 7:
            op = r[4]; d["station"] = r[5]
            if op == 3 and ln >= 26:
                d.update(op="event", index=struct.unpack_from(">I", r, 6)[0], dest=struct.unpack_from(">I", r, 10)[0],
                         clock=struct.unpack_from(">I", r, 14)[0], mask=r[18:26].hex(), value=r[26:])
            elif op == 4: d.update(op="ack", index=struct.unpack_from(">H", r, 5)[0])
            else: d.update(op=f"op{op}")
        out.append(d)
    return out

def build_clone_data(frame, ctype, station, clone_id, records):
    """records = already encoded record bytes. zlib level 1, sync flush then finish, like the game."""
    c = zlib.compressobj(1)
    z = c.compress(b"".join(records)) + c.flush(zlib.Z_SYNC_FLUSH) + c.flush()
    return clone_header(CL_DATA, frame) + struct.pack(">BBHI", ctype, station, 0, clone_id) + z

def rec_reliable_set(element, station, dest, clock, value):
    return struct.pack(">BBHBBII", 0x20, 14 + len(value), element, 3, station, dest, clock) + value
def rec_reliable_ack(element, station, clock): return struct.pack(">BBHBBI", 0x20, 10, element, 5, station, clock)
def rec_unreliable(element, clock, value): return struct.pack(">BBHHI", 0x10, 10 + len(value), element, 0, clock) + value
def rec_event_ack(element, index): return struct.pack(">BBHBH", 0x30, 7, element, 4, index)

# ---------------------------------------------------------------- Splatoon lobby state (0x2000, port 1)

LOBBY_SLOTS = 19
def parse_lobby(p):
    """278 or 289 bytes, sent every frame while the lobby state is settling. Field meanings are guesses."""
    d = dict(type="lobby", size=len(p), head=p[:3].hex(), list_version=struct.unpack_from(">I", p, 3)[0],
             seen_version=struct.unpack_from(">I", p, 15)[0], join_clock=struct.unpack_from(">I", p, 23)[0],
             decided=struct.unpack_from(">I", p, 32)[0])
    slots = []
    for i in range(LOBBY_SLOTS):
        pid, a, b = struct.unpack_from(">IiI", p, 0x24 + 12 * i)
        if pid != 0xfffffffd: slots.append((pid, a, b))
    d["members"] = slots
    d["stage"], d["rule"], d["flag"] = p[0x108], p[0x109], p[0x10a]
    d["tail"] = p[0x10b:].hex()
    return d

# ---------------------------------------------------------------- describing messages

def describe(m):
    """One readable line for a message dict from parse_packet."""
    p, t, port = m["payload"], m["ptype"], m["port"]
    try:
        if t == KEEP_ALIVE: return "keep-alive"
        if t == STATION:
            d = parse_station(p)
            if d["type"] == "connect_req":
                return (f"station connect_req conn_id={d['conn_id']} version={d['version']} inverse={d['inverse']} ack_id={d['ack_id']:#x}"
                        f" public[{loc_str(d['info']['public'])}] private[{loc_str(d['info']['private'])}]")
            if d["type"] == "connect_resp":
                return (f"station connect_resp result={d['result']} version={d['version']} platform={d['platform']} token={d['token']!r}"
                        f" name={d['name']!r} gid={d['gathering_id']} ack_id={d['ack_id']:#x}")
            if d["type"] == "ack": return f"station ack {d['ack_id']:#x}"
            return "station " + d["type"]
        if t == MESH:
            rel = ""
            if port == 1:
                r = parse_reliable(p)
                if not r["data"]: return f"mesh reliable-ack next={r['ack']:#x}"
                rel = f"reliable seq={r['seq']:#x} ack={r['ack']:#x} "; p = r["data"]
            d = parse_mesh(p)
            if d["type"] == "join_req": return f"mesh {rel}join_req index={d['index']} addr={d['address']['addr']}:{d['address']['port']} ack_id={d['ack_id']:#x}"
            if d["type"] in ("join_resp", "update_mesh"):
                s = " ".join(f"[{x['index']}: {x['public']['addr']}:{x['public']['port']} / {x['private']['addr']}:{x['private']['port']} pid={x['public']['pid']:#x} rvcid={x['public']['rvcid']}]" for x in d["stations"])
                if d["type"] == "join_resp":
                    return f"mesh {rel}join_resp stations={d['num_stations']} host={d['host_index']} you={d['your_index']} max={d['max_stations']} ack_id={d['ack_id']:#x} {s}"
                return f"mesh {rel}update_mesh stations={d['num_stations']} host={d['host_index']} counter={d['counter']} {s}"
            if d["type"] in ("leave_req", "leave_resp"): return f"mesh {rel}{d['type']} index={d['index']} addr={d['address']['addr']}:{d['address']['port']}"
            return f"mesh {rel}{d['type']} {d.get('raw', '')[:96]}"
        if t == SYNC_CLOCK:
            d = parse_clock(p)
            return f"clock request tick={d['tick']:#x}" if d["type"] == "clock_req" else f"clock reply tick={d['tick']:#x} session_clock={d['clock_ms']} ms"
        if t == RTT:
            d = parse_rtt(p); return f"{d['type'].replace('_', ' ')} tick={d['tick']:#x}"
        if t == NAT:
            d = parse_nat(p, port)
            if d["type"] == "dummy": return f"nat dummy {d['text']!r}"
            return f"nat {d['type']} rvcid={d['rvcid']} tick={d['tick']:#x}"
        if t == UNRELIABLE and port == 1:
            d = parse_lobby(p)
            mem = ",".join(f"{x[0]:#x}" for x in d["members"])
            return (f"lobby[{d['size']}] list_version={d['list_version']} seen={d['seen_version']} join_clock={d['join_clock']}"
                    f" decided={d['decided']} members=[{mem}] stage={d['stage']:#x} rule={d['rule']:#x} flag={d['flag']:#x}")
        if t == CLONE:
            d = parse_clone(p); k = d["type"]
            if k in ("participate", "participate_end", "participate_ack"): return f"clone {k} frame={d['frame']} seq={d['seq']}"
            if k == "exit_ack": return f"clone exit_ack frame={d['frame']} seq={d['seq']} value={d['value']}"
            if k == "clock_req": return f"clone clock_req frame={d['frame']} seq={d['seq']} tick={d['tick']:#x}"
            if k == "clock_reply": return f"clone clock_reply frame={d['frame']} seq={d['seq']} clock={d['clock']} rvcid={d['rvcid']} tick={d['tick']:#x}"
            who = f"{CLONE_TYPES.get(d['ctype'], d['ctype'])}/{d['station']} id={d['clone_id']:#x}"
            if k == "data":
                rs = []
                for r in d["records"]:
                    s = f"{r['kind']:#x} el{r['element']} {r.get('op', '?')}"
                    if "clock" in r: s += f"@{r['clock']}"
                    if r.get("value"): s += f" {r['value'].hex()[:40]}{'..' if len(r['value']) > 20 else ''}"
                    rs.append(s)
                return f"clone data {who} frame={d['frame']} " + "; ".join(rs)
            s = f"clone {d['mtype']:#x} {k} {who} seq={d['seq']}"
            for f in ("clock", "count", "participants"):
                if f in d: s += f" {f}={d[f]}"
            return s
    except Exception as e:
        return f"{PROTO_NAMES.get(t, hex(t))}:{port} (parse error {e}) {p.hex()[:80]}"
    return f"{PROTO_NAMES.get(t, hex(t))}:{port} n={len(p)} {p.hex()[:80]}"

# ---------------------------------------------------------------- capture reading and timeline

def read_log(path):
    """udplog lines: time S|R local_port peer length hex. Yields Pia packets only (by magic)."""
    for line in open(path):
        f = line.split()
        if len(f) < 6 or not f[5].startswith("32ab9864"): continue
        yield float(f[0]), f[1], f[3], bytes.fromhex(f[5])

def find_key(path, explicit=None):
    cands = [explicit] if explicit else []
    here = os.path.dirname(os.path.abspath(__file__))
    cap = os.path.join(here, "captures")
    if os.path.isdir(cap): cands += [os.path.join(cap, f) for f in sorted(os.listdir(cap)) if f.endswith(".session_key")]
    for c in cands:
        if c and os.path.exists(c):
            s = open(c, "rb").read().strip()
            try: return bytes.fromhex(s.decode())
            except Exception: return s
    return None

def main(argv):
    if len(argv) < 2: print(__doc__); return 1
    path = argv[1]; count = 200; keyfile = None; show_all = "--all" in argv
    if "--count" in argv: count = int(argv[argv.index("--count") + 1])
    if "--key" in argv: keyfile = argv[argv.index("--key") + 1]
    key = find_key(path, keyfile)
    t0 = None; shown = 0; npk = collections.Counter(); mac = collections.Counter()
    cnt = collections.Counter(); first = {}; last_t = 0; milestones = []
    seen_ms = set(); pre_dummy = 0
    def milestone(name, t):
        if name not in seen_ms: seen_ms.add(name); milestones.append((t, name))
    for t, d, peer, b in read_log(path):
        hdr, msgs = parse_packet(b, key)
        if t0 is None:
            if all(m["ptype"] == NAT and m["port"] == 3 for m in msgs): pre_dummy += 1; continue
            t0 = t      # time 0 = first packet exchanged with a peer
        rt = t - t0; last_t = rt
        npk[d] += 1
        if key: mac[hdr["mac_ok"]] += 1
        for m in msgs:
            p = m["payload"]; sub = ""
            if m["ptype"] == CLONE and len(p) > 1: sub = f" {p[1]:#04x}"
            elif m["ptype"] == STATION and p: sub = f" type {p[0]}"
            elif m["ptype"] == MESH and m["port"] == 0 and p: sub = f" type {p[0]:#x}"
            elif m["ptype"] == MESH and m["port"] == 1: sub = f" type {p[24]:#x}" if len(p) > 24 else " ack"
            k = (d, PROTO_NAMES.get(m["ptype"], hex(m["ptype"])) + f":{m['port']}" + sub)
            cnt[k] += 1; first.setdefault(k, rt)
            # milestones
            if m["ptype"] == NAT: milestone("first NAT probe", rt)
            if m["ptype"] == STATION and p and p[0] == 1: milestone(f"station connect_req (first one is {'sent' if d == 'S' else 'received'})", rt)
            if m["ptype"] == MESH and m["port"] == 0 and p and p[0] == 1: milestone("mesh join_req", rt)
            if m["ptype"] == MESH and m["port"] == 0 and p and p[0] == 2: milestone("mesh join_resp", rt)
            if m["ptype"] == SYNC_CLOCK: milestone("first session clock sync", rt)
            if m["ptype"] == UNRELIABLE:
                milestone("first lobby state message", rt)
                if len(p) > 0x23 and p[0x23]: milestone("lobby state: match decided", rt)
            if m["ptype"] == CLONE and len(p) >= 8:
                cid = struct.unpack_from(">I", p, 8)[0] if p[1] >= 0x80 else None
                if p[1] == CL_JOIN and m["src"] != 0: milestone("clone participate (joiner)", rt)
                if cid is not None and cid >= 0xc8 and p[1] != CL_DATA and p[1] & 15 == 1: milestone("battle clones registered (0xc8..)", rt)
                if cid in (0xd1, 0xd2) and p[1] == CL_DATA:
                    try:
                        if any(r["kind"] == 0x10 for r in parse_records(zlib.decompress(p[12:]))): milestone("first player state record", rt)
                    except Exception: pass
                if cid is not None and cid >= 0xc8 and p[1] == 0x83: milestone("battle clones unregistered", rt)
                if p[1] == CL_LEAVE: milestone("clone participate_end", rt)
            if m["ptype"] == MESH and m["port"] == 1 and len(p) > 24 and p[24] == M_LEAVE_REQ: milestone("mesh leave_req", rt)
            if m["ptype"] == STATION and p and p[0] == 3: milestone("station disconnect", rt)
            if shown < count or show_all:
                shown += 1
                print(f"{rt:8.3f} {d} {peer:<21} c={hdr['conn_id']:<3} p={hdr['packet_id']:<5} st={m['src']:<3} dst={m['dst']:#x} id={m['src_id']} fl={m['flags']} | {describe(m)}")
    print(f"\n== summary of {path}: {npk['S']} packets sent, {npk['R']} received, {last_t:.1f} s"
          f" (plus {pre_dummy} NAT dummy packets before the first peer packet)")
    if key: print(f"   HMAC-MD5 check: {mac[True]} ok, {mac[False]} bad")
    else: print("   (no session key found; HMAC not checked)")
    print("   milestones:")
    for t, name in milestones: print(f"   {t:8.3f}  {name}")
    print("   messages by direction and type (count, first seen):")
    for k in sorted(cnt, key=lambda k: (k[1], k[0])): print(f"     {k[0]} {k[1]:<24} {cnt[k]:6d}   {first[k]:8.3f}")
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv))
