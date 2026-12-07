//! Slippi-style accounts: sign in or sign up in the launcher, and the online
//! files the emulator needs are created automatically.
//!
//! Flow:
//! 1. `POST {accountApi}/v1/register` or `/v1/login` gives an access token.
//! 2. `GET {accountApi}/v1/user` returns the profile (pid, Mii, birthdate...).
//! 3. We build the console's `account.dat` from that profile, including the
//!    password cache the console uses to log in, and write it into the
//!    emulator profile. Our network's account server skips console
//!    verification, so blank stand-in `otp.bin` / `seeprom.bin` files are
//!    enough (real dumps, if a player imported them, are kept).
//!
//! The password is used once to build the password cache and never stored.
//! Tokens are not stored either: the console logs in with account.dat.

use anyhow::{Context, Result, bail};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::manifest::Network;
use crate::paths::Layout;

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub struct AccountInfo {
    pub username: String,
    pub mii_name: String,
    pub pid: u32,
    /// Created automatically for guest play.
    #[serde(default)]
    pub guest: bool,
}

#[derive(Debug, Deserialize)]
struct Tokens {
    access_token: String,
}

#[derive(Debug, Deserialize)]
struct ApiError {
    error: String,
}

#[derive(Debug, Deserialize)]
pub struct Profile {
    pub pid: u32,
    pub username: String,
    /// YYYY-MM-DD
    pub birthdate: String,
    /// "M" or "F"
    pub gender: String,
    pub email: ProfileEmail,
    pub mii: ProfileMii,
}

#[derive(Debug, Deserialize)]
pub struct ProfileEmail {
    pub address: String,
}

#[derive(Debug, Deserialize)]
pub struct ProfileMii {
    /// base64 Mii data
    pub data: String,
    pub name: String,
    /// e.g. https://cdn/mii/<pid>/normal_face.png
    pub image_url: String,
}

pub struct SignUp<'a> {
    pub username: &'a str,
    pub email: &'a str,
    pub mii_name: &'a str,
    pub password: &'a str,
    /// Needed only when the server is invite-only.
    pub invite_code: Option<&'a str>,
}

/// HTTP client for this network's account API. Honors the network's proxy and
/// SSL settings, the same way the emulator does.
pub struct AccountClient {
    http: reqwest::Client,
    base: url::Url,
}

impl AccountClient {
    pub fn new(network: &Network) -> Result<Self> {
        let api = network
            .account_api
            .as_deref()
            .context("this network doesn't support signing in from the launcher")?;
        let base = url::Url::parse(api).context("network.accountApi is not a valid URL")?;
        let mut b = reqwest::Client::builder()
            .user_agent(concat!("inkwell-launcher/", env!("CARGO_PKG_VERSION")))
            .timeout(std::time::Duration::from_secs(20));
        if let Some(p) = &network.proxy_server {
            b = b.proxy(reqwest::Proxy::all(p)?);
        }
        if network.disable_ssl_verification {
            b = b.danger_accept_invalid_certs(true);
        }
        Ok(Self { http: b.build()?, base })
    }

    fn url(&self, path: &str) -> Result<url::Url> {
        Ok(self.base.join(path)?)
    }

    pub async fn register(&self, s: &SignUp<'_>) -> Result<String> {
        let mut body = serde_json::json!({
            "username": s.username.trim(),
            "email": s.email.trim(),
            "mii_name": s.mii_name.trim(),
            "password": s.password,
            "password_confirm": s.password,
        });
        if let Some(code) = s.invite_code.map(str::trim).filter(|c| !c.is_empty()) {
            body["invite_code"] = code.into();
        }
        let resp = self.http.post(self.url("v1/register")?).json(&body).send().await;
        Ok(read_json::<Tokens>(resp).await?.access_token)
    }

