# Damage, death, ink tank and swimming

Splatoon 2.12.1 (v288). Worked out offline on 2026-12-07 from the RPX, the game's parameter
files, the 1v1 capture (`tools/pia/captures/2026-12-07-1v1-p1/p2`) and the bot traces of live
runs 2 to 5. Code: `damage.py` and `ink.py` next to this file (`python damage.py`,
`python ink.py [capture.log.gz d1]` run their self-tests).

Since then `bot.py` uses both modules and live matches were played against a real copy of the
game (runs d1 to d7, same day). What those showed is in "Verified live" near the end, and facts
below that they confirmed or corrected are marked **live**.

Each fact is marked **RPX** (read in the disassembly, address given), **data** (game parameter
files in `Pack/Static.pack`), **capture** (seen in recorded traffic) or **guess**.

## Short answers

- **Who decides a hit?** The attacker's console. Its own bullets collide with its copies of the
  other players, and for each hit it sends a *damage event* (clone element 4) on its own player
  clone. **RPX + capture** (three such events from the host to the bot in run 4).
- **Who decides a death?** The victim's console. It adds received damage to its own health, dies
  at 1.0 and sends a *player event* (element 3) of type 0 naming the attacker. **RPX + live**.
- **Do bullet events matter for damage?** No. Element 2 only draws the bullet on other consoles.
  A bot must send element 4 itself to hurt anyone. **RPX**
- **Why the host "hit" the bot in run 4:** during the intro the bot sent `r6 = 7`, the host's own
  spawn object, so the host's console put the bot's copy on the host's spawn and the host's first
  shots hit it. See "Bugs this explains".

## The player clone has five event elements

`Game::PlayerClone` owns five event rings, visible at the top of the state sender `0x2669e80`,
each with a send helper. **RPX**

| element | ring at clone+ | payload | send helper | receive handler |
|---|---|---|---|---|
| 1 paint | 0x10 | 23 bytes, bit-packed | 0x2679ed8 | 0x266bf74 |
| 2 bullet | 0x1828 | 19 bytes, bit-packed | 0x267a0b0 | 0x266c6f4 |
| 3 player event | 0x1d40 | 32 bytes, plain struct | 0x2679c68 | 0x266b8c4 -> 0x266aef0 |
| 4 damage | 0x2658 | 24 bytes, plain struct | 0x2679a00 | 0x266f3c0 |
| 5 (one byte) | 0x3470 | 1 byte, values 0-2 | 0x267a280 | 0x266eb40 |

Element ids 1 to 3 are from the capture; 4 is from the live trace; 5 is assumed from the order.
All five are read in `0x266ecf8` / `0x2642560` once per frame.

## Element 4: damage (24 bytes)

Struct written by `0x2676d74` (and five siblings for other damage sources, `0x2676f84` to
`0x26776f4`). **RPX**, checked against the live bytes:

| offset | type | meaning |
|---|---|---|
| 0 | float | damage (0.28 = one close Splattershot Jr. hit; 9.99 = finisher, below) |
| 4 | s8 | the attacker's player index (from the attack object, +0x54). The victim copies it into `arg` of its death event (`0x26573d0` r4 -> `0x2652568` -> health+0x38 -> `0x264f64c`). **live**: the bot first sent 0 here and the real console's death events named player 0; with the bot's index they name the bot |
| 5 | u8 | bit 0: damage is final (always set on this path); bit 1: an attack property (set for shooter bullets); bits 4-7: the victim's life counter |
| 6 | s16 | target: 0-7 = player index (= station index, whatever the teams; **live**); larger values address other objects (`0x266f308`..) |
| 8 | u16 | attacker's weapon id (`WeaponInfo_Main` Id; 102 = Shot_First) |
| 10 | u16 | 3 on the captured events; high 7 bits are a weapon class tested at `0x2657738` |
| 12 | 3 floats | hit direction, length about 0.4 |

Live sample (bot run 4, `bot4.trace`, host clone 0xd1, clock 5828 and 5838):
`3e8f5c29 00 03 0001 0066 0003 3ecbf3f5 373e4000 bc83c0cb` = damage 0.28, target 1 (the bot),
weapon 102, life 0. Record length 0x32. The host resends it every 2 frames until acknowledged,
like any event.

Sending side, `0x267b840` (called when an attack touches a player): **RPX**

