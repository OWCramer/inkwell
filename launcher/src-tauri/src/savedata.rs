//! Splatoon's save.dat: the player's loadout, written by the launcher before each launch.
//!
//! Layout (all big-endian u32 unless noted), mapped by diffing single-field edits:
//! - 0x08: CRC32 of everything from 0x10.
//! - 0x180 / 0x184 / 0x188 / 0x18C: equipped clothes / shoes / head / weapon set ID.
//! - 0x190 / 0x194 / 0x198: gender (0 girl, 1 boy, 2 octoling) / skin tone / eye color.
//! - 0x1A0, 0x31A0, 0x61A0: owned shoes, clothes, head; 256 entries of 0x30 each:
//!   +0 gear ID (-1 = empty), +4 level, +8 unlocked slots (main + subs),
//!   +0x0C..+0x14 three sub abilities (-1 = locked/unknown), +0x24 last-used time
//!   (Unix seconds), +0x28 (u8) "new" flag. The main ability isn't stored: it comes from the gear.
//! - 0x91A0: owned weapons; 128 entries of 0x28: +0 weapon set ID (-1 = empty), +4 -1,
//!   +8/+0x0C two per-weapon constants (see `WEAPON_EXTRA`), +0x1C last-used time, +0x20 new flag.
//! - 0xA5A0 money, 0xA5A4 exp, 0xA5A8 level - 1, 0xA5AC rank, 0xA5B4 sea snails.

use std::path::{Path, PathBuf};

use anyhow::{bail, Context, Result};
use serde::{Deserialize, Serialize};

const SIZE: usize = 53888;
const CRC_AT: usize = 0x08;
const BODY: usize = 0x10;
/// Story flags: a 64-bit big-endian bit set at 0x20 (flag n = bit n), read through the game's
/// flag accessor (2.12.1: 0x021AB428). All the flags below are under 32, so they sit in the low
/// word at 0x24. The game saves the flags it sets, so they're added, never cleared.
const FLAGS_LO: usize = 0x24;
/// First-boot tutorial done (it needs GamePad gyro); the game skips it.
const FLAG_TUTORIAL: u32 = 1 << 0;
/// Lobby intro narration heard. Without it the lobby replays it on every visit.
const FLAG_LOBBY_INTRO: u32 = 1 << 3;
/// "Ranked Battle is open" narration heard. The lobby keeps Ranked locked until it is set.
const FLAG_RANKED_OPEN: u32 = 1 << 11;
/// The level-20 narration heard (would otherwise play at every visit at our level 50).
const FLAG_LEVEL_20: u32 = 1 << 20;
const STORY_FLAGS: u32 = FLAG_TUTORIAL | FLAG_LOBBY_INTRO | FLAG_RANKED_OPEN | FLAG_LEVEL_20;
/// The game's control options (2.12.1: read through 0x021AB3F8): camera sensitivity as an f32
/// in -1..=1 (the menu shows it times 5), then u8 invert up/down, invert left/right, and
/// Motion Controls.
const CAMERA_SPEED: usize = 0x14;
const INVERT_Y: usize = 0x18;
const INVERT_X: usize = 0x19;
const MOTION_CONTROLS: usize = 0x1A;
const EQUIPPED_CLOTHES: usize = 0x180;
const EQUIPPED_SHOES: usize = 0x184;
const EQUIPPED_HEAD: usize = 0x188;
const EQUIPPED_WEAPON: usize = 0x18C;
const GENDER: usize = 0x190;
const SKIN: usize = 0x194;
const EYES: usize = 0x198;
const GEAR_ENTRY: usize = 0x30;
const GEAR_SLOTS: usize = 256;
const OWNED_SHOES: usize = 0x1A0;
const OWNED_CLOTHES: usize = 0x31A0;
const OWNED_HEAD: usize = 0x61A0;
const OWNED_WEAPONS: usize = 0x91A0;
const WEAPON_ENTRY: usize = 0x28;
const WEAPON_SLOTS: usize = 128;
const LEVEL: usize = 0xA5A8;

/// Abilities that can go in a sub slot, by the value the save stores (0..=12).
pub const SUB_ABILITIES: [&str; 13] = [
    "Damage Up", "Defense Up", "Ink Saver (Main)", "Ink Saver (Sub)", "Ink Recovery Up",
    "Run Speed Up", "Swim Speed Up", "Special Charge Up", "Special Duration Up", "Quick Respawn",
    "Special Saver", "Quick Super Jump", "Bomb Range Up",
];
pub const SKIN_TONES: u32 = 7;
pub const EYE_COLORS: u32 = 7;

