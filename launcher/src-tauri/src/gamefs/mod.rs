//! Read-only access to the player's own game files.
//!
//! The player picks their dump (a .wua, or an extracted folder with code/content/meta) and,
//! separately, the 2.12.1 update. [`GameFs`] layers them: a file is read from the highest
//! title version that has it, as the console (and Cemu) does, so the update's packs win
//! over the base game's.
//!
//! ```ignore
//! let fs = GameFs::open(&gamefs::dump_sources(&game_path, &layout.titles_dir()))?;
//! let layout_pack = Sarc::parse(&fs.read("content/Pack/Layout.pack")?)?;
//! let icons = layout_pack.open("Layout/ItemIcon_00.szs")?.open("ItemIcon_00.arc")?;
//! let png_source = icons.get("timg/Wst_Shot_Long00^q.bflim");
//! ```
//!
//! Nothing here writes anywhere; callers decide what to cache.

pub mod byml;
pub mod sarc;
pub mod zarchive;

use std::path::{Path, PathBuf};
use std::sync::Arc;

use anyhow::{Context, Result, bail};

pub use byml::{Byml, msbt};
pub use sarc::{Sarc, yaz0};
pub use zarchive::ZArchive;

enum Root {
    Folder(PathBuf),
    /// A title folder inside a .wua (`<titleid>_v<version>`).
    Wua(Arc<ZArchive>, String),
}

struct Title {
    root: Root,
    version: u32,
    /// What this title came from, for fingerprints and messages.
    origin: PathBuf,
}

/// The game's files, merged across the base game and its update.
pub struct GameFs {
    /// Highest title version first.
    titles: Vec<Title>,
}

impl GameFs {
    /// Open one or more sources: a .wua (every title inside it), an extracted title folder
    /// (code/content/meta), or a file inside one (e.g. code/Gambit.rpx).
    pub fn open<P: AsRef<Path>>(sources: &[P]) -> Result<GameFs> {
        let mut titles = Vec::new();
        for src in sources {
            let src = src.as_ref();
            if src.is_file() && has_ext(src, "wua") {
                let ar = Arc::new(ZArchive::open(src)?);
                for top in ar.top_level() {
                    let Some(version) = wua_title_version(&top) else { continue };
                    titles.push(Title { root: Root::Wua(ar.clone(), top), version, origin: src.to_path_buf() });
                }
            } else if let Some(root) = title_root(src) {
                let version = folder_version(&root).unwrap_or(0);
                titles.push(Title { root: Root::Folder(root.clone()), version, origin: root });
            } else {
                bail!("{} isn't a game dump this launcher can read (.wua or an extracted folder)", src.display());
            }
        }
        if titles.is_empty() {
            bail!("no game files found");
        }
        titles.sort_by(|a, b| b.version.cmp(&a.version));
        Ok(GameFs { titles })
    }

    /// The titles opened, newest first: (where it came from, title version).
    pub fn titles(&self) -> Vec<(&Path, u32)> {
        self.titles.iter().map(|t| (t.origin.as_path(), t.version)).collect()
    }

    /// Highest title version among the sources (288 with update 2.12.1).
    pub fn version(&self) -> u32 {
        self.titles.first().map_or(0, |t| t.version)
    }

    /// Read a file by its path in the title (e.g. `content/Pack/Layout.pack`), from the newest
    /// title that has it. `Ok(None)` when no title has it.
    pub fn try_read(&self, path: &str) -> Result<Option<Vec<u8>>> {
        let path = path.trim_start_matches('/');
        for t in &self.titles {
            match &t.root {
                Root::Folder(root) => {
                    let p = root.join(path);
                    if p.is_file() {
                        return Ok(Some(std::fs::read(&p).with_context(|| format!("{} could not be read", p.display()))?));
                    }
                }
                Root::Wua(ar, top) => {
                    if let Some(e) = ar.find(&format!("{top}/{path}")) {
                        return Ok(Some(ar.read(e).with_context(|| format!("{path} could not be read"))?));
                    }
                }
            }
        }
        Ok(None)
    }

    /// Like [`try_read`](Self::try_read), but a missing file is an error.
    pub fn read(&self, path: &str) -> Result<Vec<u8>> {
        self.try_read(path)?.with_context(|| format!("{path} is missing from the game files"))
    }

    /// Read a file and open it as a SARC (Yaz0 or not).
    pub fn sarc(&self, path: &str) -> Result<Sarc> {
        Sarc::parse(&self.read(path)?).with_context(|| format!("{path} could not be opened"))
    }
}

