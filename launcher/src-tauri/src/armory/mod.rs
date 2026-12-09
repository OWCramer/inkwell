//! The armory: pictures of weapons, gear and abilities for the loadout screen, taken from
//! the player's own game files. Nothing from the game ships with the launcher.
//!
//! The first time a dump (plus update) is seen, a background thread reads the game's item
//! tables and icon textures and writes PNGs to a cache in the app's data folder:
//!
//! ```text
//! <app data>/armory/<key>/       key: hash of the dump's paths, sizes and versions
//!   icons/Wst_Shot_Long00.png    weapons (Wst_), subs (Wsb_), specials (Wsp_),
//!   icons/Hed_CAP000.png ...     gear (Hed_/Clt_/Shs_), abilities (their internal name)
//!   index.json                   what maps to which icon; written last, marks it complete
//!   palette.json                 (optional, from the character model side) skin/eye colours
//!   character/girl.glb, boy.glb  (optional, from the character model side) 3D previews
//! ```
//!
//! The webview loads them through the `armory` URI scheme (see [`url_for`]), which only
//! serves files from the current cache folder.
//!
//! Other code that derives data from the dump (e.g. 3D models) can share the same folder:
//! [`Armory::cache_dir`] gives it for the current dump.

pub mod bflim;
pub mod gx2;
pub mod model;

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::gamefs::{self, Byml, GameFs, Sarc, msbt};

/// Bump when the extraction output changes, so old caches are rebuilt.
const EXTRACTOR_VERSION: u32 = 2; // 2: character previews (palette.json, character/*.glb)

/// URI scheme the webview loads armory files from.
pub const SCHEME: &str = "armory";

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Serialize, Clone, Copy, Debug, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub enum ArmoryState {
    /// Icons are in the cache.
    Ready,
    /// Reading the game files in the background; an `armory` event follows when done.
    Extracting,
    /// No dump chosen yet, or it couldn't be read (see `message`).
    Unavailable,
}

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Serialize, Clone, Debug, Default, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct WeaponIcons {
    pub main: Option<String>,
    pub sub: Option<String>,
    pub special: Option<String>,
}

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Serialize, Clone, Debug, Default, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct GearIcons {
    pub head: BTreeMap<u32, String>,
    pub clothes: BTreeMap<u32, String>,
    pub shoes: BTreeMap<u32, String>,
}

/// 3D character previews (glTF binary URLs), filled in by the character model side.
#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Serialize, Clone, Debug, Default, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct CharacterPreview {
    pub girl: Option<String>,
    pub boy: Option<String>,
}

/// Pictures for the loadout screen. Every URL loads in the webview as-is.
#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Serialize, Clone, Debug, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct ArmoryView {
    pub state: ArmoryState,
    /// Why the armory is unavailable, for players.
    pub message: Option<String>,
    /// By weapon set id (as in the catalog and the save).
    pub weapons: BTreeMap<u32, WeaponIcons>,
    /// By gear id, per slot.
    pub gear: GearIcons,
    /// By English ability name (as in the catalog and `SUB_ABILITIES`).
    pub abilities: BTreeMap<String, String>,
    /// Items the game tables list but that have no icon in this dump.
    pub missing: Vec<String>,
    /// The game's skin tones and eye colours as "#rrggbb", indexed like the save (and the
    /// catalog's names); null until known.
    pub skin_tones: Option<Vec<String>>,
    pub eye_colors: Option<Vec<String>>,
    /// 3D character previews; null until available.
    pub character: Option<CharacterPreview>,
}

impl ArmoryView {
    fn empty(state: ArmoryState, message: Option<String>) -> Self {
        ArmoryView {
            state,
            message,
            weapons: BTreeMap::new(),
            gear: GearIcons::default(),
            abilities: BTreeMap::new(),
            missing: Vec::new(),
            skin_tones: None,
            eye_colors: None,
            character: None,
        }
    }
}

