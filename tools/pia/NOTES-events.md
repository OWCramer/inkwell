# Player events: paint, bullets, death and respawn

Splatoon 2.12.1 (v288), from the 2026-12-07 1v1 capture and the RPX. `events.py` decodes and
encodes these records; it rebuilds all 7,233 of them (each seen once as sent and once as received,
14,466 comparisons) byte for byte, with 0 mismatches.

Each fact below is marked **RPX** (read from the disassembly), **capture** (seen in the data) or
**guess**.

## Where they travel

- Events are records of kind `0x30` inside the same Clone messages as the player state: message
  kind byte 2, station byte = sender's station index, clone id = `0xd1 + station index`
  (player 1 sends on `d1`, player 2 on `d2`). **capture**
- Every message that carries events starts with a state record (`10 3c`), then 1 to 15 event
  records. At most one bullet event per message. **capture**
- The receiver answers each event with `30 07 <element> 04 <index>` in a message of kind 1,
  station byte `fd`, addressed to the *sender's* clone id. Median delay 14 ms. **capture**
- No event was ever sent twice in the capture, but it ran over loopback with no loss, so the
  resend rule for unacknowledged events is unknown.
- Three elements exist on the player clone: 1 (paint), 2 (bullets), 3 (death/respawn).

## Record header (26 bytes, same for all elements)

| bytes | value | meaning |
|-------|-------|---------|
| 0-1 | `30`, length | record kind and total length |
| 2-3 | 1, 2 or 3 | element id |
| 4 | `03` | constant |
| 5-6 | index | 16-bit, starts at 0, +1 per event of that element, no gaps |
| 7-8 | batch | index of the first event of that element in the same message (checked on all 7,233) |
| 9 | station | sender's station index |
| 10-13 | `00000003` | constant |
| 14-17 | clock | same counter as the state record's frame field, 2 units per 60 Hz frame |
| 18-25 | `fffffffffffffff5` | constant |

All of this is **capture**; the Pia code that writes the header was not read. The event clock is
0 to 7 units behind (or up to 6 ahead of) the frame number of the state record in the same message.

## Element 1: paint (23 bytes, serializer `0x266f7c0`, reader `0x266b978`)

Layout **RPX**, in bit order: type 6, owner 3, team 2, object 8, face 3, x/y/z 15.10 fixed (base
-16383), radius 11.10, dx/dz 12.10 (base -2047), scale 1.7 (stored minus 2^-7, source clamped to at
least 0.1), angle 8, variant 3. 181 bits.

The receiver (`0x266bf74`) decodes each event and switches on `type` **RPX**:

- types 0-5, 11-29, 32: build a 0x3c-byte paint request (`0x2456d34`) and queue it in the paint
  manager (`0x244ecbc`, singleton at `0x101e2948`). This is what paints the ground on the other
  console. The sender does the same thing locally and then sends the same request, so the
  type is only a tag for where the paint came from.
- type 6: a separate queue (`0x244ee58`), with kind 7 instead of 6 when `owner` is 1.
- type 7, type 8: two more paths (`0x244f304`, `0x244f338`), not seen in the capture.
- type 10: sets a flag on the receiving side; the send functions check the same flag byte and
  send no more paint once it is set. Each player sent exactly one, as the last paint event of the match, with all fields zero.
  **guess**: "painting is over".

Fields:

- `type`: seen 1 (53%), 6 (27%), 5 (19%), 10 (once per player). Senders in the RPX: type 1 comes
  through `0x266ff28` from the bullet code, type 5 from `0x2278588`, type 6 from `0x26701a0`.
- `owner`: for types 1 and 5 it equals the sender's player index (0 for player 1, 1 for player 2)
  and picks one of 8 per-player queues in the paint manager (**RPX**: index < 8, 0x4418 bytes each).
- `team`: 1 on every event from player 1, 0 on every event from player 2. **guess**: team or ink
  colour index.
- `object`: 254 = the map, position is in world units. Any other value must be below an object
  count (**RPX**) and the position is then in that object's own coordinates (**capture**: those
  events are hundreds of units from the player and sit on planes such as z = -10 or x = 10).
  Player 1 used objects 1 and 4, player 2 used 0 and 2.
- `face`: 4 on about 90% of type 1 events. 0-3 appear with wall hits and object sides. **guess**: which
  way the paint is projected.
- `x y z`: where the paint lands. Floors in this map are at y = 50, 70, 90, 150.
- `radius`, `dx dz`, `scale`, `angle`, `variant`: size, 2D stretch direction, a 0.5-1.0 factor
  (1.0 on 73%), rotation in 1/256 turns, and one of 8 splat shapes (uniform 0-7 for types 1 and 5).

What the three common types look like in the capture (Splattershot-class weapon, bullet kind 5):

- **type 1, radius 13.2**: drops along the bullet's path, 21 to 103 units from the muzzle, 14 to 52
  clock units after the shot, within about 1 unit of the shot's line. `dx dz` near 0.
