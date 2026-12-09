# Bots on the server: the bot service

Written 2026-12-08. How CPU players are run by the Inkwell server itself, so that a
player who finds nobody to play with gets a match. Operator's view: `server/pod/README.md`,
"Bots". What bots can do in a match: `NOTES-live.md`, `NOTES-multi.md`, `NOTES-damage.md`.

## The pieces

| File | What |
| --- | --- |
| `daemon.py` | The service. One asyncio process under supervisord (`[program:bots]`). `Planner` decides which sessions get bots, `Service` runs them. |
| `bot.py` | `play(options, app, hub, port, stop)` is one bot from sign-in to leaving; the command line and the service both use it. `StageStore` holds stage data for all bots of a process. |
| `stagefile.py`, `extract_stages.py` | The stage data file and how it is made from the game. |
| `peer.py`, `nexjoin.py`, `tools/pia/` | Pia and NEX, as before. |
| `test_server.py` | Offline tests (planner, stage file, configuration, the SQL). |
| `requirements.txt` | What the image installs for the bots. |

In the image: `/opt/inkwell/bots/bot`, `/opt/inkwell/bots/pia`, Python packages in `/opt/bots`.
On the volume: `/data/bots/enabled` (the switch), `accounts.json`, `stages.bin`.

## Decisions

- **Bots run on the server**, where players cannot change them. **The player always hosts.**
  A bot only joins by session id (`JoinMatchmakeSession`); it never matchmakes, so it can never
  be made host by the server at join time.
