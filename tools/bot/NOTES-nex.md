# NEX notes: signing a bot in and matchmaking for Regular Battle

What `nexjoin.py` does and what was learned building it (2026-12-07, live Inkwell server,
Splatoon 2.12.1). Everything here was checked against the live server unless it says otherwise.

## Run it

```sh
python3 -m venv venv && venv/bin/pip install nintendoclients     # 5.2.0
venv/bin/python nexjoin.py --manifest https://<pod>-8790.proxy.runpod.net/manifest.json
```

- `--bot N` picks a stored bot (the next free number signs a new one up), `--seconds S` leaves
  after S seconds; otherwise it stays until Ctrl-C or SIGTERM and then leaves the session.
- Bot credentials live in `tools/bot/.bot-accounts.json` (mode 600, keyed by account API URL).
  **Not gitignored yet: add `tools/bot/.bot-accounts.json` to `.gitignore`.**
- `nexdecap.py` lists the NEX calls in a `tools/pia` capture (see "Open questions").

## Sign-in chain

All `*.pretendo.cc` hosts exist only behind the manifest's `network.proxyServer`
(plain HTTP proxy, CONNECT for https, TLS not verified). The manifest URL itself is fetched
directly; RunPod's proxy answers 403 to Python's default user agent, so send any other one.

1. **Account** (`network.accountApi`, JSON): `POST /v1/register`
   `{username, email, mii_name, password, password_confirm[, invite_code]}` → `access_token`;
   `GET /v1/user` with `Authorization: Bearer` → `pid`. Bots are `bot-<8 hex>`,
   `<name>@bots.invalid`.
2. **NNAS** (`network.urls.act`, form in, XML out):
   - `POST /v1/api/oauth20/access_token/generate` with `grant_type=password`, `user_id=<username>`,
     `password=<hash>`, `password_type=hash`, where hash = hex SHA-256 of
     `pid (u32 LE) + 02 65 43 46 + password`.
   - `GET /v1/api/provider/nex_token/@me?game_server_id=10162B00` with the bearer token →
     `host`, `port` (the public address of the NEX authentication server; changes when the pod
     restarts), `pid`, `nex_password`, `token`.
   - Headers that matter: `X-Nintendo-Client-ID: a2efa818a34fa16b8afbc8a74eba3eda`,
     `X-Nintendo-Client-Secret: c91cdb5658bd4954ade78533a339cf9a`, `X-Nintendo-Title-ID`,
     and for the token request the Cemu bypass: `X-Nintendo-Device-ID: 0`, **no**
     `X-Nintendo-Serial-Number`, and an `X-Nintendo-Device-Cert` that parses as: not 0x110 bytes,
     issuer other than `Root-CA00000003-MS00000012`, name `NG00000000`, invalid signature.
     `nexjoin.py` builds one (0x180 bytes: type `00010005`, issuer at 0x80, name at 0xC4).
3. **NEX**: authentication server at `host:port`, `LoginEx` (10/2) with username = the pid as a
   string and an `AuthenticationInfo` holding the token, then `RequestTicket` (10/3) for the
   secure server (pid 2). The Kerberos key comes from `nex_password` (old derivation: MD5,
   65000 + pid % 1024 rounds). The login answer carries the secure server's station URL
   (public IP and public port, thanks to `splatoon-public-secure-port.patch`).

## Keys and versions

| What | Value |
| --- | --- |
| Access key | `6f599f81` |
| NEX version | 3.8.15 (`30815` in NintendoClients) |
| Transport | PRUDP **v1** (`ea d0` magic) for Splatoon. Friends uses v0. |
| SYN option | minor version 4, supported functions 1 (`04 01 00 00`) |
| Structure headers | on (`nex.struct_header = 1`) |
| Game server id | `10162B00` |
| Kerberos | key size 32, old key derivation |

NintendoClients' defaults are for the Switch; set `prudp.version = 1`,
`prudp.minor_version = 4`, `prudp.supported_functions = 1`, `nex.struct_header = 1`.

## What a console calls (server log, protocol/method)

Host of a 1v1, in order: `11/1` SecureConnection::Register, `109/16` GetPlayingSession (the
server stubs it: empty list), `109/40` **AutoMatchmakeWithParam_Postpone**, `3/5`
ReportNATProperties, `11/7` ReplaceURL, `11/8` SendReport, `109/34` UpdateProgressScore (twice),
then at match start `109/1` CloseParticipation, and at the end `50/1`
MatchMakingExt::EndParticipation and `11/8` again.

## The matchmake call

`MatchmakeExtension::AutoMatchmakeWithParam_Postpone(AutoMatchmakeParam)`:

- `sourceMatchmakeSession` (what gets created when nothing matches); values read from the
  consoles' rows in `matchmaking.gatherings` / `matchmake_sessions`, and the bot's rows are
  byte-identical to them:
  - gathering: min 1, max 8, participation policy 95, flags 2576 (0xA10), state 0, empty
    description
  - game mode 0, attributes `[0, 80, 0, 0, 395316882, 0]`, matchmake system type 1,
    open participation, empty application buffer, progress score 100, option 0
  - MatchmakeParam `{"@SR": true, "@GIR": true}` (in that order)
  - no passwords, refer gid 0
- additional participants `[]`, gid for participation check 0, option 0, join message `""`,
  participation count 1, target gids `[]`
