# Live bot: first runs against a real copy of the game

Date: 2026-12-07. Game: Splatoon v2.12.1 in the Cemu fork on this Mac, signed in
as a normal player ("Guest"), hosting a Regular Battle session on the Inkwell
servers. Bot: `tools/bot/bot.py` (uses `peer.py`, `nexjoin.py`, `brain.py`,
`stage.py`, `nav.py` and `tools/pia/`), CPU only, same Mac, talking to the game
over the LAN address.

Scratchpad for evidence: `/private/tmp/claude-501/s/182457701107/scratchpad/live/`
(logs `bot1.log` .. `bot5.log`, packet traces `botN.trace` readable by
`tools/pia/pia.py`, screenshots `r4_*.png`, `r5_*.png`). The scratchpad is
temporary; copy anything worth keeping.

## How to run

    python tools/bot/bot.py --manifest <manifest url> \
        --wua Splatoon.wua --update <update title folder> --matches 1

It signs in with an account from `tools/bot/.bot-accounts.json`, joins a
Regular Battle session through matchmaking (or `--gid N`), connects to the
host, plays `--matches` battles and leaves. If matchmaking makes the bot the
host (nobody was searching) it ends participation and exits with code 3; the
bot can only join, not host. Other options: `--no-shoot`, `--immortal`
(ignore damage), `--hunt` (always walk at the nearest enemy), `--status file` (the bot's view of
the battle as JSON, for test scripts), `--seed`, `--trace file`, `--seconds N`, `--lan-address`, `--host-address`.

## What works (seen live)

1. NEX: sign in, Register, AutoMatchmake into the player's session, NAT report,
   station URLs, probe request, EndParticipation on leaving.
2. Pia connection as a joining station: NAT probe, station connect (v5), mesh
   join as station 1, update_mesh, session clock, RTT, keep-alive, reliable
   layer. No communications error on the game in any run that reached a battle
   through the bot (runs 3, 4, 5).
3. Clone protocol: clock sync, participate, clone subscription both ways, the
   lobby clone (2 + station) and player info, battle clones (0xc9 + station,
   0xd1 + station), atomic lock, events with acknowledgement and resend.
4. Lobby: the game's "Waiting for players..." list shows Guest and Bot.
   Screenshot: `evidence-lobby.png`.
5. Battle: the 3 minute battle runs to the end with the bot present, phases
   5, 6, 7, 8, 9, 10, 12, 13 followed from the host. Screenshots `r4_044.png`,
   `r4_062.png`, `r4_118.png`.
6. The bot's paint appears on the map and counts in the result.
   Run 4 (Urchin Underpass / Fld_Pivot00): results screen 11.2% (242p) for the
   player's team against 2.0% (44p) for the bot's team; `evidence-r4_229.png`,
   `evidence-r4_235.png`. The bot had walked onto a roof that cannot be painted.
   Run 5, after restricting it to paintable floor: the host's own result event
   gives team 0 (bot) 110995 and team 1 (player) 44513 raw units, about 524p
   against 210p, so the bot won the paint count. No screenshot of the run 5
   results: the Mac's display went to sleep or locked 31 s into the capture
   (see "Blocked").
7. Leaving: clone close, exit, mesh leave and disconnect are all acknowledged,
   then NEX EndParticipation; the game goes back to its menu with no error.

Run 5 log (trimmed):

    [20:12:51] JOINED Regular Battle session 20 (host pid 1410292074, 2 players)
    [20:12:51] NAT probe answered by 192.168.0.132:60363
    [20:12:51] host connect response: result 0, name 'Guest', gid 20
    [20:12:51] joined the mesh: station 1 of 2, host is station 0
    [20:12:54] clone protocol: participating (clone clock 1399)
    [20:13:01] match info: stage id 12 = Fld_Pivot00
    [20:13:06] host data-file hash 7aaf4cd4: sending the same
    [20:13:07] battle starts at clone clock 4470 (now 2977), 10800 frames
    [20:13:25] host spawn (544, 151, 464) is team 1 of Fld_Pivot00; bot spawns at (-580, 154, -460), team 0
    [20:16:19] battle time is up at clock 26071
    [20:16:20] host result event: 0000700b0001b1930000ade1
    [20:16:20] sent result event 0001b1930001b1930000ade1 (host: own 28683, team 0 110995, team 1 44513; bot team 0)
    [20:16:23] battle over: sent 2723 states, 1604 bullets, 1842 paint events, 0 unacknowledged; host sent 1282 bullets, 1947 paint; bot died 0 times
    [20:16:47] match 1 over
    [20:16:50] left: clones closed True, exit ack True, leave response True, disconnect response True

