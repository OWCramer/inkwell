//! Inkwell launcher: a Slippi-style front end for playing on a private
//! Splatoon network. The emulator is bundled, configured and launched by the
//! launcher; players only ever see this app and the game.

mod account;
mod archive;
mod controls;
mod download;
mod graphics;
mod selfupdate;
mod injector;
mod launch;
mod manifest;
mod packs;
mod paths;
mod runtime;
mod savedata;
mod setup;
mod state;
mod update;

use std::path::PathBuf;
use std::sync::Mutex;
use std::sync::atomic::{AtomicBool, Ordering};

use serde::Serialize;
use tauri::{AppHandle, Emitter, Manager, State as TauriState};

use manifest::{Manifest, NewsItem};
use paths::Layout;
use state::State;

const DEFAULT_MANIFEST_URL: &str = match option_env!("INKWELL_MANIFEST_URL") {
    Some(u) => u,
    None => "http://127.0.0.1:8790/manifest.json",
};

struct App {
    layout: Layout,
    manifest_url: String,
    state: Mutex<State>,
    manifest: Mutex<Option<Manifest>>,
    /// Why the last manifest fetch failed, shown when offline.
    server_error: Mutex<Option<String>>,
    busy: AtomicBool,
    running: AtomicBool,
}

impl App {
    fn snapshot(&self) -> State {
        self.state.lock().unwrap().clone()
    }
    fn update_state(&self, f: impl FnOnce(&mut State)) -> Result<(), String> {
        let mut s = self.state.lock().unwrap();
        f(&mut s);
        s.save(&self.layout).map_err(err)
    }
    fn manifest_cache(&self) -> PathBuf {
        self.layout.root.join("manifest.cache.json")
    }
}