- `lstSearchCriteria`: one entry. **The console's exact criteria are not known** (see below).
  The bot sends attributes `["0","80","0","0","","0"]`, game mode `"0"`, min `"1"`, max `"8"`,
  system type `"1"`, vacant only, exclude locked, exclude non-host, exclude passworded,
  selection method 0, vacant participants 1.

How the server matches (nex-protocols-common-go 2.0.6): registered MatchmakeSession, same
attribute count, each non-empty criteria attribute equal (index 1 is skipped: it only orders
results; Splatoon's server blanks index 4 first), plus game mode, system type, min/max, open
participation and a free slot. So any criteria that accept the rows above land in the same
sessions as consoles, and consoles' criteria accept the bot's sessions because the rows are
identical. Attribute 4 (395316882) is not searched on; it is probably a version/region value
(`--attribs` overrides the six values if a game update changes them).

The answer is the MatchmakeSession: `id` is the gid/session id, `session_key` is the 32-byte key
(Pia signs packets with it: HMAC-MD5, see `tools/pia/README.md`), `host`/`owner` PIDs, and
the participant count. Everyone who joins gets the same key.

## Everything a Pia peer needs

- **gid and session key**: the AutoMatchmake answer (`MatchMaking::FindBySingleID` (21/21) gives
  the session again later).
- **Host station URLs**: `MatchMaking::GetSessionURLs(gid)` (21/41): the host's local and public
  URL, each with `PID` and `RVCID` (the host's NEX connection id).
- **Participants**: no call lists them on this server. The server sends notification events
  (protocol 14) instead: on joining you get one `3001` per participant already there
  (`param1` gid, `param2` pid, `param3` count), and `3001` / `3008` (left) / `3007`
  (disconnected) afterwards. `110000` host changed, `4000` owner changed, `109000` gathering
  closed. Peers' own station URLs come over Pia from the host, not from NEX.
- **Own station URLs**: `Register([local URL])` with
  `prudp:/address=<lan ip>;port=<pia port>;natf=0;natm=0;pmp=0;sid=15;upnp=0` returns the
  connection id and the public URL (the address the server saw, `type=3`). Do not put
  `type=2` on the local URL: the server then takes it for the public one.
- **NAT probes**: when a peer calls `NATTraversal::RequestProbeInitiationExt`, the server calls
  `InitiateProbe(station URL)` on us (protocol 3 method 2, served by the bot; it just logs it).

## Gotchas

- nex-go signs its SYN/ACK before filling in the negotiated version option, so the signature
  is wrong whenever the client asks for minor version > 0 (as consoles do). NintendoClients
  checks it and fails with "PRUDP connection failed"; `nexjoin.py` skips that one check.
- NintendoClients writes MatchmakeSessionSearchCriteria for NEX 3.x only up to
  `vacant_participants`. The server also reads MatchmakeParam, the two password flags and the
  refer gid (3.6–3.8 fields). `nexjoin.py` has its own structure. Same for AutoMatchmakeParam
  (no block list in 3.8).
- Sessions the server loads from its database come back with structure version 0 but all 3.8
  fields. NintendoClients would stop reading after `option` (the session key is still read);
  `nexjoin.py` forces the full layout.
- One PID, one connection. If a bot dies without disconnecting, the server times the old
  connection out about 30 s later and removes that PID from every session, including one a
  restarted bot has just joined (seen as `RendezVous::SessionVoid`). Stop bots with
  SIGINT/SIGTERM, or wait before reusing the account.
- A process started in the background by a shell ignores SIGINT; the script installs its own
  handlers for SIGINT and SIGTERM.
- The public URL from Register has the NEX socket's port. Pia uses a different socket, so the
  console runs a NAT check and calls ReplaceURL. The bot has no NAT check yet: it keeps the
  address and swaps in the Pia port (right only without NAT or with a port-preserving one).
  `--public-address ip[:port]`, `--natm`, `--natf` set them by hand.

## Tests (live server)

- One bot: signs up, logs in, creates a session, prints key and URLs, leaves after `--seconds`.
  Database row identical to the consoles' rows; gathering unregistered after leaving.
- Two bots: bot 0 creates, bot 1 joins the same gid with the same session key, both get the
  `3001` notifications, bot 1 reads the host's URLs, bot 0 sees `3008` when bot 1 leaves.
- SIGINT and SIGTERM both leave the session before disconnecting.
- Not tested: a bot and a real console in one session, host migration when the host leaves,
  a full session.

## Open questions

1. **The console's exact search criteria.** The server logs only method ids. The captures in
   `tools/pia/captures` contain the encrypted NEX traffic; decrypting it needs the captured
   account's NEX password (`nex_password` in its nex_token response, or `nexaccounts` in the
   account database). `NEX_PASSWORD=... python3 nexdecap.py <capture> <auth port>` should print
   the AutoMatchmakeParam (port 11214 in the 2026-12-07 captures). Only its authentication
   half is tested.
2. What attributes 1 (80) and 4 (395316882) mean, and whether they vary by player, region or
   update. All ten console sessions so far (two accounts) have the same values.
3. Which URL the console replaces in ReplaceURL, and with what NAT values.
4. UpdateProgressScore: the host calls it twice (rows show 70, 90, 100). The bot leaves it
   at 100.
5. NAT check: the runtime talks to 3.149.67.203 (ports 33335 and 10025) during matchmaking,
   which is not our server. Probably the NAT check servers; a bot needs its own answer for
   its public Pia address, and a bot inside the pod has no published UDP port for Pia.