- **Which sessions.** Every `INKWELL_BOT_POLL` (2 s) the service reads the registered matchmake
  sessions from the Splatoon server's Postgres (`matchmaking.gatherings` joined with
  `matchmaking.matchmake_sessions`; the participants are the `participants` array of pids on the
  gathering). A session gets bots when all of this holds:
  - it is a Regular Battle as consoles create it: game mode 0, matchmake system type 1, six
    attributes with 0 at positions 0, 2, 3 and 5 (what the server's own search compares), no
    password;
  - participation is open (the host has not started the match);
  - the host is a real player, and no bot account is listed that this process does not run;
  - the set of real players in it has not changed for `INKWELL_BOT_FILL_DELAY` seconds (20).
    The clock is the service's own, from when it first saw that set of players.

  It then sends `INKWELL_BOT_FILL_TO` (4, at most 8) minus the number of players there. A bot
  that drops out is replaced while only the players from the first fill are there. As soon as a
  real player joins after the bots, that session gets no further bots (the bots in it stay).
- **Leaving.** Bots stay as long as the host keeps the session. They leave when the row is gone,
  when the host pid changes or is no longer a participant (the service sees it in the table; the
  bot also hears NEX notifications 110000, 4000 and 109000, and Pia tells it when the host leaves).
  A session whose host changed while bots were in it gets no bots again: `peer.py` cannot follow a
  host migration.
- **Limits.** `INKWELL_BOT_MAX` (30) bots at once over all sessions, one account each. Three
  bots failing in one session (never connected, or dropped) and that session is left alone.
  A bot that is not connected 75 s after it started is stopped.
- **The switch.** `INKWELL_BOTS=1|0` on the container decides; unset, the file `/data/bots/enabled`
  does (`admin.sh bots on|off`). The service always runs and looks every poll. Off stops new bots
  only; bots in a session stay until it ends. `admin.sh bots status` prints
  `/run/inkwell-bots.json`, which the service rewrites every poll.
- **Ports.** Two stations of one session cannot share an address:port (NOTES-multi.md), so
  each bot in a session has its own UDP port, and seven ports (7000 to 7006, a full lobby next to
  one player) serve every session: bots of different sessions share a socket and `peer.Hub` tells
  their packets apart by the session key (HMAC). A new bot takes the least used port its session
  does not use yet.
- **Addresses.** Inside the container NEX sees the bots at 127.0.0.1, and RunPod maps each
  private port to some public port. So a bot does not use what NEX saw: it tells NEX
  (`ReplaceURL`, `RequestProbeInitiationExt`) and Pia (its public station location)
  `PUBLIC_IP:<public port of its socket>`. The mapping is in `/run/inkwell-bot-ports`
  (`private public` per line), written by `entrypoint.sh` from RunPod's API and rewritten by
  `ports-watch.sh` when it changes; the service re-reads the file when its time stamp changes.
  Outside RunPod the mapping is 1:1 and the address is `INKWELL_PUBLIC_IP`. The private station
  location is the container's own address and the private port; that is what two bots of one
  session reach each other on.
- **The bots talk to the servers inside the container**: account server through nginx at
  `127.0.0.1:80` with the host name as `Host` header (as the game proxy does), NEX at
  `127.0.0.1:6006`, and the secure server at `127.0.0.1:6007` instead of the public address in the
  login answer (`nexjoin.secure_server_at`). Nothing depends on the pod reaching its own public
  address.
- **Not on the players' network** (`remote_only`): a bot never sends to a station's private
  (LAN) address unless that station has the bot's own public address, which means another bot.
- **Who sends first.** A bot waits up to 2 s for the host's NAT probe before probing the host
  (`probe_wait`): the host probes as soon as NEX passes it the bot's address, and a packet coming
  in through the published port fixes the address the bot's answers leave from. If the bot sent
  first, the pod's NAT could pick another source port and the player's router would drop it.
  This is a precaution, not something seen: see "Not tested".
- **Where the host really is.** A player's public station URL is the address NEX saw, and that
  is the game's NEX socket. Its Pia socket is another local port, so behind a router that keeps
  port numbers the URL's port is not the one Pia answers on (pod run p1: URL
  `75.26.147.105:65363`, the game's Pia socket and its probes on port 56528). The game's own
  station list repeats the URL. So the only place the right address shows is the source of the
  NAT probe the host sends after `RequestProbeInitiationExt`: `peer.on_nat` adds the source
  address of a station's probe request to that station's addresses and probes it there. A bot
  that only tried the URLs never got an answer (`peer closed: no answer to NAT probes`).
- **A player who joins after the bots.** NEX tells each bot (`InitiateProbe`, `probeinit=1`)
  that the newcomer wants its probes, with the newcomer's URLs; like the host's, they are its NEX
  socket, so the bot's probes go nowhere. The newcomer itself probes a station only once NEX tells
  it to, which is what a console does in return for `probeinit=1`. So a bot answers each
  `InitiateProbe` for a station that joins after it with `RequestProbeInitiationExt` (its own public
  URL as the one to probe, `NatTraversal.probe_us`, up to three times 3 s apart). The newcomer's
  probe then arrives from its real Pia socket; `peer.on_nat` probes it there (`Link.reprobe`, a
  few more tries 0.5 s apart). Without this the player sat in the lobby connected to the host only
  and after 50 s got **error 118-0502** (live runs c1 and h1, LAN control k0).
- **When the host is gone** (mesh 0x49 or its leave request, it disconnects the bot, nothing heard
  for 10 s, or a real player sends mesh 0x4a, which a console sends to every station about 4 s
  after it lost the host) a bot cannot become host, so it leaves at once and properly
  (`Peer.host_lost`): clone exit and station disconnect to every other station, no mesh leave
  request. Before, it went quiet and the other players waited for it.
- **Accounts.** At its first start with the switch on, the service signs up `INKWELL_BOT_MAX`
  accounts through the account server's normal sign-up (`POST /v1/register`, as `nexjoin.py`
  does): user name `bot-<8 hex>`, a generated password, mail `<name>@bots.invalid`. When sign-up
  is invite-only it runs `/opt/inkwell/admin.sh invite 1 bot` for a code. They are kept in
  `/data/bots/accounts.json` (mode 600) with the player name each one shows. The service reads no
  other account's data. An account is not reused for 40 s after its bot left (the server keeps a
  pid's old connection for a while, NOTES-nex.md).
- **Player names** come from `INKWELL_BOT_NAMES` or a built-in list (Inky, Blot, Splotch, ...),
  one per account; two bots in one session get different names where possible.