/// A fresh save (starter gear, nothing played), used when the player has none yet.
const NEW_SAVE: &[u8] = include_bytes!("../resources/new-save.dat");

include!("savedata_weapons.rs");

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct GearPick {
    pub id: u32,
    /// Sub abilities, indexes into `SUB_ABILITIES`.
    pub subs: [u32; 3],
}

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Loadout {
    pub weapon: u32,
    pub head: GearPick,
    pub clothes: GearPick,
    pub shoes: GearPick,
    /// 0 girl, 1 boy.
    pub gender: u32,
    pub skin: u32,
    pub eyes: u32,
}

impl Default for Loadout {
    fn default() -> Self {
        // The starter kit, with a sensible spread of sub abilities.
        let pick = |subs| GearPick { id: 1, subs };
        Self {
            weapon: 1010,
            head: pick([4, 6, 9]),
            clothes: pick([2, 7, 5]),
            shoes: pick([6, 1, 11]),
            gender: 0,
            skin: 0,
            eyes: 0,
        }
    }
}

impl Loadout {
    pub fn validate(&self) -> Result<()> {
        if self.gender > 1 {
            bail!("unknown gender {}", self.gender);
        }
        if self.skin >= SKIN_TONES || self.eyes >= EYE_COLORS {
            bail!("unknown skin tone or eye color");
        }
        for g in [&self.head, &self.clothes, &self.shoes] {
            if g.subs.iter().any(|&s| s as usize >= SUB_ABILITIES.len()) {
                bail!("unknown sub ability");
            }
        }
        Ok(())
    }
}

fn get(d: &[u8], at: usize) -> u32 {
    u32::from_be_bytes(d[at..at + 4].try_into().unwrap())
}
fn put(d: &mut [u8], at: usize, v: u32) {
    d[at..at + 4].copy_from_slice(&v.to_be_bytes());
}
const EMPTY: u32 = u32::MAX;

fn check(d: &[u8]) -> Result<()> {
    if d.len() != SIZE {
        bail!("save.dat is {} bytes; expected {SIZE} (unsupported game version?)", d.len());
    }
    if get(d, CRC_AT) != crc32fast::hash(&d[BODY..]) {
        bail!("save.dat checksum doesn't match; leaving it alone");
    }
    Ok(())
}

/// Find `id` in an owned-items table, or claim the first empty slot for it.
/// Returns the entry offset and whether it was newly added.
fn slot(d: &[u8], base: usize, stride: usize, count: usize, id: u32) -> Result<(usize, bool)> {
    let mut free = None;
    for i in 0..count {
        let at = base + i * stride;
        match get(d, at) {
            v if v == id => return Ok((at, false)),
            EMPTY if free.is_none() => free = Some(at),
            _ => {}
        }
    }
    free.map(|at| (at, true)).context("inventory is full")
}

fn own_gear(d: &mut [u8], base: usize, pick: &GearPick) -> Result<()> {
    let (at, _) = slot(d, base, GEAR_ENTRY, GEAR_SLOTS, pick.id)?;
    d[at..at + GEAR_ENTRY].fill(0);
    put(d, at, pick.id);
    put(d, at + 4, 4); // level 4: all slots open
    put(d, at + 8, 4); // main + 3 subs
    for (i, s) in pick.subs.iter().enumerate() {
        put(d, at + 0x0C + 4 * i, *s);
    }
    Ok(())
}

fn own_weapon(d: &mut [u8], id: u32) -> Result<()> {
    let (at, added) = slot(d, OWNED_WEAPONS, WEAPON_ENTRY, WEAPON_SLOTS, id)?;
    if added {
        let (a, b) = WEAPON_EXTRA.iter().find(|w| w.0 == id).map(|w| (w.1, w.2)).unwrap_or((0, 0));
        d[at..at + WEAPON_ENTRY].fill(0);
        put(d, at, id);
        put(d, at + 4, EMPTY);
        put(d, at + 8, a);
        put(d, at + 0x0C, b);
    }
    Ok(())
}

/// The game options the launcher sets, from its control settings.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Options {
    pub motion: bool,
    /// -5..=5, as the game's menu shows it.
    pub sensitivity: f32,
    pub invert_y: bool,
    pub invert_x: bool,
}

impl Default for Options {
    fn default() -> Self {
        Self { motion: false, sensitivity: 0.0, invert_y: false, invert_x: false }
    }
}