1. `0x21fb708` decides whether this console owns the hit. For a copy of a remote player it is
   true only for the local player's own real bullets; for the local player it is true only for
   attacks that are *not* network players' (so a remote player's drawn bullet never hurts the
   local player directly).
2. Victim is the local player: damage is applied at once (`0x26578b0`).
3. Victim is a remote copy: the damage event is sent immediately on the attacker's clone, with
   the victim copy's life counter (player+0x924), then the copy's predicted health is updated
   (`0x2680f34`). If the prediction reaches 1.0, `0x2655654` arms a 10-frame countdown
   (player+0x90c).
4. `0x264f910` runs per frame. When that countdown ends and the victim has still not died, it
   sends one more damage event with **damage 9.99** (`0x2681634` returns the constant at
   `0x100ea728`). The countdown is cancelled if the copy is in a protected state or within 60
   frames of one (player+0x910).

Receiving side, `0x266f3c0` -> `0x26573d0`: **RPX**

- Ignored unless the target is the locally controlled player (player+0x50 == 0).
- Ignored if the event's life counter differs from the player's own (`0x2657598`).
- Ignored while dead or in the respawn-protected states (timers at player+0x4d4, 0x4d8, 0x4e0).
- Otherwise `0x2652568` adds it to the health object (player+0x788, damage at +0x28).

### Life counter

player+0x924 is set to `(n + 1) % 15` each time the player is placed by a respawn
(`0x262eeb0`), on the owner's console and on every copy (copies do it when the respawn event
arrives, `0x2656f54`). It starts at 0. **RPX**; the live events carried 0 for a bot that had
never respawned. So: count each player's respawn events (types 3 and 4), modulo 15. **live**: the bot's events with
life 0 to 5 were each accepted after that many respawns of the real player (run d1), and the real
console's events at the bot carried life 1 after the bot's first respawn event (runs d4, d5).
Other callers of the same placement function exist (`0x2652928`, `0x26587fc`, `0x26cd818`), so
other things than a respawn might also bump it. **Unverified.**

## Element 3: player events (32 bytes)

Struct: `float pos[3]; float vec[3]; u32 value; u8 type; s8 arg; 2 pad`. **RPX** (`0x2679c68`,
fillers `0x2673e2c`..`0x267418c`, receiver switch `0x266aef0` with 26 cases).
`tools/pia/events.py` decodes it with these names (`value`, `type`, `arg`).

| type | sender | fields | receiver does |
|---|---|---|---|
| 0 | 0x264f64c (health >= 1.0) | pos, vec = player+0x368, arg = attacker's player index, value = random number | death by attack: splash effect `0x264f4d4`, kill notice, die `0x264f470` |
| 1 | 0x2644dac | pos | death, variant 0 (`0x2644a54`); seen when falling in water (runs 2-3, y about -2 to -40) |
| 2 | 0x2647b84 | pos, value | death, variant 1; seen for falls off the stage, value 12 every time |
| 3 | 0x2632224 | pos, facing, value = (player+0x4e4 << 16) \| player+0x4ec | respawn (`0x2656f54`). **live**: this is what a real console sends after a splat, from its spawn point |
| 4 | 0x2632304 | same | respawn after a fall or water, from the same point; value 0x00780077 (120, 119) in every capture, as in type 3 |
| 5-0x19 | | | other actions (super jump, specials, items); not looked at |

- The attacker learns of its kill only from the victim's type 0 event. **RPX**
- player+0x4e4 (120) is one of the timers that make a player ignore damage (`0x264fb84`), so a
  respawned player is protected for 120 frames. **RPX** for the check, **guess** that the 120 in
  the event is this same timer on the receiving side.
- Timing in the capture: for falls the type 2 event comes about 52 frames after the player
  leaves the ground, and the type 4 event 295.5 frames after that (591 clock units in 5 of 8,
  up to 633). Those players wore the starting gear, whose shirt is Quick Respawn
  (`GearInfo_Clothes` id 1 = `RespawnTime_Save`). **capture + data**
- `Player_Spec_RespawnTime_Save.params`: `Dying_AroudFrm` 90/60/30 and `Dying_ChaseFrm`
  270/180/90 (none/mid/max). 360 + about 27 would give about 386 frames without the ability.
  **guess**.
