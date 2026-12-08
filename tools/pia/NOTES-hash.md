# The `flags` field and DisconnectByMemoryHash (Splatoon 2.12.1 / v288)

Two separate things. Neither is a checksum of the state record.

- `flags` in the player state record is **an angle**, not a hash. A bot can send any sensible yaw.
- The memory hash is **one 32-bit value sent once per match** in its own Clone element (element 9
  of the player clone). A bot must either not send it, or send the same value the real players send.

Addresses are in the 2.12.1 RPX. "Verified" means read in the disassembly or checked against the
2026-12-07 capture; "guessed" is marked.

## 1. `flags` is a 32-bit binary angle (rename it `yaw`)

Verified in code:

- The serializer `0x2669e80` zeroes a 0x74-byte local at `r1+0xac` and calls `0x26579c8(player, &local)`
  to fill it (`0x266a444..0x266a464`). All the record's fields are read from this local.
- `flags` is read from `r1+0xf8` = local `+0x4c` (`0x266a97c`), byte-swapped, and written as 32 raw bits.
- In `0x26579c8`, local `+0x4c` is written at nine sites (`0x2657c24..0x2657dc0`). They are the
  octant cases of sead's `atan2Idx(y, x)`: each calls `0x28f3688` (atanIdx of a ratio) and adds or
  subtracts `0x40000000` / `0x80000000`. The inputs are two floats of the player object:
  `y = player+0x19c`, `x = player+0x1a4`. If both are 0 the value is 0.
- So `value = atan2(player[0x19c], player[0x1a4]) * 2^32 / 2pi`: the yaw of a horizontal direction
  vector (x at `+0x19c`, z at `+0x1a4`), full circle = 2^32. `0xc0000000` is -90 degrees (vector (-1, 0)),
  which is what the record holds before the player first moves.

Verified in the capture (2,910 records, `scratchpad/hash/t1.py`, `t2.py`, `t4.py`):

- Read as an angle the field is continuous: the median step between consecutive records is 0.12 degrees,
  the 99th percentile 6.5 degrees. A hash or RNG would jump by ~90 degrees on average.
- It holds still to the last bits while the player stands still (`0x0b98186b` repeated), and covers
  the full -180..180 range over the match.
- No CRC/sum is involved; nothing in the function hashes anything.

Guessed:

- Which direction it is. It is not the `w0/w2` vector (differences cluster at 0 and 180 degrees but spread
  widely) and not the movement direction. Most likely the aim/camera yaw (the stick-driven look
  direction). The neighbouring field `c` (local `+0x50`, from `player+0x1b8`, clamped to -1..1) was 0
  for the whole capture.
- How the receiver uses it (the deserializer was not traced). It is used as a direction, so a wrong
  value can only make the bot's body or aim look wrong; it cannot cause a disconnect.

**Bot:** send `round(atan2(dir_x, dir_z) / 2pi * 2^32) & 0xffffffff` for the direction the bot is
aiming (start with the facing direction `w0, w2`; keep it smooth from record to record). Do not
send random values: nothing checks them, but the other players would see the bot's aim spin.

## 2. The memory hash

### What is hashed (verified in code)

`0x27b2d0c` computes it into the global `0x101e568c`:

- It walks the loaded-resource list at `[0x101e66cc]+0x2e0`. For each entry it compares the entry's
  name with `System/GameConfigSetting.xml` (whole string) and the prefixes `Map/`, `Mush/`,
  `Parameter/` (strings at `0x1010731c`, `0x10107314`, `0x1010730c`, `0x1010733c`).
- For every match it adds `CRC32(data, size)` (`0x28cdda8`, the standard reflected table CRC with
  init and final inversion; data pointer and size from `[entry+0x134]+4` and `+8`).
- The hash is the plain 32-bit **sum of those CRC32s**. It detects modified parameter, map and
  config files (game-data mods), not code and not live memory.
- Callers: `0x274c050` and `0x27b30e0`.

In the capture both players sent `0x7aaf4cd4`.

Not known: whether the value changes with the stage (it would if the `Map/` entries in the list
are per-stage) or with the server's BOSS-delivered files. One match is not enough to tell. Do not
hard-code `0x7aaf4cd4`.

### How it is exchanged (verified in code and capture)

