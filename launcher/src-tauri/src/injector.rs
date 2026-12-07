//! The "injector": points the bundled emulator at our network and applies
//! launcher-managed settings, without the player ever opening Cemu.
//!
//! Cemu reads two files from its profile folder:
//! - `network_services.xml`: URLs for its "Custom" network service.
//! - `settings.xml`: which network each account uses, which graphic packs
//!   (our mods) are enabled, and everything else.
//!
//! We rewrite `network_services.xml` entirely (it is ours), and edit only our
//! own entries in `settings.xml` so Cemu's other settings survive. Cemu saves
//! `settings.xml` when it exits, so never call this while the game is running.

use std::path::Path;

use anyhow::{Context, Result};
use xmltree::{Element, EmitterConfig, XMLNode};

use std::collections::BTreeMap;

use crate::graphics::GraphicsSettings;
use crate::manifest::{NETWORK_URL_KEYS, Network};
use crate::paths::{Layout, MANAGED_PACK_DIR};

/// Cemu's `GraphicAPI` enum: OpenGL=0, Vulkan=1.
pub const GRAPHIC_API_VULKAN: &str = "1";
/// Cemu's `IAudioAPI::Cubeb`: available on every platform we ship.
const AUDIO_API_CUBEB: &str = "3";

/// Cemu's `NetworkService` enum: Offline=0, Nintendo=1, Pretendo=2, Custom=3.
pub const NETWORK_SERVICE_CUSTOM: u32 = 3;

pub struct SettingsPlan<'a> {
    pub persistent_id: u32,
    /// HTTP proxy for the emulator, or None for a direct connection.
    pub proxy_server: Option<&'a str>,
    /// Pack ids to enable (installed under graphicPacks/_managed/<id>/).
    pub packs: &'a [String],
    pub graphics: &'a GraphicsSettings,
    /// pack id -> (category, preset) in effect, resolved against the installed rules.txt.
    pub presets: &'a BTreeMap<String, Vec<(String, String)>>,
}

/// Cemu `ScreenPosition`: 0 disabled, 1 top left.
const OVERLAY_TOP_LEFT: &str = "1";
const OVERLAY_DISABLED: &str = "0";

pub fn write_network_services(layout: &Layout, network: &Network) -> Result<()> {
    let mut root = Element::new("content");
    push_text(&mut root, "networkname", &network.name);
    push_text(
        &mut root,
        "disablesslverification",
        if network.disable_ssl_verification { "true" } else { "false" },
    );
    let mut urls = Element::new("urls");
    for key in NETWORK_URL_KEYS {
        if let Some(u) = network.urls.get(key) {
            push_text(&mut urls, key, u);
        }
    }
    root.children.push(XMLNode::Element(urls));
    write_xml(&layout.profile_dir().join("network_services.xml"), &root)
}

