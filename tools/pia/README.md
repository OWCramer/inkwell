# Pia captures (groundwork for bots)

Splatoon (2.12.1) battle traffic between players, as seen by the Inkwell runtime.

- `udplog.c`: a library injected with `DYLD_INSERT_LIBRARIES` that logs every UDP packet the
  runtime sends or receives: `time S|R local_port peer length hex`.
- `run-logged.sh`: starts one runtime copy with the logger.
- `parse.py`: splits Pia packets into messages and counts them by protocol.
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

## Runtime bug found on the way

`nn_ac` `_GetLocalIPAndSubnetMask` is only implemented on Windows. On macOS and Linux it
always returns 192.168.0.100, so two Mac or Linux players on the same home network can't
connect directly to each other (error 118-0006) unless their router hairpins NAT.
`INKWELL_UDP_LOOPBACK100` works around it for local tests only.
