# Bots in sessions with three or more stations, and several bots in one process

Splatoon 2.12.1 (v288). Worked out live on 2026-12-07 with two game copies in Cemu ("copy 1",
"copy 2") and one or two bots, all on one Mac. Code: `peer.py` and `bot.py` next to this file.
Every fact below was seen in the UDP logs of the game copies (`tools/pia/udplog.c`) or in the
bot's own packet trace, decoded with `tools/pia/pia.py`. Screenshots were not possible (the
screen was locked), so the proof is packets and the bot's log.

The logs named here are in `tools/pia/captures/2026-12-07-multi/` (not in git, like the other
captures): `<run>p1.log.gz` and `<run>p2.log.gz` are the two game copies' UDP logs, `<run>bot.log`
the bot's log, `<run>.key` the session key. Decode with
`gunzip -k m13p2.log.gz; python3 tools/pia/pia.py m13p2.log --key m13.key --all`.

## Short answers

- **Three stations, bot joins last** (copy 1 hosts, copy 2 joins, bot joins): works. Full Turf
  War, results agree on all three, bot leaves cleanly. Run m8.
- **Three stations, bot joins second** (copy 1 hosts, bot joins, copy 2 joins and connects to the
  bot): works since the event mask fix. Run m13. Before the fix copy 2 hung after the battle
  (runs m9, m12).
- **Four stations** (copy 1 hosts, two bots join, copy 2 joins last and connects to both bots):
  works. Run m14.
- **Two bots in one process, one UDP socket each**: works. Copy 1 hosts, both bots join, link to
  each other, play a full match and leave. Run m11.
- **Two bots on ONE UDP socket: does not work.** The game refuses a second station at an
  address:port it already has a station for. Run m10. See "Shared socket".
- **Two stations** (host and one bot): still works. Run m15 with the final code (join, clone
  protocol, clean leave); the full two-station match path is the same code every bot above uses
  toward the host.

## How a joiner connects to a station that is not the host

The joiner starts every connection. It never does a mesh join with a non-host station. In order:

1. The host's `update_mesh` (or the `join_resp` for a joiner) lists every station. The joiner
   connects to the ones that were already there; an existing station waits for the newcomer.
2. NAT traversal goes through NEX first. The joiner calls
   `NATTraversal::RequestProbeInitiationExt(targets, own URL)` with one target URL per existing
   station; the server routes by the `RVCID` in each target URL. Each existing station gets the
   NEX notification `InitiateProbe(joiner URL)` and sends Pia NAT `probe_req` to the joiner.
   The joiner answers, and about 0.25 s later probes back. **Without this nothing happens:**
   neither side sends a packet, and a real joiner gives up after 50 s and leaves.
   Existing real stations also ask for probes toward the newcomer (`probeinit=0`).
3. Joiner: `connect_req inverse=0`. Existing station: `ack`, then its own `connect_req inverse=1`
   with its own connection id for this link. Joiner: `connect_resp`. Existing: `connect_resp`.
   Every station uses a different connection id on each of its links.
4. Both report to the host with a reliable `connection_report` (mesh type 0x80), 26 bytes:
   `80 00 | own index | number of stations connected | u32 mesh counter | u32 1 | 32 00 00 00 |
   one byte per station index, 1 = connected`. Station 1 of 3: 
   `8000010200000002000000013200000001000100000000000000`. The host builds
   `relay_route_directions` from these. A report that leaves a station out makes the other real
   station stop sending to the bot directly.
5. Clone protocol on the new link. The existing station sends `participate` (0x31) at once. The
   joiner first sends clone `clock_req` (0x11) to **every** station, 11 rounds 0.2 s apart, and
   each must answer with 0x22 (`seq, u32 clone clock, u32 requester's RVCID, u64 tick`); then it
   sends its own 0x31. Once both 0x31 have crossed, the two stations subscribe to each other's
   clones on that link exactly as with the host: 0x81 for own send clones, 0xa1 for the other's
   clone `2 + index`, atomic clones 0 and 1, and in battle 0xc8, 0xc9+i, 0xd1+i and 0xe9-0x108.
   A real joiner also sends `init_req` for element 1 of clones 1 and 0xc8 to every station.
6. Lobby messages (unreliable, port 1) and rtt go to every station, not just the host.

## Things that must be right with more than two stations

