# Pia join sequence, as Splatoon 2.12.1 does it

What a peer sends and answers from the moment it knows the match session until the battle runs.
Source: the 2026-12-07 1v1 capture (`captures/`), decoded with `pia.py`
(`python3 pia.py p1.log` prints the timeline; `--all` prints every message).

Each claim is marked:

- **[V]** verified: the parser/builder in `pia.py` reproduces every such message in the capture
  byte for byte, or the value was cross-checked against something else.
- **[O]** observed: seen in this one two-player capture, layout clear, meaning partly inferred.
- **[G]** guess.

Nothing here has been tested by sending packets to a real game. The capture has only two
stations (host + one joiner), so everything about three or more stations is unknown.

## Who is who in the capture

| | p1 (`p1.log`) | p2 (`p2.log`) |
| --- | --- | --- |
| Role | **host** (created the matchmake session) | joiner |
| Station index | 0 | 1 (253 until the join response) |
| PID | `0x540f596a` | `0x65d124e5` |
| RVCID (NEX connection id) | 5 | 6 |
| Name in connect response | `Guest` | `Player2` |
| Pia connection id (own choice) | 64 | 110 |
| P2P UDP port | 57237 | 62180 |

The host uses its real station index (0) everywhere. The wiki's "254 = host" value never
appears. [V]

## Values that come from NEX

- **Session key**: the full 32 bytes of the matchmake session key sign every packet (HMAC-MD5). [V]
- **Gathering id**: sent in the station connect response (`8` here). [V]
- **RVCID** (the connection id the secure server gives at Register): this is the "source id"
  in every Pia message header and the id in NAT probes. It is *not* the PID. [V: PIDs on this
  server are random 10-digit numbers, the header ids are 5 and 6]
- **PID**: inside the StationLocation and in Splatoon's lobby message. [V]
- **Station URLs** (public and private) of both sides: copied into the StationLocation
  (address, port, PID, RVCID, sid=15, natm=1, natf=2, type=3 public / 0 private). [O]
- **NAT probe initiation** (`RequestProbeInitiation(Ext)` / `InitiateProbe`): decides when each
  side starts sending probe requests. Not visible in the Pia traffic.

## Packet layer

```
0x00  4  magic 32 ab 98 64
0x04  1  1 (not encrypted)
0x05  1  connection id
0x06  2  packet id
0x08  2  source timer   (sender's milliseconds, low 16 bits)
0x0a  2  dest timer     (sender's estimate of the receiver's timer; 0 = nothing heard yet)
0x0c     messages
 end 16  HMAC-MD5(key = 32-byte session key, data = everything before it)
```

Message (20-byte header, payload padded to 4):

```
0x00  1  flags          0, or 8 = "do not bundle" (NAT probes only)
0x01  1  source station index (253 = not in the mesh yet)
0x02  2  payload size
0x04  4  destination    bitmap of station indexes (1 << index); 0 before the mesh is joined
0x08  4  source id      = sender's RVCID
0x0c  2  protocol type
0x0e  2  protocol port
0x10  4  0
```

Rules seen [V unless marked]:

- **Connection id / packet id.** Two kinds of packet:
  - "to an address": connection id 0 (or 1, see below), packet id 0. Used for NAT probes, the
    whole station handshake, the mesh join request, station acks, the joiner's session clock
    requests, and the host's leave/disconnect responses.
  - "on the connection": connection id = the id the *sender* put in its own connect request
    (64 for the host, 110 for the joiner), packet id counting 1, 2, 3... per peer.
  - A station that has no index yet (source station 253) uses connection id **1** in address
    packets; once it has an index it uses 0. The host did the same before the mesh existed (its
    early NAT "Dummy" packets have connection id 1, station 253). [O]
- **Destination.** Flags bit 0 is never set, so the field is always a bitmap: host to joiner
  `0x2`, joiner to host `0x1`, and 0 on address packets.
- **Timers.** Destination timer = last source timer received from that peer + milliseconds since
  it arrived. Both wrap at 16 bits.
- **Bundling.** Several messages share a packet when they are sent in the same frame. The game
  sends at most once per frame (about 15-17 ms).
- Whether the receiver checks connection id, packet id order or the timers is unknown. Copy
  the capture.

## Timeline of the capture

Times in seconds from the host's first NAT probe (`p1.log`).

