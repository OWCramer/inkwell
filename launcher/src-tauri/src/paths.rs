//! Where the launcher keeps everything on disk.
//!
//! The launcher owns a private, self-contained copy of the emulator runtime.
//! Players never install or configure it themselves.
//!
//! ```text
//! <app data>/
//!   state.json            launcher state (game path, installed versions)
//!   downloads/            temporary downloads
//!   armory/               icons read from the player's dump (see armory.rs)
//!   runtime/              the bundled emulator (replaced on runtime updates)
//!     Cemu.app | Cemu.exe | Cemu.AppImage
//!     portable/           emulator profile on macOS/Windows (kept across updates)
//!     xdg/Cemu/           emulator profile on Linux (kept across updates)
//! ```
//!
//! Cemu switches to "portable mode" when a `portable` folder sits next to its
//! executable (or next to `Cemu.app` on macOS), so all of its settings, saves
//! and mods live inside our runtime folder instead of the user's own Cemu
//! install. On Linux the AppImage does not support that, so we point it at our
//! folder with `XDG_CONFIG_HOME` / `XDG_DATA_HOME` instead.

use std::path::{Path, PathBuf};

/// Folder (under `graphicPacks/`) that holds packs the launcher manages.
/// Anything in here is owned by the launcher and may be deleted on sync.
pub const MANAGED_PACK_DIR: &str = "_managed";

#[derive(Clone, Debug)]
pub struct Layout {
    pub root: PathBuf,
}

impl Layout {
    pub fn new(root: impl Into<PathBuf>) -> Self {
        Self { root: root.into() }
    }

    pub fn state_file(&self) -> PathBuf {
        self.root.join("state.json")
    }

    pub fn downloads_dir(&self) -> PathBuf {
        self.root.join("downloads")
    }

    pub fn runtime_dir(&self) -> PathBuf {
        self.root.join("runtime")
    }

    /// The emulator's user-data + config folder.
    pub fn profile_dir(&self) -> PathBuf {
        if cfg!(target_os = "linux") {
            self.xdg_dir().join("Cemu")
        } else {
            self.runtime_dir().join("portable")
        }
    }

    /// Linux only: value for XDG_CONFIG_HOME / XDG_DATA_HOME.
    pub fn xdg_dir(&self) -> PathBuf {
        self.runtime_dir().join("xdg")
    }

    pub fn graphic_packs_dir(&self) -> PathBuf {
        self.profile_dir().join("graphicPacks")
    }

    pub fn managed_packs_dir(&self) -> PathBuf {
        self.graphic_packs_dir().join(MANAGED_PACK_DIR)
    }

    /// Game updates the player supplied; the emulator scans this folder for titles.
    pub fn titles_dir(&self) -> PathBuf {
        self.root.join("titles")
    }

    /// Pictures (and other data) the launcher derived from the player's own game files.
    pub fn armory_dir(&self) -> PathBuf {
        self.root.join("armory")
    }

    pub fn mlc_dir(&self) -> PathBuf {
        self.profile_dir().join("mlc01")
    }

    /// Path of the emulator executable we spawn.
    pub fn emulator_exe(&self) -> PathBuf {
        let rt = self.runtime_dir();
        if cfg!(target_os = "macos") {
            rt.join("Cemu.app/Contents/MacOS/Cemu")
        } else if cfg!(target_os = "windows") {
            rt.join("Cemu.exe")
        } else {
            rt.join("Cemu.AppImage")
        }
    }

    /// Account folder Cemu reads for a given persistent id.
    pub fn account_dir(&self, persistent_id: u32) -> PathBuf {
        self.mlc_dir()
            .join("usr/save/system/act")
            .join(format!("{persistent_id:08x}"))
    }

    /// Path of a pack's rules.txt, relative to the profile dir, as Cemu stores it
    /// in settings.xml (always forward slashes).
    pub fn pack_rules_rel(pack_id: &str) -> String {
        format!("graphicPacks/{MANAGED_PACK_DIR}/{pack_id}/rules.txt")
    }
}

/// Key used to pick a runtime build from the manifest, most specific first.
pub fn platform_keys() -> Vec<&'static str> {
    let mut keys = Vec::new();
    match (std::env::consts::OS, std::env::consts::ARCH) {
        ("macos", "aarch64") => keys.extend(["macos-arm64", "macos-x64"]), // x64 runs under Rosetta
        ("macos", _) => keys.push("macos-x64"),
        ("windows", "aarch64") => keys.extend(["windows-arm64", "windows-x64"]),
        ("windows", _) => keys.push("windows-x64"),
        ("linux", "aarch64") => keys.push("linux-arm64"),
        _ => keys.push("linux-x64"),
    }
    keys
}

pub fn ensure_dir(p: &Path) -> anyhow::Result<()> {
    std::fs::create_dir_all(p)?;
    Ok(())
}