- **Event mask.** The 8 bytes after an event's clock hold two bits per station index: `01` for
  every station in the mesh, `11` for the rest. Two stations: `...f5`. Three: `...d5`. The bot
  used to send `...f5` always. A real station 2 then acknowledged the bot's events but did not act
  on them, never saw the bot's "painting is over" event, sent no result, and left 30 s after the
  battle (runs m9, m12; the host waited for it too). With the bot as station 2 the wrong bits
  were its own, which is why m8 worked.
- **Station count in the lobby clone.** Clone `2 + index` element 0 is
  `u32 flags | u16 phase | u16 number of stations | u32 0`. With the count stuck at 2 the host's
  start-match button did nothing. When the mesh changes real stations set flags 2 -> 0 -> 2.
- **Lobby message.** The host's `list_version` is a bitmap of stations (7 for three); a station
  echoes the list with `seen_version` equal to it, to every link.
- **Teams.** The match info event (clone 1 element 3) has the stage id as u16 at offset 4 and a
  teams bitmap as u16 at offset 12: bit i set = station i is on respawn Team 1. Checked in m8
  (0x3), m9 (0x1), m11 (0x6), m12 (0x3) against where each station first appeared.
- **`exit_ack` (0x41) value.** A bitmap of the stations still taking part after the leaver is
  out: host to station 2 of 3 = 3, then to station 1 = 1; to station 1 of 3 leaving first = 5.
  A real station repeats its 0x32 until it gets this value (it repeated 8 times at the bot,
  which answered with the leaver's index, in m12). Copy 2 as station 3 of 4 answered the two bots
  with 13 and then 9 in m14, which fits. The bot's own answer is fixed but has not been run
  against a real leaver since.
- **A leaving real station** sends a reliable `leave_req` to the host and then `disconnect_req`
  to every station. The bot now answers `disconnect_resp` even when `update_mesh` has already
  removed that station.
- **Battle end.** Real consoles end at start clock + 21600 + about 5 clone clock units (1v1
  capture); under emulator load up to +95. The bot ends at +0. That is fine.
- **Lobby timeout.** About 100 s after the last join with no match start, stations leave.
- **Do not run two bot processes with the same account at once.** The old one's `leave_req`
  removes the new one (same station slot).

## Shared socket

Design tested: several bots in one process on one UDP socket, told apart by HMAC key (session),
then by (source address, sender's connection id) and for handshake packets by link state
(`Hub` in `peer.py`, `bot.py --bots N --ports 1`).

**Result: the game does not accept it.** Run m10 (`m10p1.log`, host's view; times in seconds):

```
 0.050 R connect_req conn_id=171 inverse=0   from 192.168.0.132:63457 rvcid=43   (bot 0)
 0.080 S connect_req conn_id=101 inverse=1 ...   normal handshake, bot 0 becomes station 1
 3.809 R nat probe_req rvcid=44               same address:port                  (bot 1)
 3.819 S nat probe_reply
 3.859 R connect_req conn_id=247 inverse=0   from 192.168.0.132:63457 rvcid=44
 3.869 S station ack 0xf2df435e
        ... the host never sends its own connect_req. Bot 1 gives up after 10 s.
10.190 S mesh reliable seq=0xfffff831 update_mesh stations=2   repeated 2643 times until the end,
        although station 1 acknowledges each one (reliable-ack next=0xfffff832)
```

The host acknowledges the second station's `connect_req` and then treats it as noise: it looks
the sender up by address:port, finds station 1 already connected there, and does not start a
second handshake. The RVCID and connection id in the packet do not make it a different station.
Six seconds later the host's reliable mesh channel also goes wrong (it resends one `update_mesh`
every other frame for the rest of the session and bot 0's leave gets no answers), so a second
station on the same address:port does not just fail, it damages the session.

Nothing the bot sends can change which address the game sees, so there is no bot-side fix.

**Minimum fallback: one UDP port per bot in the same session.** That is the default now
(`--bots N` opens N sockets in one process; `--pia-port P` uses P, P+1, ...). Run m11 proves it:
two bots, one process, ports 61572 and 56093, a full match with the host, bot-to-bot link included.
The limit is per session, because a console is only ever in one session and only compares
addresses of the stations it knows. So a pool of 7 ports (a full lobby of bots next to one
person) is enough for any number of matches at once, with bots of different sessions sharing a
port: the `Hub` already tells sessions apart by session key. Sharing a port **across** sessions
is how the code is written but has not been run live (it needs two hosts).

## What is not done or not tested

- More than four stations, and more than one real joiner connecting to a bot.
- Two real stations connecting to each other were never both captured from a bot's point of
  view; the non-host rules above come from copy 2's log against the bot and against copy 1.
- A real station leaving in the middle of a battle while a bot stays.
- Bots sharing a port across two sessions (see above).
- A bot as host.
- Two bots on the same team used to start on exactly the same spot (m11, m14). `bot.py` now moves
  each team mate 10 units sideways by its rank in the team. Run d7 (NOTES-damage.md): bots at
  (580, 154, 460) and (580, 154, 470), full match. How the game spreads real players was not looked at.

## Runs

| run | setup | outcome |
| --- | --- | --- |
| m8 | copy 1 host, copy 2 station 1, bot station 2 | full match, all clean |
| m9, m12 | copy 1 host, bot station 1, copy 2 station 2 | match ran; copy 2 hung after it (event mask) |
| m10 | copy 1 host, two bots on one socket | second bot refused; host's mesh channel breaks |
| m11 | copy 1 host, two bots, own ports, one process | full match, all clean |
| m13 | as m9 with the event mask fix | full match, all clean; copy 2 sent its result |
| m14 | copy 1 host, bots stations 1 and 2, copy 2 station 3 | full match, all clean |
| m15 | copy 1 host, one bot, lobby only | join and clean leave |

Lines from the logs:

- m13, `m13bot.log`: `[21:31:05] event on clone 0xcb element 0: 00002f710001b5f000010b56` (copy 2's
  result; in m12 it never came), `[21:31:35] left: clones closed True, exit ack True, leave
  response True, disconnect response True`. Both copies: `HMAC-MD5 check: 25167 ok, 0 bad` and
  `26004 ok, 0 bad`; clones 2, 3, 4 reach phase 13; first `leave_req` is the bot's at 255 s.
- m14, `m14bot.log`: `[21:33:08] [bot 0] connected to station 3 (rvcid 55) 'Player2'`, same for
  bot 1; `[21:36:44] event on clone 0xcc element 0: 00006f9800010ef7000225c1` (copy 2);
  host result `00009a1a00010ef5000225c1`. Copies: `41298 ok, 0 bad`, `39649 ok, 0 bad`; clones
  2 to 5 reach phase 13.
- m11, `m11bot.log`: `[21:10:17] [bot 0] connected to station 2 (rvcid 47) 'Bot2'`,
  `[21:13:47] sent result event 000216ae00008284000216ae`, both bots `left: ... True` four times.
  Host: `25453 ok, 0 bad`.
- m8, `m8bot.log`: `[20:57:04] battle over: sent 2775 states, 1633 bullets, 1454 paint events, 0
  unacknowledged`; all three result events end `000207db 0000955e`.

The teams' totals in a real station's result can differ by a point or two from the host's
(m13: `...10b56` against `...10b55`); each console counts for itself. The bot repeats the host's.

Evidence to look for in a decoded host or copy log: `HMAC-MD5 check: N ok, 0 bad`; the lobby
clone phases `0x20 el0 set ... 000000f2 00XX 0003` going 1, 5, 6, 7, 8, 9, 10, 12, 13 for clones
2, 3 and 4; three result events (clones 0xc9, 0xca, 0xcb element 0) whose last two u32 agree; no
`leave_req` or `disconnect_req` before the bot's own.

## How to rerun

```
cd tools/bot
python -u bot.py --manifest <launcher manifest URL> --wua <Splatoon.wua> \
    --update "<titles dir>/0005000e10176900" --matches 1 --trace /tmp/bot.trace
```

- `--bots 2`: two bots in this process (accounts `--bot`, `--bot + 1` from `.bot-accounts.json`),
  joining `--stagger` seconds apart (default 4), each on its own port. Traces go to
  `<trace>`, `<trace>.1`.
- `--bots 2 --ports 1`: the shared-socket experiment.
- Start the game copy that hosts first and let it sit in the Regular Battle lobby; the bots find
  it through matchmaking. With fewer than eight players the host starts the match with the
  button combination the launcher's build allows (L + R + down, then +).
- Start the match within about 100 s of the last join.
