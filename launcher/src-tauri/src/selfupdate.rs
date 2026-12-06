//! Updates the launcher itself (Tauri updater), like Slippi's launcher does.
//!
//! The update feed lives next to the game manifest: `{manifest dir}/launcher/latest.json`
//! in Tauri's static JSON format. Updates must be signed with the key whose public half
//! is `plugins.updater.pubkey` in tauri.conf.json.

use serde::Serialize;
use tauri::{AppHandle, Manager};
use tauri_plugin_updater::{Update, UpdaterExt};

use crate::App;

#[derive(Serialize, Clone)]
#[serde(rename_all = "camelCase")]
pub struct LauncherUpdate {
    pub version: String,
    pub current: String,
    pub notes: Option<String>,
}

async fn find(handle: &AppHandle) -> Result<Option<Update>, String> {
    let app = handle.state::<App>();
    let url = crate::manifest::resolve_url(&app.manifest_url, "launcher/latest.json").map_err(|e| e.to_string())?;
    let updater = handle
        .updater_builder()
        .endpoints(vec![url])
        .map_err(|e| e.to_string())?
        .build()
        .map_err(|e| e.to_string())?;
    updater.check().await.map_err(|e| e.to_string())
}

/// A newer launcher, if the update feed has one. Errors (offline, no feed yet)
/// read as "no update": the launcher must keep working without the feed.
#[tauri::command]
pub async fn check_launcher_update(handle: AppHandle) -> Option<LauncherUpdate> {
    match find(&handle).await {
        Ok(Some(u)) => Some(LauncherUpdate { version: u.version.clone(), current: u.current_version.clone(), notes: u.body.clone() }),
        Ok(None) => None,
        Err(e) => {
            eprintln!("launcher update check failed: {e}");
            None
        }
    }
}

/// Downloads and installs the update, then restarts into it.
#[tauri::command]
pub async fn install_launcher_update(handle: AppHandle) -> Result<(), String> {
    if handle.state::<App>().running.load(std::sync::atomic::Ordering::SeqCst) {
        return Err("Close the game before updating the launcher.".into());
    }
    let update = find(&handle).await?.ok_or("The launcher is already up to date.")?;
    update.download_and_install(|_, _| {}, || {}).await.map_err(|e| e.to_string())?;
    handle.restart();
}
