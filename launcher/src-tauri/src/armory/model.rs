//! 3D models for the armory: converts the game's BFRES models (from the player's own dump)
//! to GLB (binary glTF 2.0) on first request and caches the result on disk.
//!
//! Nothing from the game is bundled: every model is read from the dump the player
//! supplied (through [`GameFs`]) and written only to the cache folder given.
//!
//! - Items: [`item_glb_path`] (weapon / sub / special / head / clothes / shoes by catalog
//!   key or id) converts on first request.
//! - The player character: [`write_previews`] writes `palette.json` and
//!   `character/girl.glb` / `boy.glb` into the armory cache folder; [`character_glb_path`]
//!   builds a character wearing given gear, [`gear_on_character_glb_path`] gives one gear
//!   item already placed on the character (to add next to `girl.glb`/`boy.glb`).

#[path = "model_bfres.rs"]
pub(crate) mod bfres;
#[path = "model_character.rs"]
pub(crate) mod character;
#[path = "model_convert.rs"]
pub(crate) mod convert;
#[path = "model_glb.rs"]
pub(crate) mod glb;
#[path = "model_texture.rs"]
pub(crate) mod texture;

pub use character::{CharacterRequest, Palette, Pose, character_glb, gear_on_character_glb, palette};

use anyhow::{Context, Result, anyhow, bail};
use std::path::{Path, PathBuf};

use crate::gamefs::{Byml, GameFs, Sarc};

/// Bumped whenever the converter's output changes, so old cache entries are not reused.
pub const CONVERTER_VERSION: u32 = 1;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub enum ItemKind {
    Head,
    Clothes,
    Shoes,
    /// A weapon set (catalog key like `Shot_First00`, or its id): its main weapon's model.
    Weapon,
    /// A sub weapon by internal name (e.g. `Bomb_Throw`) or id.
    Sub,
    /// A special weapon by internal name (e.g. `SuperShot`) or id.
    Special,
}

impl ItemKind {
    pub fn parse(s: &str) -> Option<Self> {
        Some(match s {
            "head" => Self::Head,
            "clothes" => Self::Clothes,
            "shoes" => Self::Shoes,
            "weapon" => Self::Weapon,
            "sub" => Self::Sub,
            "special" => Self::Special,
            _ => return None,
        })
    }
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Head => "head",
            Self::Clothes => "clothes",
            Self::Shoes => "shoes",
            Self::Weapon => "weapon",
            Self::Sub => "sub",
            Self::Special => "special",
        }
    }
    pub fn is_gear(self) -> bool {
        matches!(self, Self::Head | Self::Clothes | Self::Shoes)
    }
}

/// Which body a model is for (the Loadout type's gender: 0 = girl, 1 = boy). Gear that is
/// not unisex has one model per body (`_F` for the girl, `_M` for the boy).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Default)]
pub enum Body {
    #[default]
    Girl,
    Boy,
}

impl Body {
    pub fn from_gender(g: u8) -> Self {
        if g == 1 { Body::Boy } else { Body::Girl }
    }
    pub fn as_str(self) -> &'static str {
        match self {
            Body::Girl => "girl",
            Body::Boy => "boy",
        }
    }
    fn suffix(self) -> &'static str {
        match self {
            Body::Girl => "_F",
            Body::Boy => "_M",
        }
    }
    /// The character model: Player00 is the girl, Player01 the boy.
    pub(crate) fn player(self) -> &'static str {
        match self {
            Body::Girl => "Player00",
            Body::Boy => "Player01",
        }
    }
}

/// Where a model lives in the dump.
#[derive(Clone, Debug, PartialEq, Eq, Default)]
pub struct ModelSource {
    /// Candidate files, first found wins: (path in the title, .szs inside it if a pack).
    pub files: Vec<(String, Option<String>)>,
    /// The FMDL inside the BFRES (None = the first one).
    pub model: Option<String>,
    /// Gear only: whether the game hides the hair / ears, and which body part (`HideBody`).
    pub hide_hair: bool,
    pub hide_ears: bool,
    pub hide_body: String,
}

pub(crate) fn mush(fs: &GameFs, name: &str) -> Result<Byml> {
    let pack = fs.sarc("content/Pack/Static.pack")?;
    let want = format!("Mush/{name}.byaml");
    Byml::parse(pack.get(&want).ok_or_else(|| anyhow!("{want} not in Static.pack"))?)
}

fn find_row<'a>(table: &'a Byml, key: &str) -> Option<&'a Byml> {
    let id: Option<i64> = key.parse().ok();
    table.as_array().iter().find(|r| r.str("Name") == key || (id.is_some() && r.get("Id").and_then(Byml::as_int) == id))
}