| Time | Event |
| --- | --- |
| -8.6 | Host starts sending 3 NAT "Dummy" packets every 15 s to the NAT check server (port 33335). |
| 0.000 | Host sends NAT probe requests; joiner replies. |
| 0.256 | Joiner sends probe requests; host replies. |
| 0.375 | **Joiner** sends station connect request. Handshake done at 0.464. |
| 0.478 | Joiner sends mesh join request. |
| 0.499 | Host sends join response (joiner becomes station 1) and clone `participate`. |
| 0.513 | Joiner: first session clock request (then every 2 s), clone `participate_ack`. |
| 0.533 | Host: reliable `update_mesh`. Joiner: connection report (0.558). Host: relay routes (0.582). |
| 0.617 | Joiner: clone clock request, 11 of them, 0.2 s apart. |
| 0.652 | Lobby state messages (Unreliable port 1), every frame until 1.96. |
| 0.681 | RTT requests start, both ways. |
| 2.678 | Joiner: clone `participate`. Session clones 0-3 are set up by 2.76. |
| 2.7-28.9 | Lobby. Host counts down on clone 0; each side re-sends its state every 3 s. |
| 28.89 | Host decides the match: phase 5, lobby state message with the stage, then the match info event (29.46). |
| 34.10 | Battle clones are set up (`0xc8`, `0xc9/ca`, `0xd1/d2`, `0xe9`-`0x108`). |
| 34.69 | Lock requests on six atomic clones. |
| 35.53 | First player state records. |
| 45.9 / 47.4 | Phase 8 (intro), phase 9 (battle starts; 180 s). |
| 167.4 | Phase 10 (last minute). |
| 228.1 | Result events on clones `0xc9`/`0xca`. Phase 12 at 229.7. |
| 231.16 | Battle send clones are closed (`0x83`/`0x84`). |
| 255.3 | Phase 13. |
| 275.30 | Joiner leaves: clone close, `participate_end`, mesh leave, station disconnect (275.51). |

## Step by step

"Joiner" is what a bot would be. Message formats are in the next section.

### 1. NAT probes (`0x0400`) [V format, O rules]

- A probe request goes out as two packets (one per target address, public and private), each
  with one message: port 1, flags 8.
- The receiver answers each request with a reply on port 2 that echoes the 8-byte tick and
  carries its own RVCID.
- Order here: host probed first (twice, 20 ms apart), joiner probed at 0.256 (four packets),
  host probed again at 0.332. The joiner sent its connect request 35 ms after getting replies.
- After that someone probes again about every 90 s (90.4 joiner, 180.5 host, 270.6 both). A bot
  must always answer requests; whether it must send its own later ones is unknown.
- A bot with a public address still has to take part: the game will not send a connect
  request, or accept one, before probing works [G]. The NEX side has to trigger the game's
  probes (`InitiateProbe`).

### 2. Station handshake (`0x0100` port 0) [V]

All in address packets. Every request carries an **ack id**; the receiver answers with a
station `ack` (type 5) carrying the same id. Ack ids are one counter per station starting at a
random value (`0xf22f869e` joiner, `0x001d6807` host) and go up by one per acked message,
including the mesh join request and join response. The wiki says un-acked messages are re-sent
every 500 ms; the capture had no loss, so that is not confirmed.

1. Joiner -> host: `connect_req` (connection id 110, inverse 0).
2. Host: `ack`. 20 ms later host -> joiner: `connect_req` (connection id 64, inverse 1).
3. Joiner: `ack`, then `connect_resp` (name, gathering id).
4. Host: `ack`, then its own `connect_resp`.
5. Joiner: `ack`.

The side that wants to join starts. The other side's request has inverse = 1.

### 3. Mesh join (`0x0200`) [V]

1. Joiner -> host, port 0, address packet: `join_req` (station index 253, joiner's public
   address, next ack id).
2. Host: station `ack`, then `join_resp` on port 0. This is the host's first packet on the
   connection (connection id 64, packet id 1), destination 0. It lists every station with its
   index and gives the joiner its index.
3. Joiner: station `ack` for the join response's ack id. From here the joiner uses its station
   index and destination bitmaps.
4. Host -> joiner, port 1 (reliable): `update_mesh` (type 0x20, counter 1). The joiner answers
   with a reliable ack.