    pub async fn login(&self, username: &str, password: &str) -> Result<String> {
        let body = serde_json::json!({
            "grant_type": "password",
            "username": username.trim(),
            "password": password,
        });
        let resp = self.http.post(self.url("v1/login")?).json(&body).send().await;
        Ok(read_json::<Tokens>(resp).await?.access_token)
    }

    pub async fn profile(&self, access_token: &str) -> Result<Profile> {
        let resp = self.http.get(self.url("v1/user")?).bearer_auth(access_token).send().await;
        read_json(resp).await
    }
}

async fn read_json<T: serde::de::DeserializeOwned>(
    resp: reqwest::Result<reqwest::Response>,
) -> Result<T> {
    let resp = resp.context("couldn't reach the network's account server")?;
    let status = resp.status();
    let text = resp.text().await?;
    if !status.is_success() {
        if let Ok(e) = serde_json::from_str::<ApiError>(&text) {
            bail!("{}", e.error);
        }
        bail!("account server error ({status})");
    }
    serde_json::from_str(&text).context("unexpected response from the account server")
}

/// Credentials for a guest account: a real account on the network with a
/// random name and password that the player never sees. It lives on this
/// computer only (in account.dat); signing in or creating an account
/// replaces it.
pub struct GuestCredentials {
    pub username: String,
    pub email: String,
    pub password: String,
}

pub const GUEST_MII_NAME: &str = "Guest";

pub fn guest_credentials() -> GuestCredentials {
    // username: 6-16 chars of [A-Za-z0-9_.-]; "guest" + 10 hex = 15
    let id = random_uuid_hex();
    let username = format!("guest{}", &id[..10]);
    GuestCredentials {
        // .invalid is reserved and never deliverable
        email: format!("{username}@guests.invalid"),
        username,
        password: guest_password(),
    }
}

/// 16 chars: letters and digits, never three of the same character in a row
/// (the account server's password rules).
fn guest_password() -> String {
    let alphabet = b"abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789";
    loop {
        let bytes = *uuid::Uuid::new_v4().as_bytes();
        let pw: String = bytes.iter().map(|b| alphabet[*b as usize % alphabet.len()] as char).collect();
        let has_letter = pw.chars().any(|c| c.is_ascii_alphabetic());
        let has_digit = pw.chars().any(|c| c.is_ascii_digit());
        let triple = pw.as_bytes().windows(3).any(|w| w[0] == w[1] && w[1] == w[2]);
        if has_letter && has_digit && !triple {
            return pw;
        }
    }
}

/// The console's password cache: SHA-256 of (pid LE, 02 65 43 46, password).
pub fn password_hash(password: &str, pid: u32) -> String {
    let mut h = Sha256::new();
    h.update(pid.to_le_bytes());
    h.update([0x02, 0x65, 0x43, 0x46]);
    h.update(password.as_bytes());
    hex::encode(h.finalize())
}

/// Build account.dat in the same format as pretendo-docker's generator.
pub fn build_account_dat(p: &Profile, password: &str, persistent_id: u32, uuid_hex: &str) -> Result<String> {
    use base64::Engine;
    let mii = base64::engine::general_purpose::STANDARD
        .decode(p.mii.data.trim())
        .context("profile has invalid Mii data")?;
    let mut parts = p.birthdate.splitn(3, '-').map(|x| x.parse::<u32>());
    let (Some(Ok(y)), Some(Ok(m)), Some(Ok(d))) = (parts.next(), parts.next(), parts.next()) else {
        bail!("profile has an invalid birthdate");
    };
    let image_url = p.mii.image_url.replace("normal_face.png", "standard.tga");

    let lines = [
        "AccountInstance_00000000".to_string(),
        format!("PersistentId={persistent_id:08x}"),
        "TransferableIdBase=0".into(),
        format!("Uuid={uuid_hex}"),
        format!("MiiData={}", hex::encode(mii)),
        format!("MiiName={}", mii_name_hex(&p.mii.name)),
        format!("AccountId={}", p.username),
        format!("BirthYear={y:x}"),
        format!("BirthMonth={m:x}"),
        format!("BirthDay={d:x}"),
        format!("Gender={}", if p.gender == "M" { 1 } else { 0 }),
        "IsMailAddressValidated=1".into(),
        format!("EmailAddress={}", p.email.address),
        "Country=0".into(),
        "SimpleAddressId=0".into(),
        format!("PrincipalId={:x}", p.pid),
        "NeedsToDownloadMiiImage=1".into(),
        format!("MiiImageUrl={image_url}"),
        "IsPasswordCacheEnabled=1".into(),
        format!("AccountPasswordCache={}", password_hash(password, p.pid)),
    ];
    Ok(lines.join("\n"))
}

