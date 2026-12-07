//! First-run setup: the player's own game dump and online files.
//!
//! Like Slippi asking for your own Melee ISO, the launcher never ships the
//! game. Players point it at their own dump. Going online also needs the
//! console-unique files dumped from a Wii U (otp.bin, seeprom.bin) plus the
//! account's account.dat. Cemu refuses online play without them.

use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};
use serde::Serialize;

use crate::paths::Layout;

pub const GAME_EXTENSIONS: [&str; 5] = ["wua", "wud", "wux", "rpx", "wuhb"];

/// Accept an archive file, an .rpx, or an extracted dump folder (code/content/meta).
pub fn resolve_game_path(picked: &Path) -> Result<PathBuf> {
    if picked.is_dir() {
        let code = picked.join("code");
        let rpx = std::fs::read_dir(&code)
            .with_context(|| "that folder is not a game dump (no `code` folder inside)")?
            .filter_map(|e| e.ok())
            .map(|e| e.path())
            .find(|p| p.extension().is_some_and(|e| e.eq_ignore_ascii_case("rpx")))
            .context("the dump's `code` folder has no .rpx file")?;
        return Ok(rpx);
    }
    let ext = picked
        .extension()
        .and_then(|e| e.to_str())
        .map(str::to_ascii_lowercase)
        .unwrap_or_default();
    if !picked.is_file() || !GAME_EXTENSIONS.contains(&ext.as_str()) {
        bail!("pick a game dump: a .wua, .wud, .wux or .rpx file, or a dump folder");
    }
    Ok(picked.to_path_buf())
}

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Debug, Serialize, Clone, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct OnlineFiles {
    pub otp: bool,
    pub seeprom: bool,
    pub account: bool,
    /// Wii U system certificates (title 0005001b10054000). Stock Cemu won't go
    /// online without them, and they only come from a real Wii U dump.
    pub system_certs: bool,
}

pub fn online_files(layout: &Layout, persistent_id: u32) -> OnlineFiles {
    OnlineFiles {
        otp: layout.profile_dir().join("otp.bin").is_file(),
        seeprom: layout.profile_dir().join("seeprom.bin").is_file(),
        account: is_online_account(&layout.account_dir(persistent_id).join("account.dat")),
        system_certs: layout
            .mlc_dir()
            .join("sys/title/0005001b/10054000/content/ccerts/WIIU_COMMON_1_CERT.der")
            .is_file(),
    }
}

/// True for an account.dat that belongs to a network account. Cemu writes its own offline
/// "default" account (no PrincipalId) on first run; that one must not count, or we'd never
/// make the player's guest account and the game would stay offline.
pub fn is_online_account(account_dat: &Path) -> bool {
    std::fs::read_to_string(account_dat).is_ok_and(|t| {
        t.lines()
            .find_map(|l| l.trim().strip_prefix("PrincipalId="))
            .and_then(|v| u32::from_str_radix(v.trim(), 16).ok())
            .is_some_and(|pid| pid != 0)
    })
}

/// Copy the player's dumped online files into the emulator profile.
/// Returns the account's persistent id (read from account.dat).
pub fn import_online_files(layout: &Layout, otp: &Path, seeprom: &Path, account_dat: &Path) -> Result<u32> {
    check_size(otp, 1024, "otp.bin")?;
    check_size(seeprom, 512, "seeprom.bin")?;
    let text = std::fs::read_to_string(account_dat).context("account.dat could not be read")?;
    let pid = parse_persistent_id(&text).context("that file is not a Wii U account.dat")?;

    let profile = layout.profile_dir();
    std::fs::create_dir_all(&profile)?;
    std::fs::copy(otp, profile.join("otp.bin"))?;
    std::fs::copy(seeprom, profile.join("seeprom.bin"))?;
    let acct_dir = layout.account_dir(pid);
    std::fs::create_dir_all(&acct_dir)?;
    std::fs::copy(account_dat, acct_dir.join("account.dat"))?;
    Ok(pid)
}

fn check_size(p: &Path, expected: u64, name: &str) -> Result<()> {
    let len = std::fs::metadata(p).with_context(|| format!("{name} could not be read"))?.len();
    if len != expected {
        bail!("{name} should be {expected} bytes but this file is {len} bytes");
    }
    Ok(())
}

pub fn parse_persistent_id(account_dat: &str) -> Option<u32> {
    account_dat
        .lines()
        .find_map(|l| l.trim().strip_prefix("PersistentId="))
        .and_then(|v| u32::from_str_radix(v.trim(), 16).ok())
        .filter(|id| *id >= 0x8000_0001)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_persistent_id() {
        let dat = "AccountInstance_20120705\nPersistentId=80000002\nTransferableIdBase=0\n";
        assert_eq!(parse_persistent_id(dat), Some(0x8000_0002));
        assert_eq!(parse_persistent_id("hello"), None);
        assert_eq!(parse_persistent_id("PersistentId=00000001"), None);
    }

    #[test]
    fn cemu_default_account_is_not_online() {
        let d = tempfile::tempdir().unwrap();
        let f = d.path().join("account.dat");
        assert!(!is_online_account(&f));
        std::fs::write(&f, "AccountInstance_20120705\nPersistentId=80000001\nPrincipalId=0\n").unwrap();
        assert!(!is_online_account(&f));
        std::fs::write(&f, "AccountInstance_00000000\nPersistentId=80000001\nPrincipalId=3b9aca7b").unwrap();
        assert!(is_online_account(&f));
    }

    #[test]
    fn resolves_dump_folder_to_rpx() {
        let d = tempfile::tempdir().unwrap();
        std::fs::create_dir_all(d.path().join("code")).unwrap();
        std::fs::write(d.path().join("code/Gambit.rpx"), b"x").unwrap();
        assert_eq!(resolve_game_path(d.path()).unwrap(), d.path().join("code/Gambit.rpx"));
    }

    #[test]
    fn rejects_wrong_files() {
        let d = tempfile::tempdir().unwrap();
        let f = d.path().join("notes.txt");
        std::fs::write(&f, b"x").unwrap();
        assert!(resolve_game_path(&f).is_err());
    }
}