pub fn apply_settings(layout: &Layout, plan: &SettingsPlan) -> Result<()> {
    let path = layout.profile_dir().join("settings.xml");
    let mut root = match std::fs::read(&path) {
        Ok(bytes) => Element::parse(bytes.as_slice()).context("Cemu settings.xml is unreadable")?,
        Err(_) => Element::new("content"),
    };

    // Keep the emulator quiet, self-contained and invisible as "Cemu".
    // The launcher skips Cemu's first-run wizard, so anything it would have
    // set up has to be set here.
    set_text(&mut root, "mlc_path", ""); // default: <profile>/mlc01
    set_text(&mut root, "play_boot_sound", "false");
    set_text(&mut root, "check_update", "false"); // the launcher owns updates
    set_text(&mut root, "receive_untested_updates", "false");
    set_text(&mut root, "use_discord_presence", "false"); // would show "Cemu" in Discord
    set_text(&mut root, "macos_disclaimer", "true"); // one-time Cemu dialog: mark as seen
    set_text(&mut root, "fullscreen_menubar", "false");
    // Graphics: Vulkan. If settings.xml has no <Graphic><api>, Cemu 2.6 falls
    // back to OpenGL (0), which its macOS build can't use: it crashes as soon
    // as the game starts rendering.
    let g = plan.graphics;
    let graphic = child_mut(&mut root, "Graphic");
    set_text(graphic, "api", GRAPHIC_API_VULKAN);
    set_text(graphic, "VSync", &g.vsync.to_string());
    set_text(graphic, "UpscaleFilter", &g.upscale_filter.to_string());
    set_text(graphic, "DownscaleFilter", &g.downscale_filter.to_string());
    set_text(graphic, "FullscreenScaling", if g.stretch { "1" } else { "0" });
    let overlay = child_mut(graphic, "Overlay");
    set_text(overlay, "Position", if g.show_fps { OVERLAY_TOP_LEFT } else { OVERLAY_DISABLED });
    set_text(overlay, "FPS", "true");
    // Audio: Cemu plays nothing until an output device is chosen (its wizard
    // normally does this). Use cubeb's system default device, which follows
    // whatever the player has selected in their OS.
    let audio = child_mut(&mut root, "Audio");
    set_text(audio, "api", AUDIO_API_CUBEB);
    set_text(audio, "TVDevice", "default");
    set_text(audio, "TVChannels", "1"); // stereo
    set_text(audio, "TVVolume", "70");
    set_text(&mut root, "fullscreen", if g.fullscreen { "true" } else { "false" });
    set_text(&mut root, "proxy_server", plan.proxy_server.unwrap_or(""));

    // Where the emulator looks for the game update the player supplied.
    let paths = child_mut(&mut root, "GamePaths");
    paths.children.clear();
    push_text(paths, "Entry", &layout.titles_dir().to_string_lossy());

    // Active account.
    let account = child_mut(&mut root, "Account");
    set_text(account, "PersistentId", &plan.persistent_id.to_string());

    // That account uses our network (Cemu's "Custom" service).
    let services = child_mut(&mut root, "AccountService");
    let pid = plan.persistent_id.to_string();
    services.children.retain(|n| {
        !matches!(n, XMLNode::Element(e) if e.name == "SelectedService"
            && e.attributes.get("PersistentId") == Some(&pid))
    });
    let mut sel = Element::new("SelectedService");
    sel.attributes.insert("PersistentId".into(), pid);
    sel.attributes.insert("Service".into(), NETWORK_SERVICE_CUSTOM.to_string());
    services.children.push(XMLNode::Element(sel));

    // Graphic packs: replace our managed entries, keep any others.
    let managed_prefix = format!("graphicPacks/{MANAGED_PACK_DIR}/");
    let gp = child_mut(&mut root, "GraphicPack");
    gp.children.retain(|n| {
        !matches!(n, XMLNode::Element(e) if e.name == "Entry"
            && e.attributes.get("filename").is_some_and(|f| f.replace('\\', "/").starts_with(&managed_prefix)))
    });
    for id in plan.packs {
        let mut entry = Element::new("Entry");
        entry.attributes.insert("filename".into(), Layout::pack_rules_rel(id));
        for (category, preset) in plan.presets.get(id).into_iter().flatten() {
            let mut p = Element::new("Preset");
            push_text(&mut p, "category", category);
            push_text(&mut p, "preset", preset);
            entry.children.push(XMLNode::Element(p));
        }
        gp.children.push(XMLNode::Element(entry));
    }

    write_xml(&path, &root)
}

fn child_mut<'a>(parent: &'a mut Element, name: &str) -> &'a mut Element {
    if parent.get_child(name).is_none() {
        parent.children.push(XMLNode::Element(Element::new(name)));
    }
    parent.get_mut_child(name).expect("just inserted")
}

fn set_text(parent: &mut Element, name: &str, value: &str) {
    let el = child_mut(parent, name);
    el.children = vec![XMLNode::Text(value.to_string())];
}

fn push_text(parent: &mut Element, name: &str, value: &str) {
    let mut el = Element::new(name);
    el.children.push(XMLNode::Text(value.to_string()));
    parent.children.push(XMLNode::Element(el));
}