- The player clone object has a reliable Clone element for it: send side at `clone+0x3518`,
  receive side at `clone+0x351c`. Per-player storage: hash at `+0x3640`, "have it" byte at `+0x3644`.
- Send: at the end of the state serializer (`0x266ae68..0x266aea8`). If `+0x3644` is 0 and the element
  is ready, it copies `0x101e568c` into `+0x3640`, sets the element (`0x26798a4`), and sets `+0x3644`.
  So it is sent **once**.
- Receive: `0x266f1d8..0x266f1fc`. If the remote element has been set (its setter station is not
  `0xfd`), copy its value to `+0x3640` and set `+0x3644`.
- On the wire it is Clone protocol (`0x2400`), on the player's own clone (`d1` for player 1, `d2` for
  player 2), record kind `0x20`, **element id 9**, 18 bytes, sent about one second before the first
  state record:

  ```
  20 12 0009 03 00 00000003 00001445 7aaf4cd4     player 1 (station 0)
  20 12 0009 03 01 00000003 00001444 7aaf4cd4     player 2 (station 1)
  20 0a 0009 05 01 00001444                       the acknowledgement of player 2's
  ```

  `kind, length, element id, 03 = data, setter station, a 32-bit field (3 here, 2 on other
  elements; meaning not traced), a 32-bit clock, the value`. The acknowledgement is
  `kind, length, element id, 05, station, clock`.

### The check (verified in code)

In the per-frame network check `0x275359c`, from `0x2753a8c`, guarded by a "done" byte at `+0x2f1`
of the checker object (it runs to completion once per match):

1. Loop over all connected stations. **If any connected player's `+0x3644` is still 0, return and
   try again next frame** (`0x2753b24..0x2753b2c`). There is no timeout in this function.
2. Count the players (N). Collect those whose hash differs from the local one.
3. If the number of differing players is at most N/2, append `(principal id, their hash)` for each to
   the list at `checker+0xc6c`. This list feeds the `DisconnectedPId` / `DisconnectedMemHash` fields of
   the stats upload (strings at `0x10001c9c..`, used near `0x2009e46`); the local hash is uploaded as
   `MemoryHash` (`0x200aa52`).
4. Find the largest group of differing players that share one hash. **If that group is larger than N/2
   and `DisconnectByMemoryHash` is on** (`lbz 0x5524` at `0x2753d58`; the setting is at struct `+0x3c`,
   parsed at `0x21becdc`), call `0x28c1bb4`, the common "leave with a network error" routine.
5. Set the done byte.

So a client never kicks others. It **disconnects itself when it is in the minority**: when more
than half of the players in the match agree on a hash that is not its own.

### What this means for bots

- A bot that sends a wrong hash is reported to the server by every real player (step 3).
- Several bots sending the same wrong hash can outnumber the real players (1 human + 7 bots), and
  then every real player disconnects with a communication error (step 4). Sending a random or
  fixed made-up hash is the one thing a bot must not do.
- A bot that never sets element 9 leaves `+0x3644` at 0 on every real client, so step 1 returns every
  frame and the check never completes, for the whole match and for everyone in it.

## Recommendation

1. **`flags`:** treat it as `yaw`. Compute it from the bot's aim direction as above.
2. **Memory hash, simplest safe route: the bot does not send element 9.** Nothing else in the
   capture depends on it. The cost is that matches containing a bot have no data-file check between
   the real players.
3. **If the check should keep working in bot matches: echo.** Wait for element 9 from a real player
   (it arrives before the first state record), then send the same value on the bot's own clone in
   the format above. If real players disagree, use the value most of them sent. Never invent one.
4. **Optional belt and braces:** the project's own server serves the BOSS settings, so it can set
   `DisconnectByMemoryHash` to False. A core-pack patch does the same on the clients:
   `0x02753D64 = nop` removes the self-disconnect call and leaves the reporting alone. Neither is
   needed if the bot follows 2 or 3. The patch is derived from the disassembly and has not been run.

Not tested live: all of the bot behaviour above comes from reading the code and one capture of two
real players. The first bot match should confirm that leaving element 9 unset causes no error.

The same check function also handles lag reports before the hash part (`+0x3630`, and the bit masks
`+0x3638` / `+0x363c` that players send in two other elements, `clone+0x3508` and `+0x3510`). Those
were not sent in the capture and were not analysed; a bot should leave them unset.
