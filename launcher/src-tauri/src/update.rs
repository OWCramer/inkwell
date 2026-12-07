//! The game update (2.12.1). Online play needs it: the network's servers and
//! news data are built for the final version, and the original release drops
//! out of online play.
//!
//! Players supply their own update dump: an extracted folder (code/content/meta),
//! an encrypted download folder (title.tmd, title.tik and .app files), or a .wua. The launcher copies it into a folder that the
//! emulator scans for titles, so the original file can be moved afterwards.
//! A .wua that already bundles the update with the game needs nothing extra.

use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};
use serde::Serialize;

use crate::paths::Layout;

/// Title version of Splatoon 2.12.1, the last update.
pub const REQUIRED_VERSION: u32 = 288;

/// Update title ids for the US, EU and JP releases.
const UPDATE_TITLE_IDS: [u64; 3] = [0x0005_000E_1017_6900, 0x0005_000E_1017_6A00, 0x0005_000E_1016_2B00];

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Debug, Serialize, Clone, Copy, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct UpdateInfo {
    #[cfg_attr(test, ts(type = "number"))]
    pub title_id: u64,
    pub version: u32,
}

impl UpdateInfo {
    pub fn is_current(&self) -> bool {
        self.version >= REQUIRED_VERSION
    }
}

/// The Splatoon update found at `picked` (an update folder, a file inside one, or a .wua).
pub fn inspect(picked: &Path) -> Result<UpdateInfo> {
    if picked.is_file() && has_ext(picked, "wua") {
        return wua_update(picked)?.context("that .wua doesn't contain a Splatoon update");
    }
    let info = if let Some(dir) = nus_root(picked) {
        tmd_info(&dir.join("title.tmd"))?
    } else {
        let root = folder_root(picked).context(
            "pick the update: a .wua file, title.tmd in a download folder, or code/Gambit.rpx in an extracted folder",
        )?;
        folder_info(&root)?
    };
    if !UPDATE_TITLE_IDS.contains(&info.title_id) {
        bail!("that folder isn't a Splatoon update (title {:016X})", info.title_id);
    }
    Ok(info)
}

/// An update bundled inside the game's own .wua, if any.
pub fn bundled_in_game(game: &Path) -> Option<UpdateInfo> {
    if has_ext(game, "wua") { wua_update(game).ok().flatten() } else { None }
}

/// The update the launcher has installed, if any.
pub fn installed(layout: &Layout) -> Option<UpdateInfo> {
    let dir = layout.titles_dir();
    std::fs::read_dir(&dir)
        .ok()?
        .filter_map(|e| e.ok())
        .filter_map(|e| inspect(&e.path()).ok())
        .max_by_key(|u| u.version)
}

/// Copy the update at `picked` into the launcher's titles folder, replacing any older one.
pub fn install(layout: &Layout, picked: &Path) -> Result<UpdateInfo> {
    let info = inspect(picked)?;
    if !info.is_current() {
        bail!(
            "that's update v{}; online play needs the last update, 2.12.1 (v{REQUIRED_VERSION})",
            info.version
        );
    }
    let dir = layout.titles_dir();
    let staging = layout.root.join("titles.tmp");
    let _ = std::fs::remove_dir_all(&staging);
    std::fs::create_dir_all(&staging)?;
    if picked.is_file() && has_ext(picked, "wua") {
        let name = picked.file_name().context("bad file name")?;
        std::fs::copy(picked, staging.join(name)).context("couldn't copy the update")?;
    } else if let Some(dir) = nus_root(picked) {
        copy_dir(&dir, &staging.join(format!("{:016x}", info.title_id))).context("couldn't copy the update")?;
    } else {
        let root = folder_root(picked).expect("checked by inspect");
        copy_dir(&root, &staging.join(format!("{:016x}", info.title_id))).context("couldn't copy the update")?;
    }
    let _ = std::fs::remove_dir_all(&dir);
    std::fs::rename(&staging, &dir).context("couldn't install the update")?;
    if installed(layout) != Some(info) {
        bail!("the update was copied but couldn't be read back from {}", dir.display());
    }
    Ok(info)
}