/// What the extraction wrote: icon file names (in `icons/`) per item.
#[derive(Serialize, Deserialize, Clone, Debug, Default, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct Index {
    pub game_version: u32,
    pub weapons: BTreeMap<u32, IndexWeapon>,
    pub head: BTreeMap<u32, String>,
    pub clothes: BTreeMap<u32, String>,
    pub shoes: BTreeMap<u32, String>,
    /// English ability name -> icon file.
    pub abilities: BTreeMap<String, String>,
    pub missing: Vec<String>,
}

#[derive(Serialize, Deserialize, Clone, Debug, Default, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct IndexWeapon {
    pub main: Option<String>,
    pub sub: Option<String>,
    pub special: Option<String>,
}

/// Optional palette.json written by the character model side.
#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct Palette {
    skin_tones: Vec<String>,
    eye_colors: Vec<String>,
}

/// Where the icons of one dump would live: a folder under `root` named after the sources.
pub fn cache_key(sources: &[PathBuf]) -> String {
    let mut h = Sha256::new();
    h.update(format!("armory v{EXTRACTOR_VERSION}\n"));
    for s in sources {
        let meta = std::fs::metadata(s).ok();
        let mtime = meta
            .as_ref()
            .and_then(|m| m.modified().ok())
            .and_then(|m| m.duration_since(std::time::UNIX_EPOCH).ok())
            .map_or(0, |d| d.as_secs());
        let size = meta.map_or(0, |m| m.len());
        h.update(format!("{}\n{size}\n{mtime}\n", s.display()));
    }
    hex::encode(&h.finalize()[..8])
}

/// Read the item tables and icons from the game and write PNGs + index.json into `out`.
pub fn extract(fs: &GameFs, out: &Path) -> Result<Index> {
    let icons_dir = out.join("icons");
    std::fs::create_dir_all(&icons_dir)?;

    let stat = fs.sarc("content/Pack/Static.pack")?;
    let table = |name: &str| -> Result<Vec<Byml>> {
        let d = stat.get(name).with_context(|| format!("{name} is missing from Static.pack"))?;
        Ok(Byml::parse(d)?.as_array().to_vec())
    };
    let layout = fs.sarc("content/Pack/Layout.pack")?;
    let items = layout.open("Layout/ItemIcon_00.szs")?.open("ItemIcon_00.arc")?;
    let skills = layout.open("Layout/SkillIcon_00.szs")?.open("SkillIcon_00.arc")?;
    let msgs = fs.sarc("content/Message/CommonMsg_USen.szs")?;
    let skill_names = msbt(msgs.get("Gear/GearSkillName.msbt").context("ability names are missing")?)?;

    let mut index = Index { game_version: fs.version(), ..Default::default() };
    let mut written: HashMap<String, bool> = HashMap::new();
    // Decode `timg/<name>^*.bflim` from `arc` into icons/<name>.png once; Some(file) if it exists.
    let mut icon = |arc: &Sarc, name: &str| -> Option<String> {
        if let Some(&ok) = written.get(name) {
            return ok.then(|| format!("{name}.png"));
        }
        let prefix = format!("timg/{name}^");
        let found = arc.iter().find(|(n, _)| n.starts_with(&prefix) && n.ends_with(".bflim"));
        let ok = match found {
            Some((n, d)) => match bflim::decode(d).and_then(|img| bflim::to_png(&img)) {
                Ok(png) => std::fs::write(icons_dir.join(format!("{name}.png")), png).is_ok(),
                Err(e) => {
                    eprintln!("armory: {n}: {e:#}");
                    false
                }
            },
            None => false,
        };
        written.insert(name.to_string(), ok);
        ok.then(|| format!("{name}.png"))
    };

    for w in table("Mush/WeaponSet.byaml")? {
        let Some(id) = w.get("Id").and_then(Byml::as_int) else { continue };
        let (key, sub, special) = (w.str("Name"), w.str("Sub"), w.str("Special"));
        // Bomb Rush's icon shows the bomb it throws, which is the set's sub weapon.
        let special_icon = if special == "FreeBombs" { format!("Wsp_FreeBombs_{sub}") } else { format!("Wsp_{special}") };
        let entry = IndexWeapon {
            main: icon(&items, &format!("Wst_{key}")),
            sub: icon(&items, &format!("Wsb_{sub}")),
            special: icon(&items, &special_icon),
        };
        for (what, got) in [("main", &entry.main), ("sub", &entry.sub), ("special", &entry.special)] {
            if got.is_none() {
                index.missing.push(format!("{what} icon of weapon {id} ({key})"));
            }
        }
        index.weapons.insert(id as u32, entry);
    }

    for (kind, prefix) in [("Head", "Hed"), ("Clothes", "Clt"), ("Shoes", "Shs")] {
        for g in table(&format!("Mush/GearInfo_{kind}.byaml"))? {
            let Some(id) = g.get("Id").and_then(Byml::as_int) else { continue };
            if g.str("HowToGet") == "cImpossible" {
                continue; // not obtainable: not in the catalog either
            }
            let key = g.str("Name");
            let slot = match kind {
                "Head" => &mut index.head,
                "Clothes" => &mut index.clothes,
                _ => &mut index.shoes,
            };
            match icon(&items, &format!("{prefix}_{key}")) {
                Some(f) => {
                    slot.insert(id as u32, f);
                }
                None => index.missing.push(format!("{} {id} ({key})", kind.to_lowercase())),
            }
        }
    }

    for (label, name) in &skill_names {
        if name.is_empty() {
            continue; // "Blank", "Unknown"
        }
        match icon(&skills, label) {
            Some(f) => {
                index.abilities.insert(name.clone(), f);
            }
            None => index.missing.push(format!("ability {name} ({label})")),
        }
    }

    std::fs::write(out.join("index.json"), serde_json::to_vec_pretty(&index)?)?;
    Ok(index)
}