fn err(e: impl std::fmt::Display) -> String {
    // `{:#}` on anyhow errors includes the context chain
    format!("{e:#}")
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct Status {
    network_name: Option<String>,
    manifest_url: String,
    online: bool,
    /// Why the update server couldn't be reached, when offline.
    server_error: Option<String>,
    game_path: Option<PathBuf>,
    /// The game update in use (installed by the launcher, or bundled in the game's .wua).
    game_update: Option<update::UpdateInfo>,
    /// Online play needs update 2.12.1 and it isn't there.
    needs_update: bool,
    online_files: setup::OnlineFiles,
    /// Account signed in through the launcher.
    account: Option<account::AccountInfo>,
    /// Whether this network supports signing in from the launcher.
    can_sign_in: bool,
    runtime_ready: bool,
    updates_pending: Vec<String>,
    packs: Vec<PackInfo>,
    news: Vec<NewsItem>,
    running: bool,
    busy: bool,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct PackInfo {
    id: String,
    name: String,
    version: String,
    description: String,
    installed: bool,
}

#[derive(Serialize, Clone)]
#[serde(rename_all = "camelCase")]
struct ProgressEvent {
    label: String,
    done: u64,
    total: Option<u64>,
}

fn emit_progress(app: &AppHandle, label: &str, done: u64, total: Option<u64>) {
    let _ = app.emit("progress", ProgressEvent { label: label.into(), done, total });
}

/// Fetch the manifest; fall back to the last good copy when offline.
async fn load_manifest(app: &App) -> (Option<Manifest>, bool) {
    match download::fetch_text(&app.manifest_url).await.and_then(|t| Manifest::parse(&t)) {
        Ok(m) => {
            *app.server_error.lock().unwrap() = None;
            if let Ok(json) = serde_json::to_vec_pretty(&m) {
                let _ = std::fs::create_dir_all(&app.layout.root);
                let _ = std::fs::write(app.manifest_cache(), json);
            }
            (Some(m), true)
        }
        Err(e) => {
            eprintln!("manifest fetch failed: {e:#}");
            *app.server_error.lock().unwrap() = Some(format!("{e:#}"));
            let cached = std::fs::read_to_string(app.manifest_cache())
                .ok()
                .and_then(|t| Manifest::parse(&t).ok());
            (cached, false)
        }
    }
}

fn build_status(app: &App, online: bool) -> Status {
    let s = app.snapshot();
    let m = app.manifest.lock().unwrap().clone();
    let mut updates = Vec::new();
    let mut packs = Vec::new();
    let mut runtime_ready = false;
    if let Some(m) = &m {
        match m.runtime_build() {
            Some((platform, _)) => {
                let tag = runtime::runtime_tag(m, platform);
                runtime_ready = s.runtime_installed.as_deref() == Some(tag.as_str())
                    && app.layout.emulator_exe().exists();
                if !runtime_ready {
                    updates.push(format!("Game runtime {}", m.runtime.version));
                }
            }
            None => updates.push("No runtime available for this computer".into()),
        }
        for p in &m.packs {
            let installed = s.packs.get(&p.id).is_some_and(|h| h.eq_ignore_ascii_case(&p.sha256));
            if !installed {
                updates.push(format!("{} {}", p.name, p.version));
            }
            packs.push(PackInfo {
                id: p.id.clone(),
                name: p.name.clone(),
                version: p.version.clone(),
                description: p.description.clone(),
                installed,
            });
        }
    }
    let game_update = current_update(app, &s);
    Status {
        network_name: m.as_ref().map(|m| m.network.name.clone()),
        manifest_url: app.manifest_url.clone(),
        online,
        server_error: if online { None } else { app.server_error.lock().unwrap().clone() },
        game_path: s.game_path.clone(),
        game_update,
        needs_update: !game_update.is_some_and(|u| u.is_current()),
        online_files: setup::online_files(&app.layout, s.persistent_id),
        account: s.account.clone(),
        can_sign_in: m.as_ref().is_some_and(|m| m.network.account_api.is_some()),
        runtime_ready,
        updates_pending: updates,
        packs,
        news: m.map(|m| m.news).unwrap_or_default(),
        running: app.running.load(Ordering::SeqCst),
        busy: app.busy.load(Ordering::SeqCst),
    }
}

#[tauri::command]
async fn refresh(app: TauriState<'_, App>) -> Result<Status, String> {
    let (m, online) = load_manifest(&app).await;
    *app.manifest.lock().unwrap() = m;
    Ok(build_status(&app, online))
}

#[tauri::command]
fn set_game_path(app: TauriState<'_, App>, path: PathBuf) -> Result<Status, String> {
    let resolved = setup::resolve_game_path(&path).map_err(err)?;
    app.update_state(|s| s.game_path = Some(resolved))?;
    Ok(build_status(&app, true))
}

/// The newest update available to the game: one the launcher installed, or one inside the game's .wua.
fn current_update(app: &App, s: &State) -> Option<update::UpdateInfo> {
    let bundled = s.game_path.as_deref().and_then(update::bundled_in_game);
    [update::installed(&app.layout), bundled].into_iter().flatten().max_by_key(|u| u.version)
}

#[tauri::command]
async fn set_update_path(handle: AppHandle, app: TauriState<'_, App>, path: PathBuf) -> Result<Status, String> {
    if app.busy.swap(true, Ordering::SeqCst) {
        return Err("busy, try again in a moment".into());
    }
    emit_progress(&handle, "Copying the game update", 0, None);
    let layout = app.layout.clone();
    let res = tauri::async_runtime::spawn_blocking(move || update::install(&layout, &path)).await;
    app.busy.store(false, Ordering::SeqCst);
    res.map_err(err)?.map_err(err)?;
    Ok(build_status(&app, true))
}

#[tauri::command]
fn import_online_files(
    app: TauriState<'_, App>,
    otp: PathBuf,
    seeprom: PathBuf,
    account: PathBuf,
) -> Result<Status, String> {
    if app.running.load(Ordering::SeqCst) {
        return Err("close the game first".into());
    }
    let pid = setup::import_online_files(&app.layout, &otp, &seeprom, &account).map_err(err)?;
    app.update_state(|s| {
        s.persistent_id = pid;
        s.account = None; // a dumped Wii U account, not one signed in here
    })?;
    Ok(build_status(&app, true))
}

/// The current manifest, fetching it if we don't have one yet.
async fn current_manifest(app: &App) -> Result<Manifest, String> {
    if let Some(m) = app.manifest.lock().unwrap().clone() {
        return Ok(m);
    }
    let (m, _) = load_manifest(app).await;
    *app.manifest.lock().unwrap() = m.clone();
    m.ok_or_else(|| "couldn't reach the network".to_string())
}

/// Turn an access token into installed online files for this account.
async fn finish_sign_in(
    app: &App,
    client: &account::AccountClient,
    token: &str,
    password: &str,
    guest: bool,
) -> Result<Status, String> {
    let profile = client.profile(token).await.map_err(err)?;
    let pid = app.snapshot().persistent_id;
    let dat = account::build_account_dat(&profile, password, pid, &account::random_uuid_hex()).map_err(err)?;
    account::install_online_files(&app.layout, &dat, pid).map_err(err)?;
    let info = account::AccountInfo {
        username: profile.username.clone(),
        mii_name: profile.mii.name.clone(),
        pid: profile.pid,
        guest,
    };
    app.update_state(|s| s.account = Some(info))?;
    Ok(build_status(app, true))
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct PackGraphics {
    id: String,
    name: String,
    categories: Vec<graphics::CategoryView>,
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct GraphicsView {
    settings: graphics::GraphicsSettings,
    /// Installed packs that offer presets. Empty until the first update has run.
    packs: Vec<PackGraphics>,
}

/// Presets of every installed pack, resolved against the player's choices.
fn pack_graphics(app: &App, settings: &graphics::GraphicsSettings) -> Vec<PackGraphics> {
    let m = app.manifest.lock().unwrap().clone();
    let Some(m) = m else { return Vec::new() };
    m.packs
        .iter()
        .filter_map(|p| {
            let rules = std::fs::read_to_string(app.layout.managed_packs_dir().join(&p.id).join("rules.txt")).ok()?;
            let categories = graphics::resolve(&graphics::parse_presets(&rules), settings.presets.get(&p.id));
            (!categories.is_empty()).then(|| PackGraphics { id: p.id.clone(), name: p.name.clone(), categories })
        })
        .collect()
}

fn graphics_view(app: &App) -> GraphicsView {
    let settings = app.snapshot().graphics;
    GraphicsView { packs: pack_graphics(app, &settings), settings }
}

#[tauri::command]
fn get_graphics(app: TauriState<'_, App>) -> GraphicsView {
    graphics_view(&app)
}

#[tauri::command]
fn set_graphics(app: TauriState<'_, App>, settings: graphics::GraphicsSettings) -> Result<GraphicsView, String> {
    ensure_not_running(&app)?;
    app.update_state(|s| s.graphics = settings.clamp())?;
    Ok(graphics_view(&app))
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct ControlsView {
    settings: controls::ControlSettings,
    /// (GamePad input, physical input or "") in display order.
    bindings: Vec<(String, String)>,
}

fn controls_view(app: &App) -> ControlsView {
    let settings = app.snapshot().controls;
    ControlsView { bindings: settings.bindings(), settings }
}

#[tauri::command]
fn get_controls(app: TauriState<'_, App>) -> ControlsView {
    controls_view(&app)
}

#[tauri::command]
fn set_controls(app: TauriState<'_, App>, settings: controls::ControlSettings) -> Result<ControlsView, String> {
    ensure_not_running(&app)?;
    let settings = settings.validate().map_err(err)?;
    app.update_state(|s| s.controls = settings)?;
    Ok(controls_view(&app))
}

#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
struct LoadoutView {
    loadout: savedata::Loadout,
    /// Weapon and gear lists from the network (catalog.json), None if never fetched.
    catalog: Option<serde_json::Value>,
    sub_abilities: Vec<&'static str>,
}

/// The network's weapon/gear catalog; falls back to the last good copy.
async fn load_catalog(app: &App) -> Option<serde_json::Value> {
    let cache = app.layout.root.join("catalog.cache.json");
    let fresh = async {
        let url = manifest::resolve_url(&app.manifest_url, "catalog.json").ok()?;
        let text = download::fetch_text(url.as_str()).await.ok()?;
        serde_json::from_str::<serde_json::Value>(&text).ok()
    }
    .await;
    if let Some(v) = &fresh {
        let _ = std::fs::write(&cache, v.to_string());
        return fresh;
    }
    std::fs::read_to_string(cache).ok().and_then(|t| serde_json::from_str(&t).ok())
}

#[tauri::command]
async fn get_loadout(app: TauriState<'_, App>) -> Result<LoadoutView, String> {
    Ok(LoadoutView {
        loadout: app.snapshot().loadout,
        catalog: load_catalog(&app).await,
        sub_abilities: savedata::SUB_ABILITIES.to_vec(),
    })
}

#[tauri::command]
fn set_loadout(app: TauriState<'_, App>, loadout: savedata::Loadout) -> Result<(), String> {
    ensure_not_running(&app)?;
    loadout.validate().map_err(err)?;
    app.update_state(|s| s.loadout = loadout)
}

fn ensure_not_running(app: &App) -> Result<(), String> {
    if app.running.load(Ordering::SeqCst) {
        return Err("close the game first".into());
    }
    Ok(())
}

#[tauri::command]
async fn sign_in(app: TauriState<'_, App>, username: String, password: String) -> Result<Status, String> {
    ensure_not_running(&app)?;
    let m = current_manifest(&app).await?;
    let client = account::AccountClient::new(&m.network).map_err(err)?;
    let token = client.login(&username, &password).await.map_err(err)?;
    finish_sign_in(&app, &client, &token, &password, false).await
}

/// Create a hidden guest account on the network and install it.
async fn create_guest(app: &App) -> Result<Status, String> {
    let m = current_manifest(app).await?;
    let client = account::AccountClient::new(&m.network).map_err(err)?;
    let g = account::guest_credentials();
    let form = account::SignUp {
        username: &g.username,
        email: &g.email,
        mii_name: account::GUEST_MII_NAME,
        password: &g.password,
    };
    let token = client.register(&form).await.map_err(err)?;
    finish_sign_in(app, &client, &token, &g.password, true).await
}

#[tauri::command]
async fn play_as_guest(app: TauriState<'_, App>) -> Result<Status, String> {
    ensure_not_running(&app)?;
    create_guest(&app).await
}

#[tauri::command]
async fn sign_up(
    app: TauriState<'_, App>,
    username: String,
    email: String,
    mii_name: String,
    password: String,
) -> Result<Status, String> {
    ensure_not_running(&app)?;
    let m = current_manifest(&app).await?;
    let client = account::AccountClient::new(&m.network).map_err(err)?;
    let form = account::SignUp { username: &username, email: &email, mii_name: &mii_name, password: &password };
    let token = client.register(&form).await.map_err(err)?;
    finish_sign_in(&app, &client, &token, &password, false).await
}

#[tauri::command]
fn sign_out(app: TauriState<'_, App>) -> Result<Status, String> {
    ensure_not_running(&app)?;
    let pid = app.snapshot().persistent_id;
    account::remove_account(&app.layout, pid).map_err(err)?;
    app.update_state(|s| s.account = None)?;
    Ok(build_status(&app, true))
}

/// Update everything, apply our settings, then start the game.
#[tauri::command]
async fn play(handle: AppHandle, app: TauriState<'_, App>) -> Result<(), String> {
    if app.running.load(Ordering::SeqCst) {
        return Err("the game is already running".into());
    }
    if app.busy.swap(true, Ordering::SeqCst) {
        return Err("already updating".into());
    }
    let result = prepare_and_launch(&handle, &app).await;
    app.busy.store(false, Ordering::SeqCst);
    result
}

async fn prepare_and_launch(handle: &AppHandle, app: &App) -> Result<(), String> {
    let game = app.snapshot().game_path.clone().ok_or("choose your game dump first")?;
    if !current_update(app, &app.snapshot()).is_some_and(|u| u.is_current()) {
        return Err("online play needs the game's last update (2.12.1): choose your update dump first".into());
    }

    // Nothing to play online with yet: make a guest, like "just press Play".
    let can_sign_in = current_manifest(app).await.is_ok_and(|m| m.network.account_api.is_some());
    if can_sign_in && !setup::online_files(&app.layout, app.snapshot().persistent_id).account {
        emit_progress(handle, "Creating a guest account", 0, None);
        create_guest(app).await?;
    }
    let mut s = app.snapshot();

    emit_progress(handle, "Checking for updates", 0, None);
    let (m, online) = load_manifest(app).await;
    let m = m.ok_or("could not reach the network's update server, and there is no saved copy yet")?;
    *app.manifest.lock().unwrap() = Some(m.clone());

    if online {
        let h = handle.clone();
        let on_rt = move |d, t| emit_progress(&h, "Downloading game runtime", d, t);
        if let Some(tag) = runtime::ensure_runtime(
            &app.layout,
            &m,
            &app.manifest_url,
            s.runtime_installed.as_deref(),
            &on_rt,
        )
        .await
        .map_err(err)?
        {
            s.runtime_installed = Some(tag);
            app.update_state(|st| st.runtime_installed = s.runtime_installed.clone())?;
        }

        let h = handle.clone();
        let on_pack = move |name: &str, d, t| emit_progress(&h, &format!("Updating {name}"), d, t);
        let mut installed = s.packs.clone();
        let res = packs::sync_packs(&app.layout, &m, &app.manifest_url, &mut installed, &on_pack).await;
        app.update_state(|st| st.packs = installed.clone())?;
        res.map_err(err)?;
    } else if !app.layout.emulator_exe().exists() {
        return Err("you're offline and the game runtime isn't installed yet".into());
    }

    emit_progress(handle, "Connecting to the network", 0, None);
    let pack_ids: Vec<String> = m.packs.iter().map(|p| p.id.clone()).collect();
    let presets = pack_graphics(app, &s.graphics)
        .into_iter()
        .map(|p| (p.id, p.categories.into_iter().map(|c| (c.name, c.selected)).collect()))
        .collect();
    injector::write_network_services(&app.layout, &m.network).map_err(err)?;
    injector::apply_settings(
        &app.layout,
        &injector::SettingsPlan {
            persistent_id: s.persistent_id,
            proxy_server: m.network.proxy_server.as_deref(),
            packs: &pack_ids,
            graphics: &s.graphics,
            presets: &presets,
        },
    )
    .map_err(err)?;

    controls::write_profile(&app.layout, &s.controls).map_err(err)?;
    account::repair_account_dat(&app.layout, s.persistent_id).map_err(err)?;
    savedata::write_loadout(&app.layout.mlc_dir(), s.persistent_id, &s.loadout)
        .map_err(|e| format!("couldn't set your loadout: {e:#}"))?;

    emit_progress(handle, "Starting", 0, None);
    let mut child = launch::spawn_game(&app.layout, &game, s.persistent_id, s.graphics.fullscreen).map_err(err)?;
    app.running.store(true, Ordering::SeqCst);
    if let Some(w) = handle.get_webview_window("main") {
        let _ = w.hide();
    }
    let h = handle.clone();
    std::thread::spawn(move || {
        let code = child.wait().ok().and_then(|s| s.code());
        h.state::<App>().running.store(false, Ordering::SeqCst);
        if let Some(w) = h.get_webview_window("main") {
            let _ = w.show();
            let _ = w.set_focus();
        }
        let _ = h.emit("game-exited", code);
    });
    Ok(())
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_process::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .plugin(tauri_plugin_opener::init())
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            let root = app.path().app_data_dir()?;
            let layout = Layout::new(root);
            let manifest_url =
                std::env::var("INKWELL_MANIFEST_URL").unwrap_or_else(|_| DEFAULT_MANIFEST_URL.to_string());
            app.manage(App {
                state: Mutex::new(State::load(&layout)),
                layout,
                manifest_url,
                manifest: Mutex::new(None),
                server_error: Mutex::new(None),
                busy: AtomicBool::new(false),
                running: AtomicBool::new(false),
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            refresh,
            set_game_path,
            set_update_path,
            import_online_files,
            sign_in,
            sign_up,
            sign_out,
            play_as_guest,
            get_graphics,
            set_graphics,
            get_controls,
            set_controls,
            get_loadout,
            set_loadout,
            play,
            selfupdate::check_launcher_update,
            selfupdate::install_launcher_update
        ])
        .run(tauri::generate_context!())
        .expect("error while running tauri application");
}

/// End-to-end check against a running update server (no game launch):
/// `INKWELL_E2E_MANIFEST=http://127.0.0.1:8790/manifest.json cargo test e2e -- --ignored --nocapture`
#[cfg(test)]
mod e2e {
    use super::*;

    #[tokio::test(flavor = "current_thread")]
    #[ignore]
    async fn full_sync_against_server() {
        let url = std::env::var("INKWELL_E2E_MANIFEST").expect("set INKWELL_E2E_MANIFEST");
        let dir = tempfile::tempdir().unwrap();
        let layout = Layout::new(dir.path());
        let m = Manifest::parse(&download::fetch_text(&url).await.unwrap()).unwrap();

        let tag = runtime::ensure_runtime(&layout, &m, &url, None, &|_, _| {}).await.unwrap();
        assert!(tag.is_some());
        assert!(layout.emulator_exe().exists(), "emulator installed");
        assert!(layout.profile_dir().is_dir(), "portable profile created");
        // second run is a no-op
        assert!(runtime::ensure_runtime(&layout, &m, &url, tag.as_deref(), &|_, _| {}).await.unwrap().is_none());

        let mut installed = Default::default();
        let report = packs::sync_packs(&layout, &m, &url, &mut installed, &|_, _, _| {}).await.unwrap();
        assert_eq!(report.installed.len(), m.packs.len());
        for p in &m.packs {
            assert!(layout.managed_packs_dir().join(&p.id).join("rules.txt").exists());
        }
        let again = packs::sync_packs(&layout, &m, &url, &mut installed, &|_, _, _| {}).await.unwrap();
        assert!(again.installed.is_empty(), "nothing to do when up to date");

        injector::write_network_services(&layout, &m.network).unwrap();
        let ids: Vec<String> = m.packs.iter().map(|p| p.id.clone()).collect();
        injector::apply_settings(&layout, &injector::SettingsPlan { persistent_id: 0x8000_0001, proxy_server: m.network.proxy_server.as_deref(), packs: &ids, graphics: &Default::default(), presets: &Default::default() }).unwrap();
        println!("profile at {}", layout.profile_dir().display());
        for f in ["settings.xml", "network_services.xml"] {
            println!("--- {f}\n{}", std::fs::read_to_string(layout.profile_dir().join(f)).unwrap());
        }
        println!("--- emulator: {} (version: {})", layout.emulator_exe().display(),
            String::from_utf8_lossy(&std::process::Command::new(layout.emulator_exe()).arg("--version").output().map(|o| o.stdout).unwrap_or_default()).trim());
    }
}

/// Signs in to the local dev account and checks the generated account.dat
/// matches the one pretendo-docker's own script made for it (except the
/// random Uuid). Needs the stack running and server/dev-account.local.json:
/// `INKWELL_E2E_MANIFEST=http://127.0.0.1:8790/manifest.json cargo test sign_in_e2e -- --ignored --nocapture`
#[cfg(test)]
mod sign_in_e2e {
    use super::*;

    #[tokio::test(flavor = "current_thread")]
    #[ignore]
    async fn sign_in_matches_stack_generator() {
        let url = std::env::var("INKWELL_E2E_MANIFEST").expect("set INKWELL_E2E_MANIFEST");
        let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../server");
        let creds: serde_json::Value =
            serde_json::from_str(&std::fs::read_to_string(root.join("dev-account.local.json")).unwrap()).unwrap();
        let (user, pass) = (creds["username"].as_str().unwrap(), creds["password"].as_str().unwrap());
        let reference = std::fs::read_to_string(
            root.join("dev-online-files/mlc01/usr/save/system/act/80000001/account.dat"),
        )
        .unwrap();

        let m = Manifest::parse(&download::fetch_text(&url).await.unwrap()).unwrap();
        let client = account::AccountClient::new(&m.network).unwrap();

        // wrong password is rejected with the server's message
        let bad = client.login(user, "not-the-password1").await.unwrap_err();
        println!("wrong password -> {bad:#}");

        let token = client.login(user, pass).await.unwrap();
        let profile = client.profile(&token).await.unwrap();
        let ours = account::build_account_dat(&profile, pass, 0x8000_0001, "x").unwrap();

        let strip = |s: &str| s.lines().filter(|l| !l.starts_with("Uuid=")).map(str::to_owned).collect::<Vec<_>>();
        let (a, b) = (strip(&ours), strip(&reference));
        for (x, y) in a.iter().zip(&b) {
            if x != y {
                let key = x.split('=').next().unwrap();
                panic!("field {key} differs from the stack's generator");
            }
        }
        assert_eq!(a.len(), b.len(), "same number of fields");
        assert_eq!(ours.ends_with('\n'), reference.ends_with('\n'));
        println!("account.dat matches the stack generator ({} fields, Uuid excluded)", a.len());
    }

    /// Creates a throwaway account (random name/password, not saved) through the
    /// launcher's sign-up path and installs its online files into a temp profile.
    #[tokio::test(flavor = "current_thread")]
    #[ignore]
    async fn sign_up_installs_online_files() {
        let url = std::env::var("INKWELL_E2E_MANIFEST").expect("set INKWELL_E2E_MANIFEST");
        let m = Manifest::parse(&download::fetch_text(&url).await.unwrap()).unwrap();
        let client = account::AccountClient::new(&m.network).unwrap();
        let suffix = &account::random_uuid_hex()[..8];
        let (user, pass) = (format!("ink{suffix}"), format!("pw-{suffix}9"));
        let form = account::SignUp { username: &user, email: &format!("{user}@inkwell.test"), mii_name: "Tester", password: &pass };
        let token = client.register(&form).await.unwrap();

        // the same username can't be taken twice
        let dup = client.register(&form).await.unwrap_err();
        println!("duplicate sign-up -> {dup:#}");

        let profile = client.profile(&token).await.unwrap();
        assert_eq!(profile.username, user);
        let dir = tempfile::tempdir().unwrap();
        let layout = Layout::new(dir.path());
        let dat = account::build_account_dat(&profile, &pass, 0x8000_0001, &account::random_uuid_hex()).unwrap();
        account::install_online_files(&layout, &dat, 0x8000_0001).unwrap();
        let files = setup::online_files(&layout, 0x8000_0001);
        assert!(files.otp && files.seeprom && files.account, "all online files present");
        println!("signed up as a throwaway test user; online files installed");
    }

    /// Guest play: hidden account with generated credentials, accepted by the server.
    #[tokio::test(flavor = "current_thread")]
    #[ignore]
    async fn guest_account_is_accepted() {
        let url = std::env::var("INKWELL_E2E_MANIFEST").expect("set INKWELL_E2E_MANIFEST");
        let m = Manifest::parse(&download::fetch_text(&url).await.unwrap()).unwrap();
        let client = account::AccountClient::new(&m.network).unwrap();
        let g = account::guest_credentials();
        let form = account::SignUp {
            username: &g.username,
            email: &g.email,
            mii_name: account::GUEST_MII_NAME,
            password: &g.password,
        };
        let token = client.register(&form).await.unwrap();
        let profile = client.profile(&token).await.unwrap();
        assert_eq!(profile.mii.name, "Guest");
        // the generated password really works for logging in
        client.login(&g.username, &g.password).await.unwrap();
        let dir = tempfile::tempdir().unwrap();
        let layout = Layout::new(dir.path());
        let dat = account::build_account_dat(&profile, &g.password, 0x8000_0001, &account::random_uuid_hex()).unwrap();
        account::install_online_files(&layout, &dat, 0x8000_0001).unwrap();
        assert!(setup::online_files(&layout, 0x8000_0001).account);
        println!("guest account {} created and installed", g.username);
    }
}
