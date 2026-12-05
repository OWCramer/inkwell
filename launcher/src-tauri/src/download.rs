//! Downloads with progress reporting and SHA-256 verification.

use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};
use futures_util::StreamExt;
use sha2::{Digest, Sha256};
use tokio::io::AsyncWriteExt;

/// Progress callback: (bytes done, total bytes if known).
pub type Progress<'a> = &'a (dyn Fn(u64, Option<u64>) + Send + Sync);

pub fn client() -> reqwest::Client {
    reqwest::Client::builder()
        .user_agent(concat!("inkwell-launcher/", env!("CARGO_PKG_VERSION")))
        .build()
        .expect("http client")
}

pub async fn fetch_text(url: &str) -> Result<String> {
    let resp = client()
        .get(url)
        .send()
        .await
        .with_context(|| format!("could not reach {url}"))?
        .error_for_status()?;
    Ok(resp.text().await?)
}

/// Download `url` into `dir`, verifying `sha256`. Returns the final file path.
/// A file already present with the right hash is reused.
pub async fn download_verified(
    url: &str,
    sha256: &str,
    dir: &Path,
    file_name: &str,
    progress: Progress<'_>,
) -> Result<PathBuf> {
    tokio::fs::create_dir_all(dir).await?;
    let dest = dir.join(file_name);
    if dest.exists() && hash_file(&dest).await.ok().as_deref() == Some(&sha256.to_ascii_lowercase()) {
        return Ok(dest);
    }

    let part = dir.join(format!("{file_name}.part"));
    let resp = client()
        .get(url)
        .send()
        .await
        .with_context(|| format!("could not reach {url}"))?
        .error_for_status()?;
    let total = resp.content_length();
    let mut file = tokio::fs::File::create(&part).await?;
    let mut hasher = Sha256::new();
    let mut done = 0u64;
    let mut stream = resp.bytes_stream();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.context("download interrupted")?;
        hasher.update(&chunk);
        file.write_all(&chunk).await?;
        done += chunk.len() as u64;
        progress(done, total);
    }
    file.flush().await?;
    drop(file);

    let got = hex::encode(hasher.finalize());
    if !got.eq_ignore_ascii_case(sha256) {
        let _ = tokio::fs::remove_file(&part).await;
        bail!("{file_name} failed its integrity check (expected {sha256}, got {got})");
    }
    tokio::fs::rename(&part, &dest).await?;
    Ok(dest)
}

pub async fn hash_file(path: &Path) -> Result<String> {
    let path = path.to_owned();
    tokio::task::spawn_blocking(move || -> Result<String> {
        let mut f = std::fs::File::open(&path)?;
        let mut h = Sha256::new();
        std::io::copy(&mut f, &mut h)?;
        Ok(hex::encode(h.finalize()))
    })
    .await?
}