/// Maps a catalog key (or numeric id) to the model that shows it.
///
/// - Head/Clothes/Shoes: the gear's `Name` in `Mush/GearInfo_{Head,Clothes,Shoes}.byaml`
///   (e.g. `CAP000`) -> `ModelName` (`Hed_CAP000`) -> `content/Model/Hed_CAP000.szs`, or
///   `Hed_CAP000_F/_M.szs` when `IsUnisex` is 0 (hero gear: `Model/<name>.szs` inside
///   `content/Pack/Obj.pack`).
/// - Weapon: `Mush/WeaponSet.byaml` `Name` (`Shot_Normal01`) -> `Main` (`Shot_Normal_01`)
///   -> `Mush/WeaponInfo_Main.byaml` -> `ArcName` (the .szs) and `ModelName` (the FMDL in
///   it, e.g. `Wmn_Shot_Normal_Cstm`). The .szs is `content/Model/<Arc>.szs` (where the
///   update puts its weapons) or else `Model/<Arc>.szs` inside `content/Pack/Weapon.pack`.
/// - Sub/Special: `WeaponInfo_Sub/Special` `Name` -> `ArcName`, found the same way.
pub fn resolve(fs: &GameFs, kind: ItemKind, key: &str, body: Body) -> Result<ModelSource> {
    let weapon = |arc: &str, model: Option<String>| ModelSource {
        files: vec![
            (format!("content/Model/{arc}.szs"), None),
            ("content/Pack/Weapon.pack".into(), Some(format!("Model/{arc}.szs"))),
        ],
        model,
        ..Default::default()
    };
    let model_name = |r: &Byml| Some(r.str("ModelName")).filter(|s| !s.is_empty()).map(String::from);
    match kind {
        ItemKind::Head | ItemKind::Clothes | ItemKind::Shoes => {
            let table = match kind {
                ItemKind::Head => "GearInfo_Head",
                ItemKind::Clothes => "GearInfo_Clothes",
                _ => "GearInfo_Shoes",
            };
            let t = mush(fs, table)?;
            let g = find_row(&t, key).ok_or_else(|| anyhow!("{key} not in {table}"))?;
            let model = model_name(g).ok_or_else(|| anyhow!("{key} has no model"))?;
            let flag = |k: &str| g.get(k).and_then(Byml::as_int).unwrap_or(0) != 0;
            let unisex = g.get("IsUnisex").and_then(Byml::as_int).unwrap_or(1) != 0;
            let name = if unisex { model } else { format!("{model}{}", body.suffix()) };
            Ok(ModelSource {
                // Hero gear (MSN000) lives in Obj.pack instead of content/Model.
                files: vec![
                    (format!("content/Model/{name}.szs"), None),
                    ("content/Pack/Obj.pack".into(), Some(format!("Model/{name}.szs"))),
                ],
                model: None,
                hide_hair: flag("IsHideHair"),
                hide_ears: flag("IsHideEar"),
                hide_body: g.str("HideBody").to_string(),
            })
        }
        ItemKind::Weapon => {
            let sets = mush(fs, "WeaponSet")?;
            let main = find_row(&sets, key).map(|s| s.str("Main")).filter(|m| !m.is_empty()).ok_or_else(|| anyhow!("{key} not in WeaponSet"))?;
            let mains = mush(fs, "WeaponInfo_Main")?;
            let m = find_row(&mains, main).ok_or_else(|| anyhow!("{main} not in WeaponInfo_Main"))?;
            let arc = Some(m.str("ArcName")).filter(|s| !s.is_empty()).ok_or_else(|| anyhow!("{main} has no ArcName"))?;
            Ok(weapon(arc, model_name(m)))
        }
        ItemKind::Sub | ItemKind::Special => {
            let table = if kind == ItemKind::Sub { "WeaponInfo_Sub" } else { "WeaponInfo_Special" };
            let t = mush(fs, table)?;
            let s = find_row(&t, key).ok_or_else(|| anyhow!("{key} not in {table}"))?;
            // Some specials (Kraken) leave ArcName empty but still have Wsp_<Name>.szs;
            // others (Bubbler, Bomb Rush, Echolocator) have no model of their own.
            let prefix = if kind == ItemKind::Sub { "Wsb_" } else { "Wsp_" };
            let arc = match s.str("ArcName") {
                "" => format!("{prefix}{}", s.str("Name")),
                a => a.to_string(),
            };
            Ok(weapon(&arc, model_name(s)))
        }
    }
}

/// The BFRES bytes for a model source.
pub fn read_bfres(fs: &GameFs, src: &ModelSource) -> Result<Vec<u8>> {
    for (file, entry) in &src.files {
        let Some(bytes) = fs.try_read(file)? else { continue };
        let szs = match entry {
            None => bytes,
            Some(e) => match Sarc::parse(&bytes)?.get(e) {
                Some(d) => d.to_vec(),
                None => continue,
            },
        };
        return szs_bfres(&szs).with_context(|| file.clone());
    }
    bail!("model not found in the game files ({})", src.files.first().map(|f| f.0.as_str()).unwrap_or(""))
}

/// The .bfres inside a model .szs (or the bytes themselves if already a BFRES).
pub fn szs_bfres(szs: &[u8]) -> Result<Vec<u8>> {
    let d = crate::gamefs::yaz0(szs)?;
    if d.starts_with(b"FRES") {
        return Ok(d);
    }
    let sarc = Sarc::parse(&d)?;
    sarc.iter()
        .find(|(n, d)| n.ends_with(".bfres") || d.starts_with(b"FRES"))
        .map(|(_, d)| d.to_vec())
        .ok_or_else(|| anyhow!("no .bfres in the archive"))
}

