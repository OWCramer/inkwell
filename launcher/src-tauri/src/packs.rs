//! Mod packs: the launcher's "game update" channel.
//!
//! A pack is a zip in Cemu's graphic-pack format: a `rules.txt` plus optional
//! code patches and `content/` / `aoc/` folders that replace game files at load
//! time. That covers custom weapons, maps, text, balance tweaks and game-mode
//! code patches, without modifying the player's game dump.
//!
//! Packs live in `graphicPacks/_managed/<id>/`. The manifest is the source of
//! truth: on sync, new or changed packs are installed and anything in the
//! managed folder that the manifest no longer lists is deleted.

use std::collections::BTreeMap;

use anyhow::{Context, Result, bail};

use crate::download::{Progress, download_verified};
use crate::manifest::{Manifest, resolve_url};
use crate::paths::Layout;

#[derive(Debug, Default, PartialEq, Eq)]
pub struct SyncReport {
    pub installed: Vec<String>,
    pub removed: Vec<String>,
}

/// Bring `graphicPacks/_managed` in line with the manifest. `installed` maps
/// pack id -> sha256 of what is on disk, and is updated in place.
pub async fn sync_packs(
    layout: &Layout,
    manifest: &Manifest,
    manifest_url: &str,
    installed: &mut BTreeMap<String, String>,
    progress: &(dyn Fn(&str, u64, Option<u64>) + Send + Sync),
) -> Result<SyncReport> {
    let mut report = SyncReport::default();
    let managed = layout.managed_packs_dir();
    std::fs::create_dir_all(&managed)?;

    for pack in &manifest.packs {
        let dir = managed.join(&pack.id);
        let current = installed.get(&pack.id).is_some_and(|h| h.eq_ignore_ascii_case(&pack.sha256));
        if current && dir.join("rules.txt").exists() {
            continue;
        }
        let url = resolve_url(manifest_url, &pack.url)?;
        let on_progress: Progress = &|done, total| progress(&pack.name, done, total);
        let zip = download_verified(
            url.as_str(),
            &pack.sha256,
            &layout.downloads_dir(),
            &format!("pack-{}-{}.zip", pack.id, &pack.sha256[..12]),
            on_progress,
        )
        .await
        .with_context(|| format!("downloading {}", pack.name))?;

        let staging = managed.join(format!(".{}.new", pack.id));
        let dir2 = dir.clone();
        let id = pack.id.clone();
        tokio::task::spawn_blocking(move || -> Result<()> {
            let _ = std::fs::remove_dir_all(&staging);
            crate::archive::extract_zip(&zip, &staging, true)?;
            if !staging.join("rules.txt").exists() {
                let _ = std::fs::remove_dir_all(&staging);
                bail!("pack `{id}` has no rules.txt");
            }
            let _ = std::fs::remove_dir_all(&dir2);
            std::fs::rename(&staging, &dir2)?;
            let _ = std::fs::remove_file(&zip);
            Ok(())
        })
        .await??;

        installed.insert(pack.id.clone(), pack.sha256.to_ascii_lowercase());
        report.installed.push(pack.id.clone());
    }

    // Remove packs the manifest dropped (and any leftovers in our folder).
    let wanted: Vec<&str> = manifest.packs.iter().map(|p| p.id.as_str()).collect();
    for entry in std::fs::read_dir(&managed)? {
        let entry = entry?;
        let name = entry.file_name().to_string_lossy().into_owned();
        if wanted.contains(&name.as_str()) {
            continue;
        }
        let p = entry.path();
        if entry.file_type()?.is_dir() {
            std::fs::remove_dir_all(&p)?;
        } else {
            std::fs::remove_file(&p)?;
        }
        if !name.starts_with('.') {
            report.removed.push(name.clone());
        }
        installed.remove(&name);
    }
    installed.retain(|id, _| wanted.contains(&id.as_str()));
    Ok(report)
}