fn write_xml(path: &Path, root: &Element) -> Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let tmp = path.with_extension("xml.tmp");
    {
        let f = std::fs::File::create(&tmp)?;
        root.write_with_config(f, EmitterConfig::new().perform_indent(true))?;
    }
    std::fs::rename(&tmp, path)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn layout() -> (tempfile::TempDir, Layout) {
        let d = tempfile::tempdir().unwrap();
        let l = Layout::new(d.path());
        std::fs::create_dir_all(l.profile_dir()).unwrap();
        (d, l)
    }

    #[test]
    fn writes_network_services_in_cemu_format() {
        let (_d, l) = layout();
        let mut urls = BTreeMap::new();
        urls.insert("act".to_string(), "https://account.example".to_string());
        urls.insert("boss".to_string(), "https://npts.example/p01/tasksheet".to_string());
        let net = Network { name: "Inkwell".into(), disable_ssl_verification: true, proxy_server: None, account_api: None, urls };
        write_network_services(&l, &net).unwrap();
        let xml = std::fs::read_to_string(l.profile_dir().join("network_services.xml")).unwrap();
        let root = Element::parse(xml.as_bytes()).unwrap();
        assert_eq!(root.name, "content");
        assert_eq!(root.get_child("networkname").unwrap().get_text().unwrap(), "Inkwell");
        assert_eq!(root.get_child("disablesslverification").unwrap().get_text().unwrap(), "true");
        let u = root.get_child("urls").unwrap();
        assert_eq!(u.get_child("act").unwrap().get_text().unwrap(), "https://account.example");
        assert!(u.get_child("olv").is_none(), "unset urls fall back to Cemu defaults");
    }

    #[test]
    fn edits_settings_and_preserves_unrelated_values() {
        let (_d, l) = layout();
        std::fs::write(
            l.profile_dir().join("settings.xml"),
            r#"<?xml version="1.0" encoding="UTF-8"?>
<content>
  <console_language>1</console_language>
  <Graphic>
    <api>0</api>
    <VSync>1</VSync>
  </Graphic>
  <GraphicPack>
    <Entry filename="graphicPacks/someone_else/rules.txt"/>
    <Entry filename="graphicPacks/_managed/old-pack/rules.txt"/>
  </GraphicPack>
  <AccountService>
    <SelectedService PersistentId="2147483649" Service="2"/>
    <SelectedService PersistentId="2147483650" Service="1"/>
  </AccountService>
</content>"#,
        )
        .unwrap();

        let graphics = GraphicsSettings { vsync: 2, show_fps: true, ..Default::default() };
        let mut presets = BTreeMap::new();
        presets.insert("core".to_string(), vec![("TV Resolution".to_string(), "1920x1080 (Full HD)".to_string())]);
        let plan = SettingsPlan {
            persistent_id: 0x8000_0001,
            proxy_server: Some("http://10.0.0.5:8080"),
            packs: &["core".into()],
            graphics: &graphics,
            presets: &presets,
        };
        apply_settings(&l, &plan).unwrap();
        // idempotent
        apply_settings(&l, &plan).unwrap();

        let xml = std::fs::read_to_string(l.profile_dir().join("settings.xml")).unwrap();
        let root = Element::parse(xml.as_bytes()).unwrap();
        assert_eq!(root.get_child("console_language").unwrap().get_text().unwrap(), "1");
        let graphic = root.get_child("Graphic").unwrap();
        assert_eq!(graphic.get_child("VSync").unwrap().get_text().unwrap(), "2");
        assert_eq!(graphic.get_child("Overlay").unwrap().get_child("Position").unwrap().get_text().unwrap(), "1");
        assert_eq!(root.get_child("fullscreen").unwrap().get_text().unwrap(), "true");
        let managed = root
            .get_child("GraphicPack")
            .unwrap()
            .children
            .iter()
            .filter_map(|n| n.as_element())
            .find(|e| e.attributes["filename"].contains("_managed/core"))
            .unwrap();
        let preset = managed.get_child("Preset").unwrap();
        assert_eq!(preset.get_child("category").unwrap().get_text().unwrap(), "TV Resolution");
        assert_eq!(preset.get_child("preset").unwrap().get_text().unwrap(), "1920x1080 (Full HD)");
        assert_eq!(root.get_child("proxy_server").unwrap().get_text().unwrap(), "http://10.0.0.5:8080");
        assert_eq!(root.get_child("Graphic").unwrap().get_child("api").unwrap().get_text().unwrap(), "1");
        assert_eq!(root.get_child("check_update").unwrap().get_text().unwrap(), "false");
        let audio = root.get_child("Audio").unwrap();
        assert_eq!(audio.get_child("api").unwrap().get_text().unwrap(), "3");
        assert_eq!(audio.get_child("TVDevice").unwrap().get_text().unwrap(), "default");
        assert_eq!(root.get_child("use_discord_presence").unwrap().get_text().unwrap(), "false");
        assert_eq!(
            root.get_child("Account").unwrap().get_child("PersistentId").unwrap().get_text().unwrap(),
            "2147483649"
        );

        let files: Vec<_> = root
            .get_child("GraphicPack")
            .unwrap()
            .children
            .iter()
            .filter_map(|n| n.as_element())
            .map(|e| e.attributes["filename"].clone())
            .collect();
        assert_eq!(
            files,
            ["graphicPacks/someone_else/rules.txt", "graphicPacks/_managed/core/rules.txt"]
        );

        let services: Vec<_> = root
            .get_child("AccountService")
            .unwrap()
            .children
            .iter()
            .filter_map(|n| n.as_element())
            .map(|e| (e.attributes["PersistentId"].clone(), e.attributes["Service"].clone()))
            .collect();
        assert_eq!(
            services,
            [("2147483650".into(), "1".into()), ("2147483649".into(), "3".into())]
        );
    }
}