/// The sources to open for a player: their game (as stored in launcher state) and the
/// update(s) the launcher installed under `titles_dir`. Encrypted downloads (title.tmd and
/// .app files) can't be read and are skipped.
pub fn dump_sources(game_path: &Path, titles_dir: &Path) -> Vec<PathBuf> {
    let mut out = Vec::new();
    if has_ext(game_path, "wua") {
        out.push(game_path.to_path_buf());
    } else if let Some(root) = title_root(game_path) {
        out.push(root);
    }
    if let Ok(rd) = std::fs::read_dir(titles_dir) {
        let mut entries: Vec<PathBuf> = rd.filter_map(|e| e.ok()).map(|e| e.path()).collect();
        entries.sort();
        for p in entries {
            if (p.is_file() && has_ext(&p, "wua")) || (p.is_dir() && p.join("content").is_dir() && p.join("code").is_dir()) {
                out.push(p);
            }
        }
    }
    out
}

fn has_ext(p: &Path, ext: &str) -> bool {
    p.extension().and_then(|e| e.to_str()).is_some_and(|e| e.eq_ignore_ascii_case(ext))
}

/// The folder holding code/content (the folder itself, or up from a file inside it).
fn title_root(p: &Path) -> Option<PathBuf> {
    p.ancestors().take(3).find(|d| d.join("content").is_dir() && d.join("code").is_dir()).map(Path::to_path_buf)
}

/// `0005000e10176900_v288` -> 288. DLC titles (0005000c) are left out.
fn wua_title_version(top: &str) -> Option<u32> {
    let (id, v) = top.split_once("_v")?;
    if id.len() != 16 || !id.bytes().all(|c| c.is_ascii_hexdigit()) || id[4..8].eq_ignore_ascii_case("000c") {
        return None;
    }
    v.parse().ok()
}

/// Title version from code/app.xml (hexBinary) or meta/meta.xml (unsignedInt).
fn folder_version(root: &Path) -> Option<u32> {
    for (file, hex) in [("code/app.xml", true), ("meta/meta.xml", false)] {
        let Ok(xml) = std::fs::read_to_string(root.join(file)) else { continue };
        let Some(start) = xml.find("<title_version") else { continue };
        let rest = &xml[start..];
        let open = rest.find('>')?;
        let tag_is_hex = rest[..open].contains("hexBinary") || (hex && !rest[..open].contains("unsignedInt"));
        let close = rest[open + 1..].find('<')?;
        let v = rest[open + 1..open + 1 + close].trim();
        return if tag_is_hex { u32::from_str_radix(v, 16).ok() } else { v.parse().ok() };
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    fn title(dir: &Path, version: u32, files: &[(&str, &str)]) {
        std::fs::create_dir_all(dir.join("code")).unwrap();
        std::fs::create_dir_all(dir.join("content")).unwrap();
        std::fs::write(
            dir.join("code/app.xml"),
            format!("<app><title_version type=\"hexBinary\" length=\"2\">{version:04X}</title_version></app>"),
        )
        .unwrap();
        for (p, body) in files {
            let f = dir.join(p);
            std::fs::create_dir_all(f.parent().unwrap()).unwrap();
            std::fs::write(f, body).unwrap();
        }
    }

    #[test]
    fn newer_title_wins() {
        let d = tempfile::tempdir().unwrap();
        title(&d.path().join("base"), 0, &[("content/a.txt", "base"), ("content/b.txt", "only base")]);
        title(&d.path().join("upd"), 288, &[("content/a.txt", "update")]);
        let fs = GameFs::open(&[d.path().join("base/code"), d.path().join("upd")]).unwrap();
        assert_eq!(fs.version(), 288);
        assert_eq!(fs.read("content/a.txt").unwrap(), b"update");
        assert_eq!(fs.read("content/b.txt").unwrap(), b"only base");
        assert!(fs.try_read("content/none").unwrap().is_none());
        assert!(fs.read("content/none").is_err());
    }

    #[test]
    fn finds_sources_for_a_player() {
        let d = tempfile::tempdir().unwrap();
        title(&d.path().join("game"), 0, &[]);
        std::fs::write(d.path().join("game/code/Gambit.rpx"), "x").unwrap();
        let titles = d.path().join("titles");
        title(&titles.join("0005000e10176900"), 288, &[]);
        std::fs::create_dir_all(titles.join("encrypted")).unwrap();
        std::fs::write(titles.join("encrypted/title.tmd"), "x").unwrap();
        let src = dump_sources(&d.path().join("game/code/Gambit.rpx"), &titles);
        assert_eq!(src, vec![d.path().join("game"), titles.join("0005000e10176900")]);
    }

    #[test]
    fn title_folder_names() {
        assert_eq!(wua_title_version("0005000e10176900_v288"), Some(288));
        assert_eq!(wua_title_version("0000000000000000_v0"), Some(0));
        assert_eq!(wua_title_version("0005000c10176900_v16"), None);
        assert_eq!(wua_title_version("readme"), None);
    }
}