- **type 1, radius 18.5 to 20.9**: the splash where the bullet lands, up to about 165 units out,
  median 28 clock units after the shot. `dx dz` is a stretch vector up to 2.7 long, pointing along
  the shot. About one per two shots (the rest hit walls).
- **type 5, radius 8, `dx dz` of length 1, angle 0/64/192**: runs of events stepping down a wall
  (y falls about 0.5 per event). **guess**: ink running down a wall.
- **type 6, radius 6, at the player's feet** (median 2.5 units away): one every 2 clock units
  (every frame) while the player moves at speed about 2 with state bit `r27 & 0x800` set; `dx dz`
  equals the state velocity. **guess**: the swimming trail effect, not turf paint.

## Element 2: bullet spawn (19 bytes, serializer `0x267060c`, reader `0x266c270`)

Layout **RPX**: x/y/z 15.10 (base -16383), vx/vy/vz 9.10 (base -255), player 4 bits (written as
index + 1), kind 7, serial 9. 152 bits.

- 27 game functions send this element (first is `0x267097c(clone, player, pos, vel, kind, serial)`).
  The receiver (`0x266c6f4`) switches on `kind` (0 to 0x76) to pick a bullet pool and launches a
  bullet with the position, velocity, player and serial (`0x225a124` for kinds 5 and 6). **RPX**
- `x y z`: the muzzle. In the capture it is 9.95 above the state position and about 2.9 away
  horizontally. **capture**
- `vx vy vz`: velocity per frame, 21.5 to 23.5 units; `vy` was 1.87 to 2.30 on every shot. The
  horizontal direction is the facing direction plus the weapon's spread. **capture**
- `player`: the shooter's player index (0 and 1). **capture + RPX**
- `kind`: 5 on every shot. It comes from a table indexed by a weapon field
  (`0x100eb044`, read at `0x2697fbc`), so it depends on the weapon. **RPX**
- `serial`: `(step << 4) | 7`. The step walks the order 0, 3, 6, 1, 4, 2, 5 from the table at
  `0x100ead58` (row = pattern length, 7 for this weapon), one step per shot. `spread_serial()` in
  `events.py` reproduces 2,119 of 2,125 consecutive shots; the 6 breaks are counter resets. **RPX +
  capture**
- Rate: one event every 10 clock units (5 frames) while firing, 959 of 999 intervals. While
  firing, the state shows `r15 & 0x8` and `r27 & 0xc4`, and the ink tank falls about 0.005 per shot.

## Element 3: player events (32 bytes)

A plain struct, `float pos[3]; float vec[3]; u32 value; u8 type; s8 arg; 2 bytes padding` (send
helper `0x2679c68`). `events.py` decodes it as `x y z fx fy fz value type arg pad`.

- type 2, value 12, direction 0: the player fell off the stage (every death in the 1v1 capture;
  the state then shows `r27 & 0x14000` and y sinking). Type 1: fell in water.
- type 4, value 0x00780077 (120, 119): back at the spawn point 590 to 633 clock units after a fall
  (591 in 5 of 8), from (±580, 154, ±460) with a facing direction of (∓1, 0, 0).
- type 0: splatted by a player; `arg` is that player's index. Type 3: back at the spawn point
  after a splat, same value as type 4, 591 clock units later. Both seen live on 2026-12-07.

## Element 4: damage (24 bytes)

`float damage; s8 attacker; u8 flags | life << 4; s16 target; u16 weapon id; u16 kind; float
dir[3]`. Sent by the attacker's console for each hit; the target's console applies it.

Elements 3 and 4, health, the ink tank and the state flags are written up in
`tools/bot/NOTES-damage.md`.

## What a bot has to send

Verified by the receiver code: paint only appears on the other console when an element 1 event
arrives; bullets only appear when an element 2 event arrives. They are independent: the receiver
does not derive paint from the bullet.

For each shot:

1. One element 2 event: muzzle position, velocity of about 22 units per frame along the aim,
   `player` = own index, `kind` = 5, `serial` = `spread_serial(n)`.
2. Element 1 events with `type` 1, `owner` = own index, `team` as the real client with that slot
   sent, `object` 254, `face` 4, `scale` 1.0: a radius 13.2 drop or two along the path and a radius
   18.5-20.9 splash where the shot lands, each stamped with the clock at which it lands.
3. A new `index` for each event per element, `batch` = first index in the message, and the state
   record first in the same message.

Also acknowledge every event received from other players, and send one type 10 paint event at the
end of the match.

## Open questions

- Damage: answered. Hits travel as element 4 events from the attacker's console
  (`tools/bot/NOTES-damage.md`).
- Whether paint requests are checked (range from the player, rate) before they are applied, and
  whether they count for the final score on each console separately.
- What happens when an event is not acknowledged, and how many can be outstanding (the sender keeps
  a ring of sent events next to the element).
- Header bytes 4, 10-13 and 18-25, and the 6-byte trailer of the Clone message, are constants here
  but their meaning is unknown; they may differ with more than two players.
- `team` and `face` meanings, the type 6 effect, element 3's serializer, and the `kind` values of
  other weapons, sub weapons and specials.