5. Joiner -> host, port 1: `connection_report` (type 0x80). Host acks.
6. Host -> joiner, port 1: `relay_route_directions` (type 0x81). Joiner acks.
7. The host then re-sends the same `update_mesh` (same counter, new reliable sequence number)
   **every 10 s** for the whole session; each one must be acked. [V]

Port 1 uses the reliable wrapper: both sides start at sequence `0xfffff82f`; the ack field is
the next sequence expected from the other side; a pure ack is a wrapper with flags 0, size 0,
sequence 0. Acks went out within one or two frames.

With more than two stations the joiner presumably has to do step 2 with every other station in
the list [G, wiki says the others start it].

### 4. Session clock (`0x0210` port 0) [V]

Joiner -> host every 2.0 s, starting right after the join response, in an **address packet**
(connection id 0, destination 0): 8-byte local tick + 8 zero bytes. The host answers on the
connection with the same tick + its clock in milliseconds (9094 at the first reply: the host's
session was 9 s old). The host never sends requests.

Ticks are Wii U `OSGetSystemTime` units (62,156,250 per second). Only the echo matters.

### 5. RTT (`0x0600` port 0) [V]

Each side sends a request (kind 0, own tick); the other echoes it with kind 1. Each side sent
16 requests about 215 ms apart, then one every 2 s. Started about 180 ms after the join
response. A bot must answer; sending its own is probably needed for the host's statistics
only [G].

### 6. Keep-alive (`0x00c0` port 0) [V format, O rule]

Empty payload, alone in its packet, on the connection. Sent whenever nothing else was sent to
that peer for about 100-130 ms. None during the battle because clone data flows every frame.
The timeout that drops a silent peer is unknown.

### 7. Clone protocol start (`0x2400` port 0) [O]

1. Host -> joiner `participate` (0x31), in the same packet as the join response.
2. Joiner -> host `participate_ack` (0x33) in its first connection packet.
3. Joiner -> host `clock_req` (0x11) 11 times, 0.2 s apart; host answers each with
   `clock_reply` (0x22) carrying the clone clock. The clone clock is the host's, in units of
   1/120 s, and every later command and record is stamped with it.
4. Joiner -> host `participate` (0x31) once its clock is synced (2.1 s after joining). Host
   answers `participate_ack` (0x33).
5. Clones are then connected pair by pair (next section).

### 8. Splatoon lobby state (`0x2000` port 1) [O/G]

Starts 150 ms after the join response, both ways, one message per frame, until both sides
agree (1.3 s here). Starts again when the host decides the match. Details below.

### 9. Session clones 0-3

Set up right after the joiner's `participate`:

| Clone id | Kind | Owner | What it carries |
| --- | --- | --- | --- |
| 0 | atomic (shared) | host writes | el 0: u8 state (0, 1, 5, 4 around the match decision). el 1: u16 countdown, minus 15 every 15 frames. el 2: u8 0. |
| 1 | atomic (shared) | host writes | el 0: u16 **phase**. el 1: battle start clock + length. el 2: 18 bytes. el 3 (event): match info, 72 bytes. |
| 2 + station index | send clone of that station | each station | el 0 (reliable, 12 bytes): own flags + phase. el 1 (unreliable, 82 bytes, every 8 frames): player info. |

So the host owns send clone 2 and the joiner send clone 3; each has a receive clone for the
other's. Likely classes (from RPX strings): `Cmn::SystemSessionAtomicCloneObj`,
`Cmn::SystemGameAtomicCloneObj`, `Cmn::MatchPlayerClone` [G].

### 10. Match start

1. Host sets clone 1 el 0 (phase) to 5 and its own clone 2 state to phase 5; sends the lobby
   state message with `decided = 1` and the stage; the joiner echoes both.
2. State flags in each station's clone el 0 go `0x02 -> 0x12 -> 0x32 -> 0x72 -> 0xf2` over 0.4 s.
3. Host sends the match info event (clone 1 el 3), joiner acks it. Phase 6.
4. Phase 7 at 33.25. At 34.10 both sides set up the battle clones:

| Clone id | Kind | Notes |
| --- | --- | --- |
| `0xc8` | atomic | host locks it and sends an event (start clock, seed?) at 35.42 |
| `0xc9` + station | send clone | result event at the end (three u32) |
| `0xd1` + station | send clone | `Game::PlayerClone`: player state (`state.py`) and shot events |
| `0xe9`-`0x108` | 32 atomic clones | station 0 locks `0xf1`-`0xf3`, station 1 `0xf4`-`0xf6` (three per player, `0xf1 + 3 * index`) |