- **live**: a real player (starting gear) sent its type 3 event 590 or 591 clock units after its
  type 0 event in 9 of 10 splats (705 once), so a splat takes as long as a fall. After falling in
  water (type 1) it was back after 411 units (3 of 3, run d4).

## Health

- Damage 0.0 to 1.0; dead at >= 1.0 (`0x264f97c` compares health+0x2c with 1.0). **RPX**
- The current damage (health+0x28) is state field `d0`. Receivers copy it into their copy's
  health (`0x2656568` -> player+0x160 -> `0x2681328`). It was 0.0 in all 5,800 recorded states
  (nobody was hit). **RPX**
- Recovery: `Player_Spec_DamageRecovery_Up.params` has `RecoverStopFrm_HP` 45 and
  `RecoverFullFrm_HP` 480 at every level. Read as: healing starts 45 frames after the last hit
  and a full bar takes 480 frames. **data** for the numbers, **guess** for the meaning.

## Weapon numbers (data)

`Parameter/NormalShot*.params`; the developers' descriptions are in the RPX next to the names
(`0x10100858`: "maximum damage (up to the guide cursor frame)"; `0x10100a58`: "frames after the
guide cursor frame at which damage is minimum").

| | Shot_First (Jr., id 102) | Shot_Normal (id 108) |
|---|---|---|
| mDamageMax / mDamageMin | 0.28 / 0.14 | 0.35 / 0.175 |
| mGuideCheckCollisionFrame / mDamageMinFrame | 8 / 15 | 8 / 15 |
| mRepeatFrame | 5 | 6 |
| mInitVel / mStraightFrame | 22 / 3 | 22 / 4 |
| mColRadius | 2.0 | 2.0 |
| mInkConsume / mInkRecoverStop | 0.005 / 20 | 0.009 / 20 |
| mMoveSpeed (walking while firing) | 0.72 | 0.72 |

The captured players and the bot use Shot_First: 5 frames per shot, 0.005 ink per shot, drop
radius 13.2 and the weapon id 102 in the damage event all match. So: 4 hits to splat up close,
8 at the end of the range. Damage is full for the first 8 frames of flight, then falls in a
straight line to the minimum 15 frames later (**guess** that it is linear).

Bullet flight, fitted to where 477 recorded shots landed (**capture**, not read from code):
22 units per frame for the 3 straight frames, then horizontal speed x0.76 per frame down to a
floor of 2.0; vertical `vy = vy * 0.85 - 0.545`. On flat ground that lands 132.5 units out on
frame 14 (102 of 189 shots), 141 on frame 18, 148 on frame 21, 169 on frame 32 from a ledge.

The player's hit volume was not found. `damage.py` uses a 14-high capsule of radius 5 (5 high
for a squid) plus the bullet's 2.0. **guess**

## Ink tank

- State field `d1` = tank level 0.0-1.0 (ink object player+0x760, +0x1c; `0x26a12f0`). **RPX**
- Per shot: `mInkConsume` (0.005). Recorded: -5/1024 per 4-frame state while firing. **capture**
- No refill for `mInkRecoverStop` = 20 frames after a shot. Recorded: refill starts 16-20
  frames after the last firing state (39 of 39 bursts). **capture**
- Refill out of ink (human, or squid on bare ground): 1/600 per frame, 10 s for a full tank.
  Recorded: +7/1024 per 4 frames. **capture**
- Refill submerged in own ink: `RecoverFullFrm_Ink` 180 / 139.5 / 99 frames (none/mid/max Ink
  Recovery Up). Recorded: +27.5/1024 per 4 frames = 149 frames; those players wore the starting
  headgear (`GearInfo_Head` id 1 = `InkRecovery_Up`). **data + capture**
- `ConsumeRt_Main` 1.0 / 0.775 / 0.55 scales the per-shot cost (Ink Saver Main). **data**

## Movement speeds (units per frame)

- Walking 0.96 (`MoveVel_Human_Low`), 1.2 / 1.44 with Run Speed Up. **data**
- Walking while firing: `mMoveSpeed` 0.72; recorded median 0.75. **data + capture**
- Swimming in own ink 1.92 (`MoveVel_Stealth_Low`); recorded median 1.92, max 2.07. Heavy
  weapons 1.728. **data + capture**
- Squid out of ink: recorded median about 0.7, up to 1.9 while coasting. No parameter found.