enum Job {
    Idle,
    Running(String),
    Failed(String, String),
}

/// The armory cache and its background extraction.
pub struct Armory {
    root: PathBuf,
    job: Mutex<Job>,
    /// Loaded index for a cache key.
    loaded: Mutex<Option<(String, Index)>>,
}

impl Armory {
    /// `root` is `<app data>/armory`.
    pub fn new(root: PathBuf) -> Self {
        Self { root, job: Mutex::new(Job::Idle), loaded: Mutex::new(None) }
    }

    /// The cache folder for these sources (it may not exist yet).
    pub fn cache_dir(&self, sources: &[PathBuf]) -> PathBuf {
        self.root.join(cache_key(sources))
    }

    fn index(&self, key: &str) -> Option<Index> {
        let mut loaded = self.loaded.lock().unwrap();
        if let Some((k, idx)) = &*loaded {
            if k == key {
                return Some(idx.clone());
            }
        }
        let text = std::fs::read(self.root.join(key).join("index.json")).ok()?;
        let idx: Index = serde_json::from_slice(&text).ok()?;
        *loaded = Some((key.to_string(), idx.clone()));
        Some(idx)
    }

    /// The armory for these sources. Starts extracting in the background when needed;
    /// `on_done` runs (on that thread) when it finishes.
    pub fn view(self: &Arc<Self>, sources: Vec<PathBuf>, on_done: impl FnOnce() + Send + 'static) -> ArmoryView {
        if sources.is_empty() {
            return ArmoryView::empty(ArmoryState::Unavailable, Some("Choose your game dump to see your gear.".into()));
        }
        let key = cache_key(&sources);
        if let Some(idx) = self.index(&key) {
            return self.ready_view(&key, idx);
        }
        let mut job = self.job.lock().unwrap();
        match &*job {
            Job::Running(k) if *k == key => return ArmoryView::empty(ArmoryState::Extracting, None),
            Job::Running(_) => return ArmoryView::empty(ArmoryState::Extracting, None), // finishes, then we retry
            Job::Failed(k, msg) if *k == key => return ArmoryView::empty(ArmoryState::Unavailable, Some(msg.clone())),
            _ => {}
        }
        *job = Job::Running(key.clone());
        drop(job);
        let me = self.clone();
        std::thread::spawn(move || {
            let res = me.build(&key, &sources);
            *me.job.lock().unwrap() = match res {
                Ok(()) => Job::Idle,
                Err(e) => {
                    eprintln!("armory: {e:#}");
                    Job::Failed(key, format!("Couldn't read pictures from your game files: {e:#}"))
                }
            };
            on_done();
        });
        ArmoryView::empty(ArmoryState::Extracting, None)
    }

