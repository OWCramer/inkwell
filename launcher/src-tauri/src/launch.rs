//! Starts the bundled emulator straight into the game.

use std::path::Path;
use std::process::{Child, Command, Stdio};

use anyhow::{Context, Result, bail};

use crate::paths::Layout;

pub fn spawn_game(layout: &Layout, game: &Path, persistent_id: u32, fullscreen: bool) -> Result<Child> {
    let exe = layout.emulator_exe();
    if !exe.exists() {
        bail!("the game runtime is not installed yet");
    }
    if !game.exists() {
        bail!("your game dump was moved or deleted: {}", game.display());
    }
    let mut cmd = Command::new(&exe);
    cmd.arg("--game").arg(game);
    if fullscreen {
        cmd.arg("--fullscreen");
    }
    cmd.arg("--account")
        .arg(format!("{persistent_id:08x}"))
        .current_dir(layout.runtime_dir())
        .stdin(Stdio::null());

    if cfg!(target_os = "linux") {
        // The AppImage has no portable mode; send its config/data to our profile.
        cmd.env("XDG_CONFIG_HOME", layout.xdg_dir())
            .env("XDG_DATA_HOME", layout.xdg_dir())
            .env("XDG_CACHE_HOME", layout.xdg_dir().join("cache"));
    }
    cmd.spawn().with_context(|| format!("could not start {}", exe.display()))
}