/// Cemu reads MiiName as exactly 11 UTF-16 units (44 hex digits), zero-padded.
/// Any other length makes it reject the whole account and play offline as "default".
const MII_NAME_UNITS: usize = 11;

fn mii_name_hex(name: &str) -> String {
    let mut units: Vec<u16> = name.encode_utf16().take(MII_NAME_UNITS - 1).collect();
    units.resize(MII_NAME_UNITS, 0);
    hex::encode(units.iter().flat_map(|u| u.to_be_bytes()).collect::<Vec<u8>>())
}

/// Fix a MiiName line written unpadded by launcher 0.1.4 and earlier. Returns None if nothing changed.
fn repair_account_text(dat: &str) -> Option<String> {
    let mut changed = false;
    let lines: Vec<String> = dat
        .lines()
        .map(|l| match l.strip_prefix("MiiName=") {
            Some(v) if v.len() != MII_NAME_UNITS * 4 => {
                let units: Vec<u16> = hex::decode(v.trim())
                    .unwrap_or_default()
                    .chunks_exact(2)
                    .map(|c| u16::from_be_bytes([c[0], c[1]]))
                    .take_while(|u| *u != 0)
                    .collect();
                changed = true;
                format!("MiiName={}", mii_name_hex(&String::from_utf16_lossy(&units)))
            }
            _ => l.to_string(),
        })
        .collect();
    changed.then(|| lines.join("\n"))
}

/// Repair the account file in place before launch, so existing installs go online without signing in again.
pub fn repair_account_dat(layout: &Layout, persistent_id: u32) -> Result<()> {
    let f = layout.account_dir(persistent_id).join("account.dat");
    let Ok(dat) = std::fs::read_to_string(&f) else { return Ok(()) };
    if let Some(fixed) = repair_account_text(&dat) {
        std::fs::write(&f, fixed)?;
    }
    Ok(())
}

/// Write account.dat for the account, plus stand-in console files if the
/// player hasn't imported real ones.
pub fn install_online_files(layout: &Layout, account_dat: &str, persistent_id: u32) -> Result<()> {
    let profile = layout.profile_dir();
    std::fs::create_dir_all(&profile)?;
    let otp = profile.join("otp.bin");
    if !otp.exists() {
        std::fs::write(&otp, [0u8; 1024])?;
    }
    let seeprom = profile.join("seeprom.bin");
    if !seeprom.exists() {
        std::fs::write(&seeprom, [0u8; 512])?;
    }
    let dir = layout.account_dir(persistent_id);
    std::fs::create_dir_all(&dir)?;
    let tmp = dir.join("account.dat.tmp");
    std::fs::write(&tmp, account_dat)?;
    std::fs::rename(tmp, dir.join("account.dat"))?;
    Ok(())
}

/// Remove the signed-in account's files (keeps otp/seeprom).
pub fn remove_account(layout: &Layout, persistent_id: u32) -> Result<()> {
    let f = layout.account_dir(persistent_id).join("account.dat");
    if f.exists() {
        std::fs::remove_file(f)?;
    }
    Ok(())
}