impl From<&crate::controls::ControlSettings> for Options {
    fn from(c: &crate::controls::ControlSettings) -> Self {
        Self { motion: c.motion, sensitivity: c.aim_sensitivity, invert_y: c.invert_y, invert_x: c.invert_x }
    }
}

/// Equip `l` in save data `d` (in place), adding the items to the inventory if needed, and
/// set the game's control options.
pub fn apply(d: &mut [u8], l: &Loadout, o: &Options) -> Result<()> {
    l.validate()?;
    check(d)?;
    own_weapon(d, l.weapon)?;
    own_gear(d, OWNED_HEAD, &l.head)?;
    own_gear(d, OWNED_CLOTHES, &l.clothes)?;
    own_gear(d, OWNED_SHOES, &l.shoes)?;
    put(d, EQUIPPED_WEAPON, l.weapon);
    put(d, EQUIPPED_HEAD, l.head.id);
    put(d, EQUIPPED_CLOTHES, l.clothes.id);
    put(d, EQUIPPED_SHOES, l.shoes.id);
    put(d, GENDER, l.gender);
    put(d, SKIN, l.skin);
    put(d, EYES, l.eyes);
    // Battles only: everyone is max level, so no gear or mode is locked behind progress.
    put(d, LEVEL, 49);
    // Skip the tutorial (it needs gyro, and re-equips the starter gear when it ends) and the
    // lobby's one-time narrations, which also unlock Ranked. Keep the flags the game set itself.
    put(d, FLAGS_LO, get(d, FLAGS_LO) | STORY_FLAGS);
    let speed = (o.sensitivity.clamp(-5.0, 5.0) * 2.0).round() / 10.0;
    put(d, CAMERA_SPEED, speed.to_bits());
    d[INVERT_Y] = o.invert_y as u8;
    d[INVERT_X] = o.invert_x as u8;
    d[MOTION_CONTROLS] = o.motion as u8;
    let crc = crc32fast::hash(&d[BODY..]);
    put(d, CRC_AT, crc);
    Ok(())
}

/// Splatoon's title IDs (US, EU, JP) → save folder under mlc01/usr/save/00050000.
const TITLES: [&str; 3] = ["10176900", "10176a00", "10162b00"];

pub fn save_path(mlc: &Path, title: &str, persistent_id: u32) -> PathBuf {
    mlc.join("usr/save/00050000").join(title).join(format!("user/{persistent_id:08x}/save.dat"))
}

/// Write the loadout into the player's save for every region they have one for. With no save
/// yet, start one from a fresh save in every region's folder: the game reads only its own.
pub fn write_loadout(mlc: &Path, persistent_id: u32, l: &Loadout, o: &Options) -> Result<()> {
    let paths: Vec<PathBuf> = TITLES.iter().map(|t| save_path(mlc, t, persistent_id)).collect();
    let existing: Vec<&PathBuf> = paths.iter().filter(|p| p.exists()).collect();
    if existing.is_empty() {
        let mut d = NEW_SAVE.to_vec();
        apply(&mut d, l, o)?;
        for p in &paths {
            write_atomic(p, &d)?;
        }
        return Ok(());
    }
    for path in existing {
        let mut d = std::fs::read(path)?;
        apply(&mut d, l, o).with_context(|| format!("{}", path.display()))?;
        write_atomic(path, &d)?;
    }
    Ok(())
}