## Player state record fields

Writer `0x26579c8` (player -> net state struct at stack+0xac in `0x2669e80`) and
`0x26a1174` (weapon part); reader `0x2655de4`. Offsets are in the player object.

| field | source | meaning | confidence |
|---|---|---|---|
| px py pz | +0x754 | position; relative to an object when r6 != 0 | RPX |
| r6 | (+0x2e8)->0x1ac | index (1-63) of the object the player stands on, 0 = none. Only seen in the intro and just after a respawn: the spawn point object. Fld_Pivot00: team 0 = 7, team 1 = 6 | RPX + capture |
| a0 a1 a2 | +0x318 | velocity | RPX + capture |
| a3 | +0x304 | 0 or negative, to -2.7; unknown | |
| a4 | +0x30c | always 0 | |
| a5 a6 a7 | +0x3c4.. plus +0x35c.. | small, almost always 0; unknown | |
| v0-v2 | +0x624 | ground normal | RPX + capture |
| w0-w2 | (+0x750)->0x18 | facing | RPX + capture |
| yaw | atan2(+0x19c, +0x1a4) | aim yaw | RPX |
| c | +0x1b8 | always 0; unknown | |
| r8 | +0x5c8 | frames in the air, capped at 255 (the RPX has the name `PlayerNetState::mFrmAir`) | RPX + capture |
| r7 | +0x804 x 100 | special gauge percent, 100 = full | RPX (reader `0x2656558`) |
| d0 | (+0x788)->0x28 | damage taken | RPX |
| d1 | (+0x760)->0x1c | ink tank | RPX + capture |
| r9 | weapon | charge level for chargers (0x1ff = full), else 0 | RPX |
| r13 | +0x8f8 | bits 0-1: respawn counter, +1 at each respawn (`0x2631f28`; seen 0,1,2,3,0); bits 2-4, 5-7, 11-12: three more change counters | RPX + capture |

`r27` bits (27):

| bit | source | meaning | confidence |
|---|---|---|---|
| 0x1 | +0xc4 | unknown, never set in the capture | |
| 0x2 | state id test `0x2631440` | squid form | RPX + capture |
| 0x4, 0x8 | timers +0x1d0, +0x1d4 | trigger timers; 0x4 is set while firing | RPX + capture |
| 0x10, 0x20 | +0xec.., +0xdc | unknown, never set | |
| 0x40, 0x80 | timers +0x4a0, +0x4a8 | shot timers; both set while firing (0xc4 with bit 0x4) | RPX + capture |
| 0x100 | `0x262d4e8` | special weapon active | RPX |
| 0x200 | +0x6f4 == 3 | unknown | |
| 0x400 | +0x7e4 | unknown | |
| 0x800 | +0x585 | squid submerged in own ink: speed 1.92 and the fast refill go with it | RPX + capture |
| 0x3000 | `0x2645d28` | a 2-bit level, 3 in every recorded state | capture |
| 0x1c000 | +0x8a8 | 3 bits. 1 and 5 appear in the air (5 through a whole fall and death), 4 for long stretches on the ground where real players also send type 6 ripple events (feet in own ink?) | capture, meaning guessed |
| 0x60000 | +0x5b0 | 2 bits, 1-3 for a few states around jumps | capture |
| higher | (+0x784)->0xa48/0xa50/0xa58 | special weapon flags; bit 26 a mode flag | RPX |