    fn build(&self, key: &str, sources: &[PathBuf]) -> Result<()> {
        let fs = GameFs::open(sources)?;
        let tmp = self.root.join(format!("{key}.tmp"));
        let _ = std::fs::remove_dir_all(&tmp);
        std::fs::create_dir_all(&tmp)?;
        extract(&fs, &tmp)?;
        let dest = self.root.join(key);
        // Keep files others put in the folder meanwhile (palette, models): move ours in.
        std::fs::create_dir_all(&dest)?;
        let _ = std::fs::remove_dir_all(dest.join("icons"));
        std::fs::rename(tmp.join("icons"), dest.join("icons"))?;
        // 3D character previews and the skin/eye palette; the icons still work without them.
        if let Err(e) = model::write_previews(&fs, &dest) {
            eprintln!("armory: character previews: {e:#}");
        }
        std::fs::rename(tmp.join("index.json"), dest.join("index.json"))?;
        let _ = std::fs::remove_dir_all(&tmp);
        // Caches of other dumps are stale now.
        if let Ok(rd) = std::fs::read_dir(&self.root) {
            for e in rd.flatten() {
                if e.file_name().to_string_lossy() != key {
                    let _ = std::fs::remove_dir_all(e.path());
                }
            }
        }
        Ok(())
    }

    fn ready_view(&self, key: &str, idx: Index) -> ArmoryView {
        let icon = |f: &Option<String>| f.as_ref().map(|f| url_for(&format!("{key}/icons/{f}")));
        let slot = |m: &BTreeMap<u32, String>| m.iter().map(|(id, f)| (*id, url_for(&format!("{key}/icons/{f}")))).collect();
        let dir = self.root.join(key);
        let palette: Option<Palette> =
            std::fs::read(dir.join("palette.json")).ok().and_then(|t| serde_json::from_slice(&t).ok());
        let model = |name: &str| dir.join("character").join(name).is_file().then(|| url_for(&format!("{key}/character/{name}")));
        let character = CharacterPreview { girl: model("girl.glb"), boy: model("boy.glb") };
        ArmoryView {
            state: ArmoryState::Ready,
            message: None,
            weapons: idx
                .weapons
                .iter()
                .map(|(id, w)| (*id, WeaponIcons { main: icon(&w.main), sub: icon(&w.sub), special: icon(&w.special) }))
                .collect(),
            gear: GearIcons { head: slot(&idx.head), clothes: slot(&idx.clothes), shoes: slot(&idx.shoes) },
            abilities: idx.abilities.iter().map(|(n, f)| (n.clone(), url_for(&format!("{key}/icons/{f}")))).collect(),
            missing: idx.missing.clone(),
            skin_tones: palette.as_ref().map(|p| p.skin_tones.clone()),
            eye_colors: palette.map(|p| p.eye_colors),
            character: (character.girl.is_some() || character.boy.is_some()).then_some(character),
        }
    }

