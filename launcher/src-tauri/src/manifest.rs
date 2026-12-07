//! The update manifest the launcher pulls from the network's update server.
//!
//! One JSON document drives everything the launcher installs: which network
//! the game talks to, which emulator build to run, and which mod packs to
//! install. Publishing a new manifest is how you ship an update to every
//! player. Relative URLs are resolved against the manifest's own URL.

use std::collections::BTreeMap;

use anyhow::{Context, Result, bail};
use serde::{Deserialize, Serialize};
use url::Url;

pub const SCHEMA_VERSION: u32 = 1;

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Manifest {
    pub schema: u32,
    pub network: Network,
    pub runtime: Runtime,
    #[serde(default)]
    pub game: Game,
    #[serde(default)]
    pub packs: Vec<Pack>,
    #[serde(default)]
    pub news: Vec<NewsItem>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Network {
    /// Shown in the launcher, and written as Cemu's custom network name.
    pub name: String,
    /// Lets players connect to servers with self-signed certificates.
    #[serde(default)]
    pub disable_ssl_verification: bool,
    /// Optional HTTP proxy for the emulator's web requests, e.g.
    /// `http://192.168.0.10:8080`. The self-hosted stack's mitmproxy uses this
    /// to route Pretendo hostnames to our servers. Omit when the URLs point
    /// straight at our own domain.
    #[serde(default)]
    pub proxy_server: Option<String>,
    /// Base URL of the account API (Pretendo's `api.pretendo.cc` equivalent),
    /// used for signing in and creating accounts from the launcher.
    #[serde(default)]
    pub account_api: Option<String>,
    /// Service URLs. Keys match Cemu's network_services.xml:
    /// act, ecs, nus, ias, ccsu, ccs, idbe, boss, tagaya, olv.
    pub urls: BTreeMap<String, String>,
}

/// Which program actually runs the game. Only `cemu` exists today; the field
/// exists so a native port (e.g. SplatPC) can be added as another backend.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Backend {
    #[default]
    Cemu,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Runtime {
    #[serde(default)]
    pub backend: Backend,
    pub version: String,
    /// Keyed by platform, e.g. `macos-x64`, `windows-x64`, `linux-x64`.
    pub platforms: BTreeMap<String, RuntimeBuild>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct RuntimeBuild {
    pub url: String,
    pub sha256: String,
    pub kind: ArchiveKind,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ArchiveKind {
    /// macOS disk image containing Cemu.app
    Dmg,
    /// Windows zip containing Cemu.exe (optionally in one top-level folder)
    Zip,
    /// Linux AppImage
    Appimage,
}

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Game {
    /// Title IDs the network supports (all regions), hex without separators.
    #[serde(default)]
    pub title_ids: Vec<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Pack {
    /// Stable id; also the folder name. Lowercase letters, digits and dashes.
    pub id: String,
    pub name: String,
    pub version: String,
    pub url: String,
    pub sha256: String,
    #[serde(default)]
    pub description: String,
}

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Clone, Debug, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct NewsItem {
    pub title: String,
    #[serde(default)]
    pub body: String,
    #[serde(default)]
    pub date: String,
}

impl Manifest {
    pub fn parse(json: &str) -> Result<Self> {
        let m: Manifest = serde_json::from_str(json).context("manifest is not valid JSON")?;
        m.validate()?;
        Ok(m)
    }

    pub fn validate(&self) -> Result<()> {
        if self.schema != SCHEMA_VERSION {
            bail!(
                "manifest schema {} is not supported by this launcher (expected {}); update the launcher",
                self.schema,
                SCHEMA_VERSION
            );
        }
        if self.network.name.trim().is_empty() {
            bail!("manifest network.name is empty");
        }
        if let Some(p) = &self.network.proxy_server {
            let u = Url::parse(p).context("network.proxyServer is not a valid URL")?;
            if u.scheme() != "http" || u.host().is_none() {
                bail!("network.proxyServer must look like http://host:port");
            }
        }
        for (key, _) in &self.network.urls {
            if !NETWORK_URL_KEYS.contains(&key.as_str()) {
                bail!("unknown network url key `{key}`");
            }
        }
        let mut seen = std::collections::BTreeSet::new();
        for p in &self.packs {
            if p.id.is_empty()
                || !p
                    .id
                    .chars()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-')
            {
                bail!("pack id `{}` must use lowercase letters, digits and dashes", p.id);
            }
            if !seen.insert(&p.id) {
                bail!("pack id `{}` appears twice", p.id);
            }
            check_sha256(&p.sha256).with_context(|| format!("pack `{}`", p.id))?;
        }
        for (k, b) in &self.runtime.platforms {
            check_sha256(&b.sha256).with_context(|| format!("runtime build `{k}`"))?;
        }
        Ok(())
    }

    /// The runtime build for this machine, if the manifest has one.
    pub fn runtime_build(&self) -> Option<(&'static str, &RuntimeBuild)> {
        crate::paths::platform_keys()
            .into_iter()
            .find_map(|k| self.runtime.platforms.get(k).map(|b| (k, b)))
    }
}

pub const NETWORK_URL_KEYS: [&str; 10] = [
    "act", "ecs", "nus", "ias", "ccsu", "ccs", "idbe", "boss", "tagaya", "olv",
];

fn check_sha256(s: &str) -> Result<()> {
    if s.len() != 64 || !s.chars().all(|c| c.is_ascii_hexdigit()) {
        bail!("sha256 must be 64 hex characters");
    }
    Ok(())
}

/// Resolve a possibly relative URL from the manifest against the manifest URL.
pub fn resolve_url(manifest_url: &str, href: &str) -> Result<Url> {
    let base = Url::parse(manifest_url).context("bad manifest URL")?;
    base.join(href).with_context(|| format!("bad URL `{href}` in manifest"))
}

#[cfg(test)]
mod tests {
    use super::*;

    const SHA: &str = "0000000000000000000000000000000000000000000000000000000000000000";

    fn sample() -> String {
        format!(
            r#"{{
              "schema": 1,
              "network": {{ "name": "Test", "urls": {{ "act": "https://account.example" }} }},
              "runtime": {{ "version": "2.6", "platforms": {{
                  "macos-x64": {{ "url": "cemu.dmg", "sha256": "{SHA}", "kind": "dmg" }} }} }},
              "packs": [ {{ "id": "core", "name": "Core", "version": "1", "url": "packs/core.zip", "sha256": "{SHA}" }} ]
            }}"#
        )
    }

    #[test]
    fn parses_and_defaults_backend() {
        let m = Manifest::parse(&sample()).unwrap();
        assert_eq!(m.runtime.backend, Backend::Cemu);
        assert_eq!(m.packs[0].id, "core");
    }

    #[test]
    fn rejects_bad_pack_id() {
        let bad = sample().replace("\"id\": \"core\"", "\"id\": \"../evil\"");
        assert!(Manifest::parse(&bad).is_err());
    }

    #[test]
    fn rejects_unknown_url_key() {
        let bad = sample().replace("\"act\"", "\"nope\"");
        assert!(Manifest::parse(&bad).is_err());
    }

    #[test]
    fn resolves_relative_urls() {
        let u = resolve_url("https://updates.example/v1/manifest.json", "packs/core.zip").unwrap();
        assert_eq!(u.as_str(), "https://updates.example/v1/packs/core.zip");
    }
}