5. Host sets clone 1 el 1 = `start clock, 10800` (battle starts at that clone clock, lasts
   10800 frames = 180 s). Phase 8 (intro), then phase 9 exactly at the start clock.

### 11. End and leave

- Result events on `0xc9 + station`, phase 12, flags back to 0, send clones `0xc9`/`0xd1` closed
  with `0x83` -> `0x84`. Atomic clones are not closed with messages.
- Leaving (joiner): `0x83` for its send clone 3 (host answers `0x84`), `participate_end` (0x32)
  (host answers `exit_ack` 0x41), reliable mesh `leave_req` (host answers `leave_resp` on port
  0, twice, in address packets), station `disconnect_req` (host answers `disconnect_resp`).

## Message formats

### Station (`0x0100`)

`connect_req`, 62 bytes [V]:

```
0   1  type 1
1   1  own connection id (random 2..255)
2   1  version 5
3   1  inverse (0 = I started, 1 = answering yours)
4  27  public StationLocation
31 27  private StationLocation
58  4  ack id
```

StationLocation, 27 bytes [V]:

```
0   4  IPv4        6  2  0
4   2  port        8  4  PID
12  4  CID (0)     16 4  RVCID
20  1  URL type (1)   21 1 sid (15)   22 1 stream (0)
23  1  natm (1)       24 1 natf (2)   25 1 type (3 public, 0 private)   26 1 probeinit (0)
```

`connect_resp`, 80 bytes [V]:

```
0   1  type 2          1  1  result 0 (accepted)
2   1  version 5       3  1  platform 3 (Wii U)
4  32  identification token, ascii, zero padded ("0_0_1")
36 32  player name, UTF-16BE, zero padded
68  1  name length in characters      69 1 language (0)
70  4  gathering id                   74 2 0
76  4  ack id
```

`ack`: `05 00 00 00` + ack id. `disconnect_req`: `03`. `disconnect_resp`: `04`. [V]

### Mesh (`0x0200`)

Reliable wrapper (port 1), 24 bytes [V]:
`u16 flags (3 = data, 0 = ack) | u16 payload size | u32 0 | u32 sequence | u32 ack (next expected) | u64 0`.

`join_req` (port 0), 16 bytes [V]: `01 fd 00 00 | IPv4 | port | 00 00 | ack id`.

`join_resp` (port 0) [V]:

```
0  1 type 2             1 1 number of stations (with the joiner)
2  1 host index         3 1 joiner's index
4  1 fragments (1)      5 1 fragment index (0)
6  1 entries here       7 1 first entry index
8  1 max stations (10)  9 3 0
12    entries, 56 bytes each: public location (27), private location (27), station index, 0
end 4 ack id
```

`update_mesh` (port 1), always 572 bytes [V]:
`20 | number of stations | host index | 00 | u32 counter | fragments | fragment | entries | first index`,
then 10 entry slots of 56 bytes (unused ones zero).

`leave_req` (port 1) / `leave_resp` (port 0), 12 bytes [V]:
`04 or 08 | sender's station index | 00 00 | sender's public IPv4 | port | 00 00`.

`connection_report` (0x80, port 1), 26 bytes, joiner -> host once [O, not decoded]:
`80 00 01 01 00000001 00000001 32 000000 01 000000 00000000 0000`.
Probably station index 1, mesh counter 1, bitmap of stations it is connected to (1). For a
two-station mesh a bot can send these bytes as they are (`CONN_REPORT_2STATIONS`).

`relay_route_directions` (0x81, port 1), 119 bytes, host -> all [O, not decoded]: starts
`81 00 02 00 00000001 00000001 0040`, then a bit-packed route table. A bot only has to ack it.

### Session clock, RTT, NAT, keep-alive [V]

- Clock request: `u64 tick | u64 0`. Reply: `u64 same tick | u64 clock in ms`.
- RTT: `u32 kind (0 request, 1 reply) | u32 0 | u64 tick`.
- NAT probe (ports 1 and 2): `u32 RVCID | u8 kind (0 request, 1 reply) | 3 junk bytes | u64 tick`.
  Port 3: the five bytes `Dummy` (to the NAT check server only).