fn write_atomic(path: &Path, bytes: &[u8]) -> Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let tmp = path.with_extension("dat.tmp");
    std::fs::write(&tmp, bytes)?;
    std::fs::rename(&tmp, path)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn template_is_a_valid_fresh_save() {
        check(NEW_SAVE).unwrap();
        assert_eq!(get(NEW_SAVE, EQUIPPED_WEAPON), 1010);
        assert_eq!(get(NEW_SAVE, OWNED_WEAPONS), 1010);
    }

    #[test]
    fn apply_matches_splathex_layout() {
        let mut d = NEW_SAVE.to_vec();
        let l = Loadout {
            weapon: 1020, // Splash-o-matic
            head: GearPick { id: 25002, subs: [2, 1, 3] },
            clothes: GearPick { id: 27000, subs: [0, 0, 0] },
            shoes: GearPick { id: 27000, subs: [12, 11, 10] },
            gender: 1,
            skin: 3,
            eyes: 4,
        };
        apply(&mut d, &l, &Options::default()).unwrap();
        check(&d).unwrap();
        // Equipped and look: offsets from SplatHeX single-field edits.
        assert_eq!(get(&d, 0x18C), 1020);
        assert_eq!(get(&d, 0x188), 25002);
        assert_eq!(get(&d, 0x180), 27000);
        assert_eq!(get(&d, 0x184), 27000);
        assert_eq!((get(&d, 0x190), get(&d, 0x194), get(&d, 0x198)), (1, 3, 4));
        // Tutorial marked done (from a save diffed before/after the tutorial, checked in-game).
        assert_eq!(get(&d, 0x24), 0x0010_0809);
        // New weapon goes in the second slot, with SplatHeX's per-weapon values.
        assert_eq!((get(&d, 0x91C8), get(&d, 0x91CC), get(&d, 0x91D0), get(&d, 0x91D4)), (1020, EMPTY, 1, 4));
        // New hat goes in the second head slot: level 4, 4 slots, the chosen subs.
        let h = 0x61A0 + 0x30;
        assert_eq!((get(&d, h), get(&d, h + 4), get(&d, h + 8)), (25002, 4, 4));
        assert_eq!((get(&d, h + 0xC), get(&d, h + 0x10), get(&d, h + 0x14)), (2, 1, 3));
        // Re-applying is stable (no duplicate entries).
        let once = d.clone();
        apply(&mut d, &l, &Options::default()).unwrap();
        assert_eq!(d, once);
    }

    #[test]
    fn sets_control_options() {
        let mut d = NEW_SAVE.to_vec();
        assert_eq!(d[MOTION_CONTROLS], 1, "a fresh save has motion controls on");
        let o = Options { motion: false, sensitivity: 3.5, invert_y: true, invert_x: false };
        apply(&mut d, &Loadout::default(), &o).unwrap();
        assert_eq!(&d[0x18..0x1B], &[1, 0, 0]);
        assert_eq!(f32::from_bits(get(&d, CAMERA_SPEED)), 0.7);
        let o = Options { motion: true, sensitivity: -9.0, ..o };
        apply(&mut d, &Loadout::default(), &o).unwrap();
        assert_eq!(d[MOTION_CONTROLS], 1);
        assert_eq!(f32::from_bits(get(&d, CAMERA_SPEED)), -1.0);
        check(&d).unwrap();
    }

    #[test]
    fn keeps_flags_the_game_saved() {
        let mut d = NEW_SAVE.to_vec();
        put(&mut d, FLAGS_LO, 1 << 21); // e.g. a prompt the player already answered
        put(&mut d, 0x20, 1); // flag 32
        let crc = crc32fast::hash(&d[BODY..]);
        put(&mut d, CRC_AT, crc);
        apply(&mut d, &Loadout::default(), &Options::default()).unwrap();
        assert_eq!(get(&d, FLAGS_LO), (1 << 21) | STORY_FLAGS);
        assert_eq!(get(&d, 0x20), 1);
        apply(&mut d, &Loadout::default(), &Options::default()).unwrap();
        assert_eq!(get(&d, FLAGS_LO), (1 << 21) | STORY_FLAGS);
        check(&d).unwrap();
    }

    #[test]
    fn starter_gear_gets_unlocked_slots() {
        let mut d = NEW_SAVE.to_vec();
        apply(&mut d, &Loadout::default(), &Options::default()).unwrap();
        let h = OWNED_HEAD; // starter hat stays in slot 0
        assert_eq!((get(&d, h), get(&d, h + 4), get(&d, h + 8)), (1, 4, 4));
        assert_eq!(get(&d, h + 0xC), 4);
    }

    #[test]
    fn writes_new_saves_then_updates_them() {
        let dir = std::env::temp_dir().join(format!("inkwell-save-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut l = Loadout::default();
        write_loadout(&dir, 0x8000_0001, &l, &Options::default()).unwrap();
        for t in TITLES {
            check(&std::fs::read(save_path(&dir, t, 0x8000_0001)).unwrap()).unwrap();
        }
        l.weapon = 4030;
        write_loadout(&dir, 0x8000_0001, &l, &Options::default()).unwrap();
        let d = std::fs::read(save_path(&dir, "10176a00", 0x8000_0001)).unwrap();
        assert_eq!(get(&d, EQUIPPED_WEAPON), 4030);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn refuses_foreign_files() {
        let mut d = NEW_SAVE.to_vec();
        d[0x200] ^= 1; // checksum no longer matches
        assert!(apply(&mut d, &Loadout::default(), &Options::default()).is_err());
        let mut short = vec![0u8; 100];
        assert!(apply(&mut short, &Loadout::default(), &Options::default()).is_err());
    }
}

