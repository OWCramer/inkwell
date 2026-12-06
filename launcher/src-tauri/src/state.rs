//! Launcher state persisted between runs.

use std::collections::BTreeMap;
use std::path::PathBuf;

use anyhow::Result;
use serde::{Deserialize, Serialize};

use crate::paths::Layout;

/// Cemu's first local account. Dumped Wii U accounts use 80000001.. too.
pub const DEFAULT_PERSISTENT_ID: u32 = 0x8000_0001;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct State {
    /// Path to the player's own game dump (.wua / .wud / .wux / .rpx).
    pub game_path: Option<PathBuf>,
    /// Account the game launches with.
    pub persistent_id: u32,
    /// Installed runtime: "<backend>-<version>-<platform>", None if not installed.
    pub runtime_installed: Option<String>,
    /// Installed pack id -> sha256 of the installed archive.
    pub packs: BTreeMap<String, String>,
    /// Account signed in through the launcher, if any.
    #[serde(default)]
    pub account: Option<crate::account::AccountInfo>,
    /// Display and graphic pack settings chosen in the launcher.
    #[serde(default)]
    pub graphics: crate::graphics::GraphicsSettings,
    #[serde(default)]
    pub controls: crate::controls::ControlSettings,
    /// Weapon, gear and look, written into the game's save before each launch.
    #[serde(default)]
    pub loadout: crate::savedata::Loadout,
}

impl Default for State {
    fn default() -> Self {
        Self {
            game_path: None,
            persistent_id: DEFAULT_PERSISTENT_ID,
            runtime_installed: None,
            packs: BTreeMap::new(),
            account: None,
            graphics: Default::default(),
            controls: Default::default(),
            loadout: Default::default(),
        }
    }
}

impl State {
    pub fn load(layout: &Layout) -> State {
        std::fs::read_to_string(layout.state_file())
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    }

    pub fn save(&self, layout: &Layout) -> Result<()> {
        crate::paths::ensure_dir(&layout.root)?;
        let tmp = layout.state_file().with_extension("json.tmp");
        std::fs::write(&tmp, serde_json::to_vec_pretty(self)?)?;
        std::fs::rename(tmp, layout.state_file())?;
        Ok(())
    }
}