`r15` bits (15): 0x1, 0x2, 0x4 weapon flags (unknown); **0x8 trigger held**; bits 4-7 sub weapon
state; bits 8-11 weapon mode (1 idle, 0 while firing, for shooters); **bits 12-14 shots fired
modulo 7** (the spread step, same as the bullet event's serial). **RPX + capture**

Typical words: human idle `r27 0x3000 r15 0x100`; firing `0x30c4` / `0x_008`; squid on ground
`0x3002`; swimming `0x3802`. `ink.state_fields()` builds them.

## Module APIs

`damage.py`
- `encode_damage(damage, target, life, weapon_id=102, attacker=own index, ...)`, `decode_damage(payload)`: element 4.
- `encode_player_event(...)`, `decode_player_event(payload)`, `death_event(pos, attacker)`,
  `fall_event(pos)`, `water_event(pos)`, `respawn_event(pos, facing)`: element 3.
  `as_events_dict(payload)` gives the dict `tools/pia/events.py` `encode()` takes.
- `Victim(index, spawn_pos, spawn_facing)`: `on_damage(payload, sender, clock, pos)` and
  `tick(clock)` return `[(element, payload)]` to send; `.dead`, `.just_respawned`,
  `.state_fields()` (d0, r13); `die(clock, pos, PE_DEATH_FALL)` for other deaths.
- `LifeTracker`: `on_player_event(sender, payload, clock)`, `life_of(p)`, `is_dead(p)`.
- `Attacker(index, weapon, lives)`: `fire(pos, vel, clock)` for every bullet event sent,
  `step(clock, targets)` returns element 4 payloads (including the 9.99 finisher),
  `on_player_event(...)`.
- `bullet_path`, `bullet_damage`, `incoming_threat` (lets the bot notice shots coming at it; it
  does not decide damage), `Health`, `Weapon` / `SHOT_FIRST`.

`ink.py`
- `Tank(weapon)`: `shoot()`, `can_shoot()`, `tick(frames, submerged)`, `level`.
- `state_fields(form, firing, shots, ink, damage, respawns, special, air_frames)` -> dict of
  r27, r15, r13, r7, r8, r9, r6, c, d0, d1; `describe(state)` reads them back.
- `ripple_event(pos, vel, team)`: the optional type 6 effect event.
- Speed constants.

How `bot.py` plugs them in:
- `on_event`: host clone, element 4 -> `victim.on_damage(value, sender_index, clock, pos)`;
  element 3 -> `attacker.on_player_event(sender_index, value, clock)`.
- per state: `tank.tick(4, swimming)`, `victim.tick(clock)`, `attacker.step(clock, targets)`
  with `targets = {host_index: {'pos': host position, 'squid': r27 & 2, 'damage': d0}}`; merge
  `ink.state_fields(...)` and `victim.state_fields()` into the state.
- per shot: `tank.shoot()` gates it; `attacker.fire(muzzle, velocity, clock)`.
- send with `p.send_events(0xd1 + p.index, element, [payload])`.

## Bugs fixed in the bot (2026-12-07)

All of these are in `bot.py` / `brain.py` now:

- **Intro `r6`.** Was 7 always. Now the own team's spawn object: `SPAWN_OBJECT` in `bot.py` has
  Fld_Pivot00 (team 0 = 7, team 1 = 6); a team mate's intro state is used when one is seen; with
  neither the bot sends its real spawn position with r6 = 0 (runs d1 and d4 on Fld_SeaPlant00,
  where the real player on team 1 showed object 5; team 0's object there is still unknown).
- **Death event.** Type 0 with the attacker's index from the damage event (was type 2).
- **Hit detection.** `check_hit` is gone; the bot takes the element 4 events aimed at it.
- **Ink.** 0.005 per shot, refill rates from `ink.Tank`.
- **r13.** Starts at 0, counts respawns.
- **Dealing damage.** The bot simulates its own bullets against enemies it has a clear line to
  (`kcl.Ground.blocked`) and sends element 4 with its own index, the target's index and life.
- **Respawn.** 296 frames after the death, type 3 after a splat, type 4 otherwise.
- **Refill.** Below 10% the bot walks to the nearest patch it painted and sits there as a squid
  (`r27 0x3802`) until 90%.

`tools/pia/events.py` decodes element 3 as `x y z fx fy fz value type arg pad` and element 4 as
`damage attacker flags target weapon kind dx dy dz` (+ `life`); it still round-trips the 14,466
records of the 1v1 capture.

## Verified live

Runs d1 to d7, one real copy of the game hosting (station 0), driven by a script that reads the
bot's `--status` file and steers the player at the bot. Evidence is in
`tools/pia/captures/2026-12-07-damage/` (not in git): `<run>p1.log.gz` the game's UDP log,
`<run>bot.log`, `<run>bot.trace.gz`, `<run>.key`, `<run>drive.log`. No screenshots: the screen
was locked.

| run | stage | setup | outcome |
|---|---|---|---|
| d1 | SeaPlant | `--hunt --immortal`, player does not shoot at the bot | bot splats the player 6 times; full match, clean leave |
| d2, d3 | Pivot | `--no-shoot` | faults in the driving script (d3: the game dropped the player for standing still); nothing new |
| d4 | SeaPlant | `--no-shoot` | player splats the bot twice; full match, clean leave |
| d5 | Pivot | one bot, no flags | bot splats the player 4 times, player splats the bot once; full match, clean leave |
| d6 | Pivot | two bots, no flags, one on each team | 9 splats among the three, see 8; full match, clean leave |
| d7 | Pivot | two bots, no flags, both on team 1 | the bots splat the player 6 times, nobody splats a bot; full match, clean leave |

1. **The bot hurts a real player.** After each 0.28 event the player's own state field d0 read
   0.28, 0.55, 0.83 and then it died (d1: `hit station 0: sent damage 0.28 (life 1); it reports
   damage 0.55`). 3 or 4 events per splat; the 9.99 finisher was never needed.
2. **The real console's death event names the bot** once byte 4 is the bot's index. d5, the game's
   own UDP log: `S clone 0xd1 clock 9137 el3 type 0 arg 1 ... pos (152.4, 10.0, 131.9)`; four of
   those. In d1 (byte 4 = 0) all six said `arg 0`.
3. **Life counter.** See above; a wrong life was not tried against the real console.
4. **A real player hurts and splats the bot.** d4: four `el4 damage 0.280 target 1 life 0
   attacker 0` at clock 13493 to 13541, the bot's `el3 type 0 arg 0` at 13541, its type 3 respawn
   at 14139; the next four carried `life 1` and splatted it again. The real console sent no 9.99
   event, so it took the bot's death event. d5: once (death 15652, respawn 16245).
5. **Respawn delay**: 296 frames is what a real console does after a splat, and the game accepted
   the bot's.
6. **Session health**: `HMAC-MD5 check: 12892 ok, 0 bad` in the game's log (d5), the only
   `leave_req` is the bot's own at the end, results exchanged, `left: clones closed True, exit ack
   True, leave response True, disconnect response True`.
7. **Swimming state** was sent in every run (about 40 refills a match). Nothing complained; what
   it looks like on screen was not seen.
8. **Three stations** (d6): bot against bot works the same way (`station 1 was splatted by player
   2 = THE BOT`), and the real player was splatted by the bot on the other team (`arg 2`).
9. **Team mates' start positions** (d7): the two bots on team 1 started at (580, 154, 460) and
   (580, 154, 470) and each saw the other 10 apart. In d6 the bot sharing a team with the real
   player started at (580, 154, 470). Where the real game puts team mates was not compared (a
   real player's first state is about 36 from the point).

Not checked: anything on screen (splat effect, kill notice, whether the swimming bot looks
submerged, whether the intro position looks right); a damage event with a wrong life counter;
the hit volume (the bot's own guess decides its hits, the real console's decides the others);
d0 > 0 on other screens; r6 after a respawn (the bot sends 0); two real consoles splatting each
other with a bot watching; any weapon but the Splattershot Jr.

The bot's aim: it waits 0.5 s after an enemy comes into range (125) with a clear line, then
fires with up to 0.07 rad of error. In d5 it still won four fights of five against the scripted
player. On Fld_Pivot00 the bot's walk grid ends about 490 units short of the other team's spawn.

## What a live test should check (the original list; 1, 3 and 4 are answered above)

1. Stand a real player still and let the bot shoot it: does the player's screen show damage,
   and does it splat after 4 damage events of 0.28 (or the 9.99 finisher)? Expect a type 0
   event from the player with `arg` = the bot's index.
2. Does a bot damage event with the wrong life counter get ignored, and does the counter really
   go up by one per respawn (send after the player's first respawn with life 1)?
3. Let a real player shoot the bot: element 4 events with target = bot index should arrive, one
   per hit; after 4 the bot sends type 0. Does the player's screen show the splat and the kill
   notice, and the bot reappear after the type 4 event?
4. Does the game accept a respawn 296 frames after a type 0 death (it may expect longer after a
   splat than after a fall)? Time a real player's splat to respawn to settle it.
5. Is the hit volume about right (radius 5, height 14)? Compare the hits the host reports on
   the bot with `incoming_threat` on the same bullets.
6. Intro `r6` on a second stage, and whether d0 > 0 shows anything on other screens.
7. A swimming bot: `r27 0x3802`, speed 1.92, own ink under it. Does it look submerged?
