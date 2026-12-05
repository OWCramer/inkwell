//! Installs and updates the bundled emulator runtime.
//!
//! The runtime folder holds the emulator binaries plus its profile folder
//! (settings, saves, mods). Updating the runtime replaces the binaries only;
//! the profile is always kept.

use std::path::Path;

use anyhow::{Context, Result, bail};

use crate::download::{Progress, download_verified};
use crate::manifest::{ArchiveKind, Manifest, resolve_url};
use crate::paths::Layout;

/// Identifier stored in state to know whether the installed runtime is current.
pub fn runtime_tag(manifest: &Manifest, platform: &str) -> String {
    format!("{:?}-{}-{}", manifest.runtime.backend, manifest.runtime.version, platform).to_lowercase()
}

/// Returns true if anything was installed.
pub async fn ensure_runtime(
    layout: &Layout,
    manifest: &Manifest,
    manifest_url: &str,
    installed: Option<&str>,
    progress: Progress<'_>,
) -> Result<Option<String>> {
    let (platform, build) = manifest
        .runtime_build()
        .context("this network has no game runtime for your computer yet")?;
    let tag = runtime_tag(manifest, platform);
    if installed == Some(tag.as_str()) && layout.emulator_exe().exists() {
        return Ok(None);
    }

    let url = resolve_url(manifest_url, &build.url)?;
    let ext = match build.kind {
        ArchiveKind::Dmg => "dmg",
        ArchiveKind::Zip => "zip",
        ArchiveKind::Appimage => "AppImage",
    };
    let archive = download_verified(
        url.as_str(),
        &build.sha256,
        &layout.downloads_dir(),
        &format!("runtime-{tag}.{ext}"),
        progress,
    )
    .await?;

    let layout = layout.clone();
    let kind = build.kind;
    tokio::task::spawn_blocking(move || install(&layout, kind, &archive)).await??;
    Ok(Some(tag))
}

fn install(layout: &Layout, kind: ArchiveKind, archive: &Path) -> Result<()> {
    let rt = layout.runtime_dir();
    std::fs::create_dir_all(&rt)?;
    clear_binaries(layout)?;
    match kind {
        ArchiveKind::Dmg => install_dmg(archive, &rt)?,
        ArchiveKind::Zip => crate::archive::extract_zip(archive, &rt, true)?,
        ArchiveKind::Appimage => {
            let dest = rt.join("Cemu.AppImage");
            std::fs::copy(archive, &dest)?;
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                std::fs::set_permissions(&dest, std::fs::Permissions::from_mode(0o755))?;
            }
        }
    }
    // Creating the profile folder is what puts Cemu in portable mode.
    std::fs::create_dir_all(layout.profile_dir())?;
    if !layout.emulator_exe().exists() {
        bail!(
            "runtime archive did not contain the expected program at {}",
            layout.emulator_exe().display()
        );
    }
    Ok(())
}

/// Remove everything in the runtime folder except the emulator profile.
fn clear_binaries(layout: &Layout) -> Result<()> {
    let keep = ["portable", "xdg"];
    for entry in std::fs::read_dir(layout.runtime_dir())? {
        let entry = entry?;
        if keep.iter().any(|k| entry.file_name() == *k) {
            continue;
        }
        let p = entry.path();
        if entry.file_type()?.is_dir() {
            std::fs::remove_dir_all(&p)?;
        } else {
            std::fs::remove_file(&p)?;
        }
    }
    Ok(())
}

#[cfg(target_os = "macos")]
fn install_dmg(dmg: &Path, rt: &Path) -> Result<()> {
    use std::process::Command;
    let mount = tempdir_in(rt.parent().unwrap_or(rt))?;
    let status = Command::new("hdiutil")
        .args(["attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint"])
        .arg(&mount)
        .arg(dmg)
        .stdout(std::process::Stdio::null())
        .stderr(std::process::Stdio::null())
        .status()?;
    if !status.success() {
        bail!("could not open the runtime disk image");
    }
    let result = (|| -> Result<()> {
        let app = std::fs::read_dir(&mount)?
            .filter_map(|e| e.ok())
            .map(|e| e.path())
            .find(|p| p.extension().is_some_and(|e| e == "app"))
            .context("runtime disk image has no .app inside")?;
        let status = Command::new("ditto").arg(&app).arg(rt.join("Cemu.app")).stderr(std::process::Stdio::null()).status()?;
        if !status.success() {
            bail!("could not copy the runtime out of its disk image");
        }
        Ok(())
    })();
    let _ = Command::new("hdiutil").args(["detach", "-quiet"]).arg(&mount).status();
    let _ = std::fs::remove_dir(&mount);
    result?;
    // Downloaded by us, not a browser, but clear quarantine just in case.
    let _ = Command::new("xattr")
        .args(["-dr", "com.apple.quarantine"])
        .arg(rt.join("Cemu.app"))
        .status();
    Ok(())
}

#[cfg(not(target_os = "macos"))]
fn install_dmg(_dmg: &Path, _rt: &Path) -> Result<()> {
    bail!("disk images can only be installed on macOS")
}

#[cfg(target_os = "macos")]
fn tempdir_in(parent: &Path) -> Result<std::path::PathBuf> {
    let p = parent.join(format!("mnt-{}", std::process::id()));
    std::fs::create_dir_all(&p)?;
    Ok(p)
}