pub fn random_uuid_hex() -> String {
    uuid::Uuid::new_v4().simple().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn profile() -> Profile {
        Profile {
            pid: 1_000_000_123,
            username: "inkdev1".into(),
            birthdate: "1990-01-01".into(),
            gender: "M".into(),
            email: ProfileEmail { address: "inkdev1@inkwell.test".into() },
            mii: ProfileMii {
                data: "AwAAQA==".into(),
                name: "InkDev".into(),
                image_url: "http://cdn.pretendo.cc/mii/1000000123/normal_face.png".into(),
            },
        }
    }

    #[test]
    fn password_hash_matches_reference() {
        // Reference: Node's nintendoPasswordHash('password1', 1000000123)
        // = sha256(7b ca 9a 3b 02 65 43 46 "password1")
        let mut h = Sha256::new();
        h.update([0x7b, 0xca, 0x9a, 0x3b, 0x02, 0x65, 0x43, 0x46]);
        h.update(b"password1");
        assert_eq!(password_hash("password1", 1_000_000_123), hex::encode(h.finalize()));
    }

    #[test]
    fn builds_account_dat_like_reference_generator() {
        let dat = build_account_dat(&profile(), "password1", 0x8000_0001, "00112233445566778899aabbccddeeff").unwrap();
        let lines: Vec<&str> = dat.lines().collect();
        assert_eq!(lines[0], "AccountInstance_00000000");
        assert!(lines.contains(&"PersistentId=80000001"));
        assert!(lines.contains(&"MiiData=03000040"));
        assert!(lines.contains(&"MiiName=0049006e006b00440065007600000000000000000000"));
        assert!(lines.contains(&"BirthYear=7c6"));
        assert!(lines.contains(&"Gender=1"));
        assert!(lines.contains(&"PrincipalId=3b9aca7b"));
        assert!(lines.contains(&"MiiImageUrl=http://cdn.pretendo.cc/mii/1000000123/standard.tga"));
        assert!(!dat.ends_with('\n'), "reference generator has no trailing newline");
        assert_eq!(lines.len(), 20);
    }

    #[test]
    fn repairs_unpadded_mii_name() {
        let old = "AccountInstance_00000000\nMiiName=0049006e006b004400650076\nPrincipalId=1";
        let fixed = repair_account_text(old).unwrap();
        assert!(fixed.contains("MiiName=0049006e006b00440065007600000000000000000000\n"));
        assert_eq!(repair_account_text(&fixed), None);
        // Over-long names are cut to 10 characters plus the terminator.
        assert_eq!(mii_name_hex("ABCDEFGHIJKLMN").len(), 44);
    }

    #[test]
    fn guest_credentials_follow_server_rules() {
        for _ in 0..200 {
            let g = guest_credentials();
            assert!((6..=16).contains(&g.username.len()));
            assert!(g.username.chars().all(|c| c.is_ascii_alphanumeric()));
            assert_eq!(g.password.len(), 16);
            assert!(g.password.chars().any(|c| c.is_ascii_digit()));
            assert!(g.password.chars().any(|c| c.is_ascii_alphabetic()));
            assert!(!g.password.as_bytes().windows(3).any(|w| w[0] == w[1] && w[1] == w[2]));
        }
        assert_ne!(guest_credentials().username, guest_credentials().username);
    }

    #[test]
    fn keeps_real_dumps_when_installing() {
        let d = tempfile::tempdir().unwrap();
        let l = Layout::new(d.path());
        std::fs::create_dir_all(l.profile_dir()).unwrap();
        std::fs::write(l.profile_dir().join("otp.bin"), [7u8; 1024]).unwrap();
        install_online_files(&l, "AccountInstance_00000000", 0x8000_0001).unwrap();
        assert_eq!(std::fs::read(l.profile_dir().join("otp.bin")).unwrap()[0], 7);
        assert_eq!(std::fs::read(l.profile_dir().join("seeprom.bin")).unwrap().len(), 512);
        assert!(l.account_dir(0x8000_0001).join("account.dat").exists());
    }
}
