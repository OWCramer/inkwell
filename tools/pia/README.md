# Pia captures (groundwork for bots)

Splatoon (2.12.1) battle traffic between players, as seen by the Inkwell runtime.

- `udplog.c`: a library injected with `DYLD_INSERT_LIBRARIES` that logs every UDP packet the
  runtime sends or receives: `time S|R local_port peer length hex`.
- `run-logged.sh`: starts one runtime copy with the logger.
- `parse.py`: splits Pia packets into messages and counts them by protocol.
- `clone.py`: unpacks Clone protocol (`0x2400`) messages: header, zlib stream, records.
- `events.py`: decodes and encodes paint, bullet and death events (round-trips all 14,466 in the captures).
- `state.py`: decodes and encodes the player state record (round-trips all 2,910 recorded states).
- `captures/` (not committed): 2026-12-07, two runtime copies on one Mac, a full 1v1 Turf War
  on the live server. Matchmake session 8; its session key is next to the logs.

## What the capture shows

- **Not encrypted.** Header byte 4 is `1` (no encryption) in every packet.
- **Signed.** The last 16 bytes are HMAC-MD5 over the rest of the packet, keyed with the
  full 32-byte NEX matchmake session key (`matchmaking.matchmake_sessions.session_key` in the
  splatoon database). Verified on every packet. The server knows this key, so a bot running
  on the server can sign its own packets.
- **Layout.** A 12-byte header (magic `32ab9864`, encrypted flag, connection id, packet id,
  two RTT timers), then messages with a 20-byte header (flags, source station, size,
  destination, source constant id, protocol type, port, reserved). Payloads are padded
  to 4 bytes. This matches the NintendoClients wiki's "up to 5.4" format.
- **Traffic.** Each side sent 6,019 packets in the match. Message counts:
  - Clone (`0x2400`): about 7,000 messages of 33–88 bytes. This is the player state sync and
    the main thing a bot has to speak.
  - Unreliable (`0x2000`, port 1): 87 messages of 278 or 289 bytes.
  - Session/mesh (`0x0200`), clock sync (`0x0210`), RTT (`0x0600`), keep-alive (`0x00c0`),
    NAT (`0x0400`), station (`0x0100`).

## Clone protocol (`0x2400`), as Splatoon uses it

Each message is a short header, then a zlib stream (`78 01`, compression level 1) cut with a sync
flush (`00 00 ff ff`), then a 6-byte trailer (`03 00` + two 16-bit values).

- Header: `03 d3`, a 16-bit message sequence, a kind byte (1, 2 or 3), a station byte (`00` or
  `fd`), five zero bytes, and the clone id. Clone ids seen: `02` (match/session info), `03`,
  `d1 + station index` (each player's own clone: `d1` for player 1, `d2` for player 2).
- The decompressed stream is records of `kind, length, body`:
  - `10 3c`: player state, 60 bytes, about 15 per second (see below).
  - `30 31` / `30 2d` / `30 3a`: event elements 1 (paint), 2 (bullet spawn) and 3 (death/respawn),
    decoded in `events.py`, explained in NOTES-events.md.
  - `30 07 elem 04 index`: acknowledges an event, sent on the event sender's clone id.
  - `20 12 0009 ...`: element 9, the once-per-match data-file hash (NOTES-hash.md).
  - `20 1a` and `10 5c` on clone `02`: match and session data.

### Player state record (`Game::PlayerClone`)

Written by the function at `0x2669e80` in the 2.12.1 RPX. Field widths, bases and the order are
in `state.py`. Bytes 0-1 are kind and length, 2-5 are zero, and 6-7 are a frame counter. Bytes
8-59 are a 52-byte buffer packed least-significant bit first. A fixed-point field stores
`round((value - base) * 2**frac)`.

What the fields look like so far:

- `px py pz`: position in world units (15+10 bits, base -16383).
- `a0 a1 a2`: velocity, about ±1 per frame while moving.
- `v0 v1 v2`: the surface normal: (0,1,0) on the ground, (0,0,1) on a wall.
- `w0 w1 w2`: horizontal facing direction (y = 0, length 1).
- `d1`: ink tank level (1.0 full, drops to about 0.78 while shooting).
- `yaw`: an angle where 2^32 is a full circle, smooth over time; probably aim or camera yaw.
  Not a checksum (see NOTES-hash.md).
- `r27`, `r15`, `r13`, `r7`, `r8`: state bitfields and counters (squid form, special gauge,
  respawn, ...), not identified yet.

## Data-file hash (`DisconnectByMemoryHash`)

See NOTES-hash.md. Once per match each player sends a CRC-based hash of its data files as Clone
element 9. A client that finds more than half of the other players disagreeing with it
disconnects itself. Bots must copy the real players' value or not send element 9 at all.

## Runtime bug found on the way

`nn_ac` `_GetLocalIPAndSubnetMask` is only implemented on Windows. On macOS and Linux it
always returns 192.168.0.100, so two Mac or Linux players on the same home network can't
connect directly to each other (error 118-0006) unless their router hairpins NAT.
`INKWELL_UDP_LOOPBACK100` works around it for local tests only. Fixed in runtime 2.6.1.
