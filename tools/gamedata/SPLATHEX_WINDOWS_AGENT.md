You are helping map the Splatoon 1 (Wii U) save file layout. Use the SplatHeX save editor as a
black box: load one save, change exactly one thing, save under a new name, repeat. I will compare the
files byte by byte on another machine. Do not try to decompile or reverse-engineer SplatHeX.

## Safety
- SplatHeX is an old (2019), obfuscated .NET program from the internet. Run it inside Windows Sandbox
  if available (Windows Pro/Enterprise: "Windows Sandbox" optional feature). If Sandbox isn't available,
  stop and ask me before running it on the host.
- Never edit the live game save. Work only on copies.
- Don't run anything else from the download, and don't let SplatHeX update itself or go online.

## Setup
1. Download https://raw.githubusercontent.com/Leanny/leanny.github.io/master/SplatHeX.zip
   (14,077,828 bytes) into a new empty folder, e.g. `C:\splathex-work\app`, and unzip it there.
   It contains a single SplatHeX.exe (needs .NET Framework 4.6.1+, built into Windows 10/11).
2. Copy the base save into `C:\splathex-work\base\save.dat` from:
   `%APPDATA%\gg.inkwell.launcher\runtime\portable\mlc01\usr\save\00050000\10176900\user\80000001\save.dat`
   (if missing, try 10176a00 or 10162b00 instead of 10176900). Don't modify this copy.
3. Make an output folder `C:\splathex-work\out`.

## The edits
For EACH item below: open the base save in SplatHeX fresh (never chain edits), make only that one
change, save, and write the result to `out\<name>.dat`. If SplatHeX can't do an item, skip it and
note it. Pick the exact items named; if a name isn't offered, pick the closest and record what you picked.

| file name | change |
|---|---|
| 00_resave.dat | open and save with no changes |
| 01_weapon_splashomatic.dat | equipped weapon -> Splash-o-matic |
| 02_weapon_e3k.dat | equipped weapon -> E-liter 3K (any variant offered; record which) |
| 03_own_all_weapons.dat | unlock/own all weapons (if there's a button for it) |
| 04_own_one_weapon.dat | add exactly one owned weapon: Splattershot (not equipped) |
| 05_head_gear.dat | equipped headgear -> any non-starter hat; record its name |
| 06_clothes_gear.dat | equipped clothing -> any non-starter shirt; record its name |
| 07_shoes_gear.dat | equipped shoes -> any non-starter shoes; record its name |
| 08_add_one_head.dat | add one owned hat to the inventory (not equipped); record name |
| 09_head_main_ability.dat | change the main ability of the equipped hat; record old/new |
| 10_head_sub_abilities.dat | set the equipped hat's 3 sub-ability slots to 3 different abilities; record them |
| 11_head_stars.dat | change the equipped hat's star/rarity or sub-slot count, if editable |
| 12_gender.dat | toggle gender (girl/boy); record new value |
| 13_skin.dat | change skin tone; record which (by position in the list, first = 0) |
| 14_eyes.dat | change eye color; record which (by position, first = 0) |
| 15_level.dat | player level -> 20 |
| 16_exp.dat | experience -> 1234 (or any distinctive value; record it) |
| 17_money.dat | money -> 123456 |
| 18_snails.dat | Super Sea Snails -> 42 |
| 19_rank.dat | ranked rank (Udemae) -> A (record value) |
| 20_all_gear.dat | unlock/own all gear (if there's a button for it) |

## Report back
1. Zip `C:\splathex-work\out` (all .dat files) plus a `notes.txt` that lists, for every file, exactly
   what was changed (names and values as shown in SplatHeX, and list positions where relevant), and
   anything skipped and why.
2. Also put the SplatHeX version shown in its title/about box in notes.txt.
3. Give me the zip. Don't upload it anywhere else.
4. When done, close SplatHeX and delete `C:\splathex-work\app` (or close the Sandbox).