- **Stage data.** Bots need each stage's collision and respawn points. `extract_stages.py`
  reads them from the game (.wua and update) and writes one file with only that: per stage the
  collision triangles (corners, the normal's y, the flags) and the respawn points; 16 stages, about
  2 MB. It is game data: it lives on the volume (`/data/bots/stages.bin`), never in the image or
  the repository (`.gitignore` has the names). Stages are loaded from it when first played (about
  a second) and shared by all bots. Without the file the service idles and says so. The stage is
  only known once the host's game has picked it; if there is no data for it the bots leave that
  session and it gets no bots again (this is logged).
- **Logs.** Lines start with `[bots]`. Per-shot and per-packet lines of each bot are left out
  unless `INKWELL_BOT_VERBOSE=1`.

## Running it somewhere else

`INKWELL_BOT_OUTSIDE=<game proxy URL>` makes the service sign in the way a player's game does
(through the proxy, to the public NEX address) and treat players as being on its own network.
With `INKWELL_BOT_DIR`, `INKWELL_BOT_PORT_MAP`, `PUBLIC_IP` and `PN_SPLATOON_POSTGRES_URI` set by
hand it then runs on any machine that can reach the database. `python daemon.py --check` prints
the configuration.

The command line bot can use the stage file as well: `bot.py --stages bots-stages.bin` instead
of `--wua` and `--update`; `--public-address ip[:port]` sets what it tells the others.

## Tested (2026-12-08)

- `python test_server.py`: 29 tests. The planner's rules above, one by one; the stage file
  round trip; the walk grid shared by two bots; the configuration switch and port map; a player
  joining after the bots; a lost host; two sessions on one port. With
  `INKWELL_TEST_STAGES` the real file: all 16 stages, both teams' respawn points. With
  `INKWELL_TEST_DB` (Postgres 16 in Docker) the real query against the server's table
  definitions, and that the connection is read only.
- The image builds (`docker buildx`, linux/amd64) and holds the bot code and packages, no stage
  data and no accounts. `test_server.py` passes inside it.
- The image run locally (`INKWELL_PUBLIC_IP=127.0.0.1`, no RunPod): every program comes up as
  before; `bots` idles with "switched off"; `admin.sh bots on|off|status` work; the stage file is
  picked up when copied in; with invite-only sign-up on, the service made its four accounts with
  invite codes of its own. A NEX-only stand-in for a player (`nexjoin.py`, run inside the
  container) created a Regular Battle session: after the delay the service sent three bots, 4 s
  apart, on ports 7000, 7001 and 7002; each signed in through nginx, logged in to NEX at
  127.0.0.1, joined by id, replaced its URL, and the stand-in received `InitiateProbe` with
  `address=127.0.0.1;port=7000` and so on (the advertised address, not the NEX socket's). The
  stand-in has no Pia, so each bot gave up after 20 s ("no answer to NAT probes"), left the
  session, was replaced once, and after three failures the session was left alone.
- Live, on the LAN, command line (run s1): game copy 1 hosted on the live server (session 42,
  Fld_SeaPlant00) and `bot.py --stages bots-stages.bin --bots 2 --matches 1` joined, with no
  game files given to the bots. Stage loaded from the file, both bots walked, painted and
  fought the whole match (bot 0 splatted others 7 times and died once, bot 1 died 4 times),
  results exchanged, `0 unacknowledged`, both left with all four answers `True`. This is the
  refactored `play()` and the shared stage store; the service's own options (`remote_only`,
  `probe_wait`, `follow_host`) were off.

- From the pod, first run (p1, evidence in `tools/pia/captures/2026-12-08-server/`): game copy 1
  behind a home router hosted session 43. The service saw it, waited 20 s and sent three bots on
  7000 to 7002, advertised as `203.57.40.23:11006` to `11008` (RunPod's mapping, read correctly).
  The game probed each bot there and the bots' answers came back in 30 ms from the same ports, so
  the published ports work both ways. No bot connected: each probed the host's URL address
  (the NEX socket's port, see "Where the host really is") and stopped after 20 s; two
  replacements, then `3 bots failed there` and the session was left alone. The game stayed in its
  lobby unharmed.
- The fix (`peer.on_nat`), from the command line on the LAN (run v1): three bots with
  `--remote-only --public-address <LAN address>`, which gives them the service's `remote_only`
  and `probe_wait` and only the host's wrong public URL to go on. Each found the host from its
  probe, joined (four stations, three bots joining 4 s apart in one process), played a full
  match on Fld_SeaPlant00 and left with all four answers `True`; the game's log has
  `HMAC-MD5 check: 46180 ok, 0 bad`.
- From the pod with the fix, second run (p2, `pod2-service.log`, `pod2p1.log.gz` and `pod2-*.png`
  in the same directory): game copy 1 behind the home router hosted session 44 and waited alone.
  After 20 s the service sent three bots (7000 to 7002, public `203.57.40.23:10324` to `10326`).
  The host's URL was `75.26.147.105:53529`; each bot logged `found station ? (rvcid 1, host) at
  75.26.147.105:65031: its NAT probe came from there` and was in the mesh within a second, the
  three of them 4 s apart; the game's lobby listed Guest, Krill, Inky, Nori. Two full matches on
  Fld_SeaPlant00 in the same session, no communication error: all three bots `0 unacknowledged`
  both times, splats and deaths both ways (match 1: Inky splatted others 7 times and died 3
  times), the results screen showed all four players. After match 1 the host answered "Battle
  again?" with yes and the bots were back in the lobby with it (`phase 1`); after match 2 it
  answered no and all three bots left within the same second (`peer closed: host left`), status
  `0 bot(s) playing, 0 session(s)`. The game's UDP log: 36 probes to the bots, 36 replies, 30 ms.
- A bug that run showed, fixed after it (not yet on the pod): `Walker.go_to` was given an ink
  patch `(x, y, z, radius)` by `Tactics.refill` and raised `ValueError: both points must have the
  same number of dimensions` when the patch was not on a cell the bot can reach (three times in
  match 2; the bot carried on). `go_to` now takes the first three values; `test_server.py` has
  the case.

- Safety checks (2026-12-08, evidence in `tools/pia/captures/2026-12-08-safety/`, game copies 1
  and 2 on one home connection, live server):
  - **A player joining a lobby the bots filled** (check 1). Deployed code, live (c1): the server
    put copy 2 into the session, copy 2 connected to the host only, never sent a packet to a bot,
    left after 50 s with error 118-0502; the bots and the host carried on. Same on the LAN with the
    committed code (k0, the control). With the late-joiner fix on the LAN (f1, f3): copy 2 connected
    to all three bots within 0.7 s of joining and the four played a full match: both copies'
    logs `HMAC-MD5 check: ... 0 bad`, all bots `0 unacknowledged`, all left with four `True`.
  - **The host's game dies mid-battle** (check 2; f2, f3 on the LAN, `kill -9` of copy 1): copy 2
    sends mesh 0x4a to each bot from 4 s on (twice a second); the bots, which do not answer it,
    closed after 10 s without a word, and copy 2 showed "The connection has been lost." Fix above
    (`host_lost`), not yet tried against the game; whether copy 2 can then carry on alone is not
    known.
  - **Two sessions at once** (check 3): not reached with two copies. The server puts every
    searcher into the first open session with room; the start-now combination does not call
    `CloseParticipation`, so a session stays open during its battle (h1: copy 2 joined a session
    mid-battle and, deployed code, got 118-0502); two copies searching at once land together
    (h2: 2 players + 2 bots, full match, clean). With two sessions of three bots each the ports
    would not even be shared (least used port: 7000-7002, 7003-7005); sharing starts with the
    eighth bot. `test_server.py` has the hub's part (packets go to the bot whose session key signs
    them).
  - **Other modes** (check 4): Ranked Battle's session (game mode 1, attributes
    `[0, 1001, 0, 0, 395315092, 0]`) got no bots with the switch on; Squad and Private Battle make
    no session without friends.
  - **Cost** (check 5): the service (pid 504) used 3.2-4.1 % of one EPYC 9355 core with three
    bots in a battle (CPU ticks over 25-67 s windows), 0 when idle; RSS 105 MB with three bots,
    108 MB idle after (stage data and walk grids stay loaded). About 1.3 % of a core per bot; no
    measurable memory per bot.
  - **The lobby countdown with 1 player + 3 bots** (k3, deployed code, no start-now combination):
    at 0 the host calls `CloseParticipation`, says "Returning to the lobby because not enough
    players joined the battle" and leaves; every earlier match was started with the start-now
    combination. Not understood: a minimum of real players, a minimum of 8, or something the bots
    do not send. See "Not tested".

## Not tested

- What source port a bot's packets leave the pod with when the bot sends first (see "Who sends
  first"; a bot only sends to the host after the host's probe came in).
- `ports-watch.sh` logs `bot UDP mapping changed` every minute on the pod: RunPod's API returns
  the same pairs in another order each time and the script compares the text. Harmless (the
  service reads the same map again), but it should sort before comparing.
- **A router that does not keep port numbers, or gives each destination its own port.** The bot
  needs the host's probe to arrive (two packets, sent once); if both are lost the bot fails and
  the service sends another.
- **Bots of two sessions on one port.** Needs two hosts (NOTES-multi.md).
- **A match starting by itself.** With 1 player + 3 bots the countdown ends in "not enough
  players" (above). Next: the countdown with two real players and no bots, and with the lobby
  filled to 8 (`INKWELL_BOT_FILL_TO=8`), then compare what the host sends.
- The late-joiner and host-lost fixes from the pod (only tried on the LAN), and `host_lost`
  against the game at all.
- A console whose game was killed: afterwards copy 1 got "A communications error occurred" when
  entering Regular Battle, or sat in its lobby while bots got "no answer to NAT probes" (it never
  probed them), for at least 28 minutes and five restarts. The bots were given the same host URL
  (`RVCID=55`, the same port) at 18:23 and 18:41 with restarts in between: the server keeps the
  station URL of an old connection for that pid (server side, not the bots;
  `f4-f6-copy1-stuck.txt`).
- More than four stations.
- **What the session row looks like for other modes** (Ranked, Private Battle, Splatfest). The
  filter is what Regular Battle rows have had so far; if another mode has the same values, it
  would get bots too.
- A window to know about: when the host leaves, the server may make a bot the session's host for
  the moment before that bot leaves; a player matchmaking in that instant could be sent there.