/// Converts one model of a BFRES to GLB bytes (the first model if `model` is None).
pub fn bfres_to_glb(bfres_bytes: &[u8], model: Option<&str>) -> Result<Vec<u8>> {
    let b = bfres::parse(bfres_bytes)?;
    let m = convert::pick_model(&b, model)?;
    let mut builder = glb::GlbBuilder::default();
    convert::convert_model(&b, m, &mut builder, &convert::Hooks::default())?;
    if builder.primitives.is_empty() {
        bail!("model {} has no drawable shapes", m.name);
    }
    Ok(builder.build())
}

/// Names of the models (FMDL) in a BFRES.
pub fn model_names(bfres_bytes: &[u8]) -> Result<Vec<String>> {
    Ok(bfres::parse(bfres_bytes)?.models.into_iter().map(|m| m.name).collect())
}

fn safe(s: &str) -> String {
    s.chars().map(|c| if c.is_ascii_alphanumeric() || c == '_' || c == '-' { c } else { '_' }).collect()
}

/// Writes `bytes` to `path` atomically (temp file + rename).
pub(crate) fn write_atomic(path: &Path, bytes: &[u8]) -> Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let tmp = path.with_extension(format!("tmp{}", std::process::id()));
    std::fs::write(&tmp, bytes)?;
    std::fs::rename(&tmp, path)?;
    Ok(())
}

fn cached(path: PathBuf, make: impl FnOnce() -> Result<Vec<u8>>) -> Result<PathBuf> {
    if !path.is_file() {
        write_atomic(&path, &make()?)?;
    }
    Ok(path)
}

/// Path (relative to the armory cache folder) of an item's GLB. Only plain names, so the
/// `armory` scheme can serve it.
pub fn item_rel_path(kind: ItemKind, key: &str, body: Body) -> String {
    let name = if kind.is_gear() { format!("{}_{}", safe(key), body.as_str()) } else { safe(key) };
    format!("models/{}/{name}.glb", kind.as_str())
}

/// The cached GLB of an item, converted on first request. `cache_dir` is the armory cache
/// folder of the dump in use (`Armory::cache_dir`), which is already per dump and per
/// extractor version.
pub fn item_glb_path(fs: &GameFs, cache_dir: &Path, kind: ItemKind, key: &str, body: Body) -> Result<PathBuf> {
    cached(cache_dir.join(item_rel_path(kind, key, body)), || {
        let src = resolve(fs, kind, key, body)?;
        let bfres_bytes = read_bfres(fs, &src)?;
        bfres_to_glb(&bfres_bytes, src.model.as_deref()).with_context(|| format!("converting {key}"))
    })
}

/// Path (relative to the armory cache folder) of a gear item placed on the character.
pub fn gear_on_character_rel_path(kind: ItemKind, key: &str, body: Body) -> String {
    format!("models/on-{}/{}_{}.glb", body.as_str(), kind.as_str(), safe(key))
}

/// The cached GLB of one gear item posed on the character (same space and pose as
/// `character/girl.glb` / `boy.glb`), converted on first request.
pub fn gear_on_character_glb_path(fs: &GameFs, cache_dir: &Path, kind: ItemKind, key: &str, body: Body) -> Result<PathBuf> {
    cached(cache_dir.join(gear_on_character_rel_path(kind, key, body)), || gear_on_character_glb(fs, body, kind, key))
}

/// The cached GLB of a character wearing gear, with skin and eyes coloured, built on first
/// request.
pub fn character_glb_path(fs: &GameFs, cache_dir: &Path, req: &CharacterRequest) -> Result<PathBuf> {
    cached(cache_dir.join(format!("models/character/{}.glb", req.cache_name())), || character_glb(fs, req))
}

/// Writes the character previews the armory view picks up into `cache_dir`:
/// `palette.json` ({"skinTones": ["#rrggbb" x7], "eyeColors": [x7]}, indexed like the save)
/// and `character/girl.glb`, `character/boy.glb` (no gear, standing; skin and eye colours
/// are for the viewer to set, see the `character` module).
pub fn write_previews(fs: &GameFs, cache_dir: &Path) -> Result<()> {
    let pal = palette(fs)?;
    let hex = |c: &[u8; 3]| format!("#{:02x}{:02x}{:02x}", c[0], c[1], c[2]);
    let json = serde_json::json!({
        "skinTones": pal.skin_tones.iter().map(hex).collect::<Vec<_>>(),
        "eyeColors": pal.eye_colors.iter().map(hex).collect::<Vec<_>>(),
    });
    for body in [Body::Girl, Body::Boy] {
        let req = CharacterRequest { body, ..Default::default() };
        let glb = character_glb(fs, &req).with_context(|| format!("building the {} model", body.as_str()))?;
        write_atomic(&cache_dir.join("character").join(format!("{}.glb", body.as_str())), &glb)?;
    }
    write_atomic(&cache_dir.join("palette.json"), &serde_json::to_vec(&json)?)?;
    Ok(())
}

#[cfg(test)]
#[path = "model_tests.rs"]
mod tests;