    /// URL of a 3D model (GLB) for an item, converted from the dump on first request (a few
    /// ms to ~0.5 s; call off the main thread). `on_character`: gear placed on the
    /// character, to show next to `character/girl.glb` / `boy.glb`.
    pub fn model_url(&self, sources: &[PathBuf], kind: model::ItemKind, key: &str, gender: u8, on_character: bool) -> Result<String> {
        anyhow::ensure!(!sources.is_empty(), "no game dump chosen");
        let key_dir = cache_key(sources);
        let dir = self.root.join(&key_dir);
        let fs = GameFs::open(sources)?;
        let body = model::Body::from_gender(gender);
        let path = if on_character {
            model::gear_on_character_glb_path(&fs, &dir, kind, key, body)?
        } else {
            model::item_glb_path(&fs, &dir, kind, key, body)?
        };
        let rel = path.strip_prefix(&self.root).context("model outside the armory folder")?;
        Ok(url_for(&rel.to_string_lossy().replace('\\', "/")))
    }

    /// Serve a file for the `armory` scheme: `path` is `<key>/icons/<file>.png` or similar.
    /// Only plain names inside the armory folder are allowed.
    pub fn serve(&self, path: &str) -> Option<(Vec<u8>, &'static str)> {
        let path = path.trim_start_matches('/');
        let parts: Vec<&str> = path.split('/').collect();
        let safe = |p: &&str| !p.is_empty() && p.bytes().all(|c| c.is_ascii_alphanumeric() || b"_-.".contains(&c)) && !p.starts_with('.');
        if parts.len() < 2 || parts.len() > 4 || !parts.iter().all(safe) {
            return None;
        }
        let file = parts.iter().fold(self.root.clone(), |p, s| p.join(s));
        let mime = match file.extension().and_then(|e| e.to_str()) {
            Some("png") => "image/png",
            Some("glb") => "model/gltf-binary",
            Some("json") => "application/json",
            _ => return None,
        };
        Some((std::fs::read(file).ok()?, mime))
    }
}

/// The URL the webview loads an armory file from (`path` relative to the armory folder).
pub fn url_for(path: &str) -> String {
    if cfg!(windows) { format!("http://{SCHEME}.localhost/{path}") } else { format!("{SCHEME}://localhost/{path}") }
}