fn has_ext(p: &Path, ext: &str) -> bool {
    p.extension().and_then(|e| e.to_str()).is_some_and(|e| e.eq_ignore_ascii_case(ext))
}

/// Walk up from a picked folder or file to the folder holding code/content/meta.
fn folder_root(picked: &Path) -> Option<PathBuf> {
    picked
        .ancestors()
        .take(3)
        .find(|d| d.join("code").is_dir() && (d.join("code/app.xml").is_file() || d.join("meta/meta.xml").is_file()))
        .map(Path::to_path_buf)
}

/// The folder holding title.tmd, for an encrypted download (the folder, or a file in it).
fn nus_root(picked: &Path) -> Option<PathBuf> {
    let dir = if picked.is_dir() { picked } else { picked.parent()? };
    dir.join("title.tmd").is_file().then(|| dir.to_path_buf())
}

/// Title id and version from a title.tmd (RSA-2048 signed: the header starts at 0x140).
fn tmd_info(tmd: &Path) -> Result<UpdateInfo> {
    let d = std::fs::read(tmd).context("title.tmd could not be read")?;
    if d.len() < 0x1DE || d[..4] != [0, 1, 0, 4] {
        bail!("title.tmd isn't a Wii U title metadata file");
    }
    Ok(UpdateInfo {
        title_id: u64::from_be_bytes(d[0x18C..0x194].try_into().unwrap()),
        version: u16::from_be_bytes([d[0x1DC], d[0x1DD]]) as u32,
    })
}

/// Title id and version of an extracted title, from code/app.xml (or meta/meta.xml).
fn folder_info(root: &Path) -> Result<UpdateInfo> {
    let mut last_err = None;
    for file in ["code/app.xml", "meta/meta.xml"] {
        match std::fs::read(root.join(file)) {
            Ok(bytes) => match parse_title_xml(&String::from_utf8_lossy(&bytes)) {
                Some(info) => return Ok(info),
                None => last_err = Some(format!("{file} has no title id or version")),
            },
            Err(e) => last_err = Some(format!("{file} could not be read: {e}")),
        }
    }
    bail!("{}", last_err.unwrap_or_default())
}

/// Reads <title_id> and <title_version>, honouring each tag's type
/// (app.xml stores the version as hexBinary, meta.xml as unsignedInt).
fn parse_title_xml(xml: &str) -> Option<UpdateInfo> {
    let tag = |name: &str| -> Option<(bool, String)> {
        let start = xml.find(&format!("<{name} ")).or_else(|| xml.find(&format!("<{name}>")))?;
        let open_end = start + xml[start..].find('>')?;
        let is_hex = xml[start..open_end].contains("hexBinary");
        let end = open_end + 1 + xml[open_end + 1..].find('<')?;
        Some((is_hex, xml[open_end + 1..end].trim().to_string()))
    };
    let num = |(hex, v): (bool, String)| if hex { u64::from_str_radix(&v, 16).ok() } else { v.parse().ok() };
    let (_, id) = tag("title_id")?;
    Some(UpdateInfo {
        title_id: u64::from_str_radix(&id, 16).ok()?,
        version: u32::try_from(num(tag("title_version")?)?).ok()?,
    })
}

/// Find a Splatoon update among a .wua's top-level folders ("<titleid>_v<version>").
/// Only the archive's name table is read, not its contents.
fn wua_update(path: &Path) -> Result<Option<UpdateInfo>> {
    let mut f = std::fs::File::open(path).with_context(|| format!("{} could not be opened", path.display()))?;
    const FOOTER: i64 = 144;
    f.seek(SeekFrom::End(-FOOTER))?;
    let mut footer = [0u8; FOOTER as usize];
    f.read_exact(&mut footer)?;
    if &footer[140..144] != [0x16, 0x9f, 0x52, 0xd6] {
        bail!("that file isn't a valid .wua");
    }
    let be = |at: usize| u64::from_be_bytes(footer[at..at + 8].try_into().unwrap());
    // Sections: compressed data, offset records, names, file tree, meta dir, meta data.
    let (names_off, names_size) = (be(32), be(40));
    if names_size > 64 << 20 {
        bail!("that .wua has an unexpected layout");
    }
    f.seek(SeekFrom::Start(names_off))?;
    let mut names = vec![0u8; names_size as usize];
    f.read_exact(&mut names)?;
    Ok(scan_title_folders(&names)
        .into_iter()
        .filter(|u| UPDATE_TITLE_IDS.contains(&u.title_id))
        .max_by_key(|u| u.version))
}