Runs:

| run | session | stage | outcome |
|-----|---------|-------|---------|
| 1 | - | lobby only | 40 s in the lobby, clean leave |
| 2 | 17 | SeaPlant | battle ran 70 s, then the player was kicked for not inking (my input script never refilled ink; not the bot) |
| 3 | 18 | SeaPlant | full battle, results exchanged, clean leave |
| 4 | 19 | Pivot | full battle with screenshots; bot 2.0% |
| 5 | 20 | Pivot | full battle; bot team 110995 against 44513 raw; no results screenshot |

## Protocol findings from the live runs

- The host's 0x31 (participate) can arrive in the same packet as join_resp, so
  messages must be built when sent, not when queued (station index).
- The game resends an event about every 2 frames until it is acknowledged; the
  bot resends after 50 ms.
- Exit acknowledgement (0x41) carries the leaving station's index.
- Mesh message 0x49 is sent by the host when it leaves (host migration). The
  bot does not support migration and closes.
- Match info event (clone 1 element 3): u16 at offset 4 is the MapInfo stage Id
  (2 = SeaPlant, 12 = Pivot). The bot uses this. The stage byte in the lobby
  message was 0x05 for SeaPlant and both 0x0b and 0x0c were seen for Pivot, so
  that byte is not understood.
- Result event (clone 0xc9 + station element): three u32, [own points, team 0
  paint, team 1 paint], about 211.7 raw units per "p". The bot cannot count
  paint, so it waits for the host's event and sends [its team's total, team 0,
  team 1]. In run 5 the host's own points (28683) were below its team's total
  (44513) in a 1 against 1; not explained.
- Teams are assigned by the host per match. The bot takes the team the host is
  not on, read from the host's spawn position; paint event `team` is the
  respawn Team index.
- Collision flag 0x40 marks floor that can be painted. `SafeGrid` in bot.py
  keeps the walker on those cells (plus 45 units around the spawn).
- Time-up needs a type 10 paint event with object 254, scale 1.0.
- A player who does not ink for about 55 to 60 s is removed by the game.
- Data-file hash (element 9): the bot copies the host's value and sends nothing
  until it has seen one.

## What does not work or is untested

- Only two stations. `peer.py` talks to the host only; with three or more
  stations it would need a station connection and clone subscription per peer.
- Host migration: if the host leaves, the bot leaves.
- The bot cannot host.
- Damage, deaths and respawns work both ways since runs d1 to d7 (later the same
  day): see NOTES-damage.md, "Verified live". Not seen on screen.
- Scoreboard points for the bot: run 4 showed 239p for the bot because it echoed
  the host's own value; the fix (send the bot team's total) ran in run 5 but
  the scoreboard was not seen.
- Player info (gear, weapon, level 50) is a replayed 84 byte record from a
  capture with the name replaced.
- All tests were on one LAN. The bot reports NAT type from the command line and
  its public address is whatever NEX saw; joining a player across the internet
  from a server is untested.
- No packet loss was exercised beyond loopback and LAN.
- Movement is the Walker and Tactics from brain.py: walking, an ink tank, sitting
  in its own ink to refill. No swimming along ink, no jumping or climbing, no
  specials, no sub weapon.

## Blocked

- Results screenshots for run 5: every capture after 20:13:25 failed ("could
  not create image from window") and a full-screen capture is black. The Mac's
  display is asleep or locked. Someone at the Mac needs to wake or unlock it for
  another screenshot run; I did not try to get around it.

## Next steps

1. Rerun once with the screen awake to capture the results screen and scoreboard
   with the paintable-floor fix (expect the bot's team ahead, and the bot's own
   points equal to its team total).
2. Three stations: a second real client or a second bot in the same session;
   add per-peer station connect and clone subscription to `peer.py`.
3. Damage: done (NOTES-damage.md). Left: look at it on screen, and capture two
   real players splatting each other.
4. Host migration (mesh 0x49) or at least a clean rejoin.
5. Generate player info instead of replaying it; pick gear and weapon.
6. Run from the pod: public address, NAT type and timing over the internet.

## State left behind

The game copy, the DSU input server, the screenshot and input scripts and the
bot are all stopped. Nothing was committed. New files: `tools/bot/peer.py`,
`tools/bot/bot.py`, this file. No existing file was changed; `events.py` still
round-trips its 14,466 records.