- Keep-alive: empty.

### Clone (`0x2400`)

All messages start `03 | type | u16 frame`. `frame` is the sender's own 60 Hz frame counter
(low 16 bits); it is not synchronised (joiner started at 0, host was at 547). [O]

Every message except data carries a `u32 seq`: one counter per sender, going up over all its
clone messages, with gaps. Replies do not echo it. [O]

| Type | Layout after the 4-byte header | Meaning |
| --- | --- | --- |
| `0x11` | seq, u64 tick | clock request (non-host only) [O] |
| `0x22` | seq, u32 clone clock, u32 requester's RVCID, u64 tick echoed | clock reply [O; the RVCID field was 6 in all 11] |
| `0x31` | seq | participate [O] |
| `0x33` | seq | answer to `0x31` [O] |
| `0x32` | seq | participate end [O] |
| `0x41` | seq, u32 1 | exit ack [O] |
| `0x8n`-`0xcn` | clone header, seq, extras | clone commands |
| `0xd3` | clone header, zlib stream | clone data |

Clone header (8 bytes): `u8 kind | u8 station | u16 0 | u32 clone id`. Kind says which local
object is talking: 1 = receive clone (station `fd`), 2 = send clone (station = owner's index),
3 = atomic clone (station `fd`). [O]

Commands. The high nibble only says which extra fields follow the seq [V layout, G meaning]:

| Type | Extras | Sent by | Meaning |
| --- | --- | --- | --- |
| `0x81` | - | send clone | "I exist". Re-sent (45 ms later, once) until `0x82`. |
| `0x82` | - | receive clone | ack of `0x81` |
| `0xa1` | u32 clock, u8 1 + 3 junk | receive clone or atomic clone | subscribe / join request |
| `0xa2` | u32 clock (same as the `0xa1`), u8 + 3 junk | send clone (u8 = 0) or atomic clone (u8 = 1) | accept |
| `0x91` | u32 clock (same as the `0xa1`) | send clone | seen once: answer to an `0xa1` that came before the send clone existed. The receiver sent a new `0xa1` after the next `0x81`. |
| `0x83` | - | send clone | closing |
| `0x84` | - | receive clone | ack of `0x83` |
| `0xb1` | u32 clock, u32 participants bitmap (3) | atomic clone | lock request |
| `0xc1` | u32 clock (same as the `0xb1`), u8 1 + 3 junk, u32 participants bitmap | atomic clone | lock answer |

The 3 "junk" bytes change between messages with no pattern (`293f90`, `0300fd`, `3b2378`,
`ce5848`...); they look like uninitialised memory.

Pairing one send clone S (station A) with its receive clone on station B:

```
A -> B  0x81 (kind 2, station A, id)          B -> A  0x82 (kind 1, fd, id)
B -> A  0xa1 (kind 1, fd, id, clock)          A -> B  0xa2 (kind 2, station A, id, same clock)
A -> B  0xd3 data ...                         B -> A  0xd3 with acks
```

Atomic clone: each side sends `0xa1` (kind 3) and answers the other's with `0xa2`.

Example, session clones (S = host, R = joiner):

```
2.678 R 31                                    2.697 S 33
2.697 S a1 recv id 3  clock 0x547             2.713 R 91 send/1 id 3 clock 0x547
2.713 R 81 send/1 id 3                        2.761 S 82 recv id 3
2.713 R a1 recv id 2  clock 0x548             2.727 S a2 send/0 id 2 clock 0x548
2.713 R a1 atomic id 0, id 1 clock 0x548      2.727 S a2 atomic id 0, id 1 clock 0x548
2.727 S a1 recv id 3  clock 0x54b             2.743 R a2 send/1 id 3 clock 0x54b
2.727 S d3 data for clones 2, 0, 1 (current values)
```

Data message: after the clone header comes one complete zlib stream (level 1, sync flush, then
the empty final block and Adler-32; `build_clone_data` reproduces all 13,598 byte for byte).
[V] Inside are records `u8 kind | u8 length (whole record) | u16 element id | ...`:

| Record | Layout after the element id | Notes |
| --- | --- | --- |
| `0x10` unreliable | `u16 0, u32 clock, value` | no ack [V layout] |
| `0x20` reliable set | `03, u8 station, u32 dest bitmap?, u32 clock, value` | the u32 was 2 in the host's first sync to the joiner, 3 afterwards [O] |
| `0x20` reliable ack | `05, u8 station, u32 clock` | sent by the receive clone (or the other atomic side); station and clock copied from the set [V layout] |
| `0x20` op 1 / op 4 | `01 00` / `04 00` | seen on clone 1 el 1 and `0xc8` el 1 right after joining: one side sends op 1, the other answers op 4. Probably "send me the value" / "nothing set yet" [G] |
| `0x30` event | `03, u8 station, u32 (0 host, 1 joiner), u32 dest bitmap (3), u32 clock, u64 fffffffffffffff5, value` | [O] |
| `0x30` event ack | `04, u16 index` | [O] |

A reliable value is re-sent every 3 s even when unchanged, and acked each time (this is the
steady `20 1a` / `20 0a` traffic on clones 2 and 3).

### Clone 2 / 3 contents (`2 + station index`)

Element 0, reliable, 12 bytes [O]: `u32 flags | u16 phase | u16 2 | u32 0`.

- First value `flags 0, phase 1`; `flags 2` about 0.4 s after the clones are paired.
- At match decision: `0x02 -> 0x12 -> 0x32 -> 0x72 -> 0xf2` (bits added as loading steps finish
  [G]); back to 0 after the results.
- Phase follows clone 1 el 0. Phases seen: 1 lobby, 5 decided, 6, 7 (loaded), 8 intro, 9 battle,
  10 last minute, 12 results, 13 after results. Each station sets its own; the joiner
  showed phase 13 0.4 s before the host's clone 1 did (phase 8 arrived in the same frame), so
  the host seems to wait for everyone [G].

Element 1, unreliable, 82 bytes, about 7.5 per second [O, not decoded]. Both players (same
gear, different names) sent the same bytes all match:

```
0001 0000 0000 0000 0080 03f2 0066 0000 0003 0000 014c 0001 0006 0001 000b 0004
0004 0001 0002 0007 0005 0004 0004 0001 0004 0006 0009 0004 0004 0000 3100 0000
0000 0000 0000 ffff 0011 0cff ffff ff00 0000 00
```

Looks like weapon, gear and ability ids (u16 list). A bot can replay it.

### Clone 0 and 1 contents [O]

- Clone 0 el 1: u16 countdown, starts at 4545 (`0x11c1`), host writes it every 15 frames.
- Clone 0 el 0: u8, `0 -> 1 -> 5 -> 4` between 28.98 and 29.51.
- Clone 1 el 0: u16 phase (above).
- Clone 1 el 1: `u32 start clock | u32 10800` (set at 35.53: `00001a37 00002a30`).
- Clone 1 el 2: 18 bytes `00000001 0001 ffffffffffffffff 00000000`, set once at 2.727, not decoded.
- Clone 1 el 3, event, 72 bytes, sent once at 29.46 (match info):

```
00000001 000c 0000 0000 0002 0001 0000 1111 ff78 00c9 ab3d 0000 0000 0000 0000
3e008081 3f038384 3efafafb 3f5fdfe0 3ec8c8c9 3dd0d0d2 3f2ea9cc 3ef0072e 3f889f84 00000000
```

  The nine floats are three RGB colours (team inks). The rest is not decoded.
- `0xc8` el 0, event at 35.42: `00000000 00001a37 00000000 6b172848` (start clock and
  probably a random seed).

### Lobby state message (`0x2000` port 1) [O layout, G meaning]

278 bytes, or 289 with an 11-byte tail. Offsets in hex:

```
000  fe 01 10
003  u32  A: 2 (joiner at first), 3 (host always; joiner from 0.90)
007  8 zero bytes
00f  u32  B: joiner 0 -> 2 -> 3; host always 2
013  4 zero bytes
017  u32  join clock: session clock (ms) when this station entered: 29 host, 9199 joiner
01b  5 zero bytes
020  u32  decided: 0, then 1 once the match is decided
024  19 slots of 12 bytes: u32 PID, u32, u32. Used slot: PID, 0, 0. Empty: fffffffd, ffffffff, 0
108  u8   stage: 0, then 0x0b when decided
109  u8   ff, then 00 when decided (rule?)
10a  u8   ff, then 01 when decided
10b  8 bytes ff
113  u8   ff (278 form) or fd (289 form)
114  u8   0
115  u8   0 (278 form) or 8 (289 form)
116  289 form only: 00 00 00 00 00 00 00 02 ff 00 00
```

What happened:

1. Joiner starts with its own view: A = 2, slots `[itself, host]`, 289 form.
2. Host answers with A = 3, slots `[host, joiner]` (ordered by join clock [G]); 289 form for
   the first 0.25 s, then 278.
3. Joiner sets B = 2 after the host's first message, then at 0.90 takes over the host's list
   (A = 3, B = 3, host's slot order) and switches to the 278 form. Its join clock stays its own.
4. Both keep sending every frame for about a second more, then stop.
5. At 28.93 the host sends the 289 form with decided = 1 and the stage bytes, every frame.
   The joiner sends its last state until it has the new one (0.13 s), then echoes decided +
   stage in the 278 form for about 1.1 s. The host stops 5 frames after the first echo.

The 289 form seems to mean "I have a change the others have not confirmed" [G]. The stage id
`0x0b` was not checked against the stage that was played.

## What a bot (non-host station) must do, in order

1. Have from NEX: session key, gathering id, own PID and RVCID, host's station URLs, own
   station URLs with the address and port its UDP socket really listens on.
2. Answer NAT probe requests (reply on port 2, echo the tick). Send two probe requests of its
   own and wait for a reply. Keep answering probes for the whole session.
3. Send `connect_req` (inverse 0, own connection id). Ack the host's inverse `connect_req`, send
   `connect_resp`, ack the host's `connect_resp`. Re-send anything un-acked every 500 ms [G].
4. Send `join_req`. Expect a station ack, then `join_resp` on the connection. Ack it. Take the
   station index from it.
5. From now on: connection packets (own connection id, packet ids from 1, destination bitmap of
   the host), timers in every header.
6. Ack the reliable `update_mesh` (and every one after, each 10 s). Send `connection_report`
   reliably. Ack `relay_route_directions`.
7. Session clock request every 2 s (address packet). Answer RTT requests. Send a keep-alive
   when idle for 100 ms.
8. Clone: answer the host's `participate` with `0x33`. Sync the clone clock with `0x11`
   (the capture did 11 rounds). Send `participate`; expect `0x33`.
9. Pair clones: announce send clone `2 + index` with `0x81`; send `0xa1` for the host's clone 2
   and for atomic clones 0 and 1; answer the host's `0xa1` with `0xa2` (or `0x91` + `0x81` if it
   came early); answer `0x81` with `0x82`.
10. Publish clone `2 + index` el 0 (flags, phase) reliably and el 1 (player info) every 8
    frames. Ack the host's reliable values and events.
11. Lobby state message every frame until it matches the host's; again when the host decides.
12. On phase 5: walk the flags to `0xf2`, follow the phases, pair the battle clones when the
    host does (34.1 s in the capture), lock own three atomic clones, then send player state
    (the other engineers' part).
13. To leave: `0x83` own send clones, `0x32`, reliable `leave_req`, `disconnect_req`.

## Open questions

- **Three or more stations.** Who connects to whom after `update_mesh`, how the lobby slots and
  the participant bitmaps grow, what `connection_report` and the relay table hold. Needs a
  capture with 3+ players (ideally 8).
- **Checks on the receiver.** Does the game check connection id, packet id order, timers, the
  identification token (`0_0_1`), the junk bytes in clone commands?
- **Resend timers and timeouts** for station, reliable mesh and clone commands: no packet was
  lost in the capture.
- **Clone command names and the "count" byte** in `0xa1`/`0xa2`/`0xc1`: read from traffic only.
  `clone_CloneProtocol.cpp` in the RPX would settle it.
- **Lobby message** fields A, B, the 289-byte tail, the two u32 after each PID, and the stage
  and rule ids.
- **Match info event** (clone 1 el 3), **player info** (clone 2/3 el 1), clone 1 el 2: mostly
  undecoded. A bot can replay them, but stage, mode and teams are in there somewhere.
- **Which side picks teams** and where a player's team is stored (not found yet).
- **Public port.** The joiner's public location says port 60849 (its NEX socket as the server
  saw it) while its P2P socket is 62180; the host probed 62180. The local redirect through
  127.0.0.1 hides which address a real host would use.
- **Host migration** (the joiner becoming host when the human host leaves) is not covered.