/// Sources to read for a player: their game and the update the launcher installed.
pub fn sources(game_path: Option<&Path>, titles_dir: &Path) -> Vec<PathBuf> {
    match game_path {
        Some(g) => gamefs::dump_sources(g, titles_dir),
        None => Vec::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn serves_only_plain_paths() {
        let d = tempfile::tempdir().unwrap();
        std::fs::create_dir_all(d.path().join("k/icons")).unwrap();
        std::fs::write(d.path().join("k/icons/a.png"), b"png").unwrap();
        std::fs::write(d.path().join("secret.txt"), b"no").unwrap();
        let a = Armory::new(d.path().to_path_buf());
        assert_eq!(a.serve("/k/icons/a.png").unwrap().0, b"png");
        assert!(a.serve("k/../secret.txt").is_none());
        assert!(a.serve("../k/icons/a.png").is_none());
        assert!(a.serve("secret.txt").is_none());
        assert!(a.serve("k/icons/missing.png").is_none());
    }

    #[test]
    fn no_dump_is_unavailable() {
        let d = tempfile::tempdir().unwrap();
        let a = Arc::new(Armory::new(d.path().to_path_buf()));
        let v = a.view(Vec::new(), || {});
        assert_eq!(v.state, ArmoryState::Unavailable);
        assert!(v.message.is_some());
    }

    fn walk_size(p: &Path) -> u64 {
        std::fs::read_dir(p).map_or(0, |rd| {
            rd.flatten().map(|e| if e.path().is_dir() { walk_size(&e.path()) } else { e.metadata().map_or(0, |m| m.len()) }).sum()
        })
    }

    /// Paths of the real dump, when present (never part of CI).
    fn real_dump() -> Option<Vec<PathBuf>> {
        let game = PathBuf::from(std::env::var("INKWELL_TEST_DUMP").unwrap_or_else(|_| {
            concat!(env!("CARGO_MANIFEST_DIR"), "/../../Splatoon.wua").to_string()
        }));
        if !game.exists() {
            return None;
        }
        let mut src = vec![game];
        if let Ok(u) = std::env::var("INKWELL_TEST_UPDATE") {
            src.push(PathBuf::from(u));
        }
        Some(src)
    }

    /// Decodes every icon from the real dump into INKWELL_ARMORY_OUT (or a temp folder):
    /// `INKWELL_ARMORY_OUT=/tmp/out cargo test armory_from_real_dump -- --ignored --nocapture`
    #[test]
    #[ignore]
    fn armory_from_real_dump() {
        let Some(src) = real_dump() else { return };
        let tmp = tempfile::tempdir().unwrap();
        let out = std::env::var("INKWELL_ARMORY_OUT").map(PathBuf::from).unwrap_or_else(|_| tmp.path().to_path_buf());
        let fs = GameFs::open(&src).unwrap();
        let t = std::time::Instant::now();
        let idx = extract(&fs, &out).unwrap();
        println!(
            "v{}: {} weapons, {}/{}/{} gear, {} abilities in {:?}; missing: {:?}",
            idx.game_version,
            idx.weapons.len(),
            idx.head.len(),
            idx.clothes.len(),
            idx.shoes.len(),
            idx.abilities.len(),
            t.elapsed(),
            idx.missing
        );
        assert!(idx.weapons.len() > 50 && idx.abilities.len() >= 24);

        // The background job: extracting, then ready from the cache (also after a restart).
        let root = out.join("cache");
        let armory = Arc::new(Armory::new(root.clone()));
        let (tx, rx) = std::sync::mpsc::channel();
        assert_eq!(armory.view(src.clone(), move || tx.send(()).unwrap()).state, ArmoryState::Extracting);
        rx.recv_timeout(std::time::Duration::from_secs(120)).unwrap();
        let v = Arc::new(Armory::new(root.clone())).view(src.clone(), || panic!("should be cached"));
        assert_eq!(v.state, ArmoryState::Ready);
        let url = v.weapons.values().next().unwrap().main.clone().unwrap();
        let path = url.split_once("localhost/").unwrap().1;
        assert!(armory.serve(path).unwrap().0.starts_with(b"\x89PNG"));
        let size: u64 = walk_size(&root);
        println!("cache {} ({} KiB), sample url {url}", root.display(), size / 1024);
        let catalog = std::env::var("INKWELL_TEST_CATALOG").ok();
        if let Some(c) = catalog {
            let c: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(c).unwrap()).unwrap();
            let mut gaps = Vec::new();
            for w in c["weapons"].as_array().unwrap() {
                let id = w["id"].as_u64().unwrap() as u32;
                match idx.weapons.get(&id) {
                    Some(e) if e.main.is_some() && e.sub.is_some() && e.special.is_some() => {}
                    _ => gaps.push(format!("weapon {id}")),
                }
            }
            for (slot, map) in [("head", &idx.head), ("clothes", &idx.clothes), ("shoes", &idx.shoes)] {
                for g in c["gear"][slot].as_array().unwrap() {
                    let id = g["id"].as_u64().unwrap() as u32;
                    if !map.contains_key(&id) {
                        gaps.push(format!("{slot} {id}"));
                    }
                    if !idx.abilities.contains_key(g["ability"].as_str().unwrap()) {
                        gaps.push(format!("ability {}", g["ability"]));
                    }
                }
            }
            for a in crate::savedata::SUB_ABILITIES {
                if !idx.abilities.contains_key(a) {
                    gaps.push(format!("sub ability {a}"));
                }
            }
            println!("catalog gaps: {gaps:?}");
            assert!(gaps.is_empty());
        }
    }
}