/// Every "<16 hex digits>_v<digits>" in a blob.
fn scan_title_folders(blob: &[u8]) -> Vec<UpdateInfo> {
    let mut out = Vec::new();
    let mut i = 0;
    while i + 18 < blob.len() {
        let hex = &blob[i..i + 16];
        let start_ok = i == 0 || !blob[i - 1].is_ascii_hexdigit();
        if start_ok && hex.iter().all(u8::is_ascii_hexdigit) && &blob[i + 16..i + 18] == b"_v" {
            let digits: Vec<u8> = blob[i + 18..].iter().take_while(|b| b.is_ascii_digit()).copied().collect();
            if let (Ok(id), Ok(v)) = (
                u64::from_str_radix(std::str::from_utf8(hex).unwrap(), 16),
                std::str::from_utf8(&digits).unwrap_or("").parse::<u32>(),
            ) {
                out.push(UpdateInfo { title_id: id, version: v });
                i += 18 + digits.len();
                continue;
            }
        }
        i += 1;
    }
    out
}

fn copy_dir(from: &Path, to: &Path) -> Result<()> {
    std::fs::create_dir_all(to)?;
    for entry in std::fs::read_dir(from)? {
        let entry = entry?;
        let dest = to.join(entry.file_name());
        if entry.file_type()?.is_dir() {
            copy_dir(&entry.path(), &dest)?;
        } else {
            std::fs::copy(entry.path(), &dest)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn update_folder(dir: &Path, title: &str, version: &str) {
        std::fs::create_dir_all(dir.join("code")).unwrap();
        std::fs::create_dir_all(dir.join("content")).unwrap();
        std::fs::create_dir_all(dir.join("meta")).unwrap();
        std::fs::write(dir.join("code/Gambit.rpx"), b"x").unwrap();
        std::fs::write(
            dir.join("meta/meta.xml"),
            format!(
                "<?xml version=\"1.0\"?><menu><title_version type=\"unsignedInt\" length=\"4\">{version}</title_version>\
                 <title_id type=\"hexBinary\" length=\"8\">{title}</title_id></menu>"
            ),
        )
        .unwrap();
    }

    #[test]
    fn reads_update_folder() {
        let d = tempfile::tempdir().unwrap();
        update_folder(d.path(), "0005000E10176900", "288");
        let u = inspect(&d.path().join("code/Gambit.rpx")).unwrap();
        assert_eq!(u, UpdateInfo { title_id: 0x0005_000E_1017_6900, version: 288 });
        assert!(u.is_current());
    }

    #[test]
    fn reads_encrypted_download_folder() {
        let d = tempfile::tempdir().unwrap();
        let mut tmd = vec![0u8; 0x200];
        tmd[..4].copy_from_slice(&[0, 1, 0, 4]);
        tmd[0x18C..0x194].copy_from_slice(&0x0005_000E_1017_6900u64.to_be_bytes());
        tmd[0x1DC..0x1DE].copy_from_slice(&288u16.to_be_bytes());
        std::fs::write(d.path().join("title.tmd"), &tmd).unwrap();
        std::fs::write(d.path().join("00000000.app"), b"x").unwrap();
        let u = inspect(&d.path().join("00000000.app")).unwrap();
        assert_eq!(u, UpdateInfo { title_id: 0x0005_000E_1017_6900, version: 288 });
        let home = tempfile::tempdir().unwrap();
        let layout = Layout::new(home.path().join("launcher"));
        install(&layout, &d.path().join("title.tmd")).unwrap();
        assert_eq!(installed(&layout).unwrap().version, 288);
    }

    #[test]
    fn reads_hex_version_from_app_xml() {
        let xml = r#"<app type="complex"><version type="unsignedInt" length="4">16</version>
            <title_id type="hexBinary" length="8">0005000E10176900</title_id>
            <title_version type="hexBinary" length="2">0120</title_version></app>"#;
        assert_eq!(parse_title_xml(xml), Some(UpdateInfo { title_id: 0x0005_000E_1017_6900, version: 288 }));
    }

    #[test]
    fn rejects_base_game_folder() {
        let d = tempfile::tempdir().unwrap();
        update_folder(d.path(), "0005000010176900", "16");
        assert!(inspect(d.path()).is_err());
    }

    #[test]
    fn finds_title_folders_in_names() {
        let blob = b"\x14\x00050000101769\x00\x00_v16junk\x150005000e10176900_v288\x04code\x150005000010176900_v16";
        let found = scan_title_folders(blob);
        assert!(found.contains(&UpdateInfo { title_id: 0x0005_000E_1017_6900, version: 288 }));
        assert!(found.contains(&UpdateInfo { title_id: 0x0005_0000_1017_6900, version: 16 }));
    }

    #[test]
    fn installs_and_finds_folder_update() {
        let d = tempfile::tempdir().unwrap();
        let src = d.path().join("dump");
        update_folder(&src, "0005000E10176900", "288");
        let layout = Layout::new(d.path().join("launcher"));
        std::fs::create_dir_all(&layout.root).unwrap();
        install(&layout, &src).unwrap();
        assert_eq!(installed(&layout).unwrap().version, 288);
    }

    /// Reads a real .wua's title folders. Set INKWELL_TEST_WUA to a dump to run it.
    #[test]
    fn reads_real_wua() {
        let Ok(path) = std::env::var("INKWELL_TEST_WUA") else { return };
        let names = {
            let mut f = std::fs::File::open(&path).unwrap();
            f.seek(SeekFrom::End(-144)).unwrap();
            let mut ft = [0u8; 144];
            f.read_exact(&mut ft).unwrap();
            let be = |at: usize| u64::from_be_bytes(ft[at..at + 8].try_into().unwrap());
            f.seek(SeekFrom::Start(be(32))).unwrap();
            let mut n = vec![0u8; be(40) as usize];
            f.read_exact(&mut n).unwrap();
            n
        };
        let found = scan_title_folders(&names);
        eprintln!("{found:x?}");
        assert!(!found.is_empty());
        eprintln!("bundled update: {:?}", bundled_in_game(Path::new(&path)));
    }

    #[test]
    fn picking_a_file_inside_the_folder_installs_the_whole_folder() {
        for pick in ["code/app.xml", "code/Gambit.rpx", "meta/meta.xml"] {
            let d = tempfile::tempdir().unwrap();
            let src = d.path().join("dump");
            update_folder(&src, "0005000E10176900", "288");
            std::fs::write(src.join("code/app.xml"), "<app><title_id type=\"hexBinary\">0005000E10176900</title_id><title_version type=\"hexBinary\">0120</title_version></app>").unwrap();
            std::fs::write(src.join("content/data.pack"), b"x").unwrap();
            let layout = Layout::new(d.path().join("launcher"));
            install(&layout, &src.join(pick)).unwrap();
            let copied = layout.titles_dir().join("0005000e10176900");
            assert!(copied.join("content/data.pack").is_file(), "{pick}");
            assert!(copied.join("meta/meta.xml").is_file(), "{pick}");
        }
    }

    #[test]
    fn refuses_old_update() {
        let d = tempfile::tempdir().unwrap();
        let src = d.path().join("dump");
        update_folder(&src, "0005000E10176900", "272");
        let layout = Layout::new(d.path().join("launcher"));
        assert!(install(&layout, &src).is_err());
    }
}
