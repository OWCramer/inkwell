//! Safe zip extraction (no writing outside the destination folder).

use std::path::{Path, PathBuf};

use anyhow::{Context, Result, bail};

/// Extract `zip_path` into `dest`. If every entry sits under one top-level
/// folder and `strip_single_root` is set, that folder is removed from paths.
pub fn extract_zip(zip_path: &Path, dest: &Path, strip_single_root: bool) -> Result<()> {
    let file = std::fs::File::open(zip_path)?;
    let mut zip = zip::ZipArchive::new(file).context("not a valid zip archive")?;

    let names: Vec<PathBuf> = (0..zip.len())
        .map(|i| {
            zip.by_index(i)?
                .enclosed_name()
                .ok_or_else(|| zip::result::ZipError::InvalidArchive("unsafe path in archive".into()))
        })
        .collect::<Result<_, _>>()?;

    let root = if strip_single_root { single_root(&names) } else { None };

    std::fs::create_dir_all(dest)?;
    for (i, name) in names.iter().enumerate() {
        let rel = match &root {
            Some(r) => match name.strip_prefix(r) {
                Ok(p) if p.as_os_str().is_empty() => continue,
                Ok(p) => p.to_path_buf(),
                Err(_) => bail!("archive layout changed while extracting"),
            },
            None => name.clone(),
        };
        let out = dest.join(&rel);
        let mut entry = zip.by_index(i)?;
        if entry.is_dir() {
            std::fs::create_dir_all(&out)?;
            continue;
        }
        if let Some(parent) = out.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let mut f = std::fs::File::create(&out)?;
        std::io::copy(&mut entry, &mut f)?;
        #[cfg(unix)]
        if let Some(mode) = entry.unix_mode() {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(&out, std::fs::Permissions::from_mode(mode & 0o777))?;
        }
    }
    Ok(())
}

fn single_root(names: &[PathBuf]) -> Option<PathBuf> {
    let first = names.first()?.components().next()?;
    let root = PathBuf::from(first.as_os_str());
    let all_under = names.iter().all(|n| {
        n.components().next().map(|c| c.as_os_str()) == Some(root.as_os_str())
            && (n.components().count() > 1 || n == &root)
    });
    // a lone file at the top is not a folder to strip
    let has_children = names.iter().any(|n| n.components().count() > 1);
    (all_under && has_children).then_some(root)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn make_zip(path: &Path, files: &[(&str, &str)]) {
        let f = std::fs::File::create(path).unwrap();
        let mut z = zip::ZipWriter::new(f);
        for (name, body) in files {
            z.start_file(*name, zip::write::SimpleFileOptions::default()).unwrap();
            z.write_all(body.as_bytes()).unwrap();
        }
        z.finish().unwrap();
    }

    #[test]
    fn strips_single_root_folder() {
        let dir = tempfile::tempdir().unwrap();
        let zp = dir.path().join("a.zip");
        make_zip(&zp, &[("Cemu_2.6/Cemu.exe", "x"), ("Cemu_2.6/resources/a.txt", "y")]);
        let out = dir.path().join("out");
        extract_zip(&zp, &out, true).unwrap();
        assert!(out.join("Cemu.exe").exists());
        assert!(out.join("resources/a.txt").exists());
    }

    #[test]
    fn keeps_layout_without_single_root() {
        let dir = tempfile::tempdir().unwrap();
        let zp = dir.path().join("a.zip");
        make_zip(&zp, &[("rules.txt", "x"), ("content/a.bin", "y")]);
        let out = dir.path().join("out");
        extract_zip(&zp, &out, true).unwrap();
        assert!(out.join("rules.txt").exists());
        assert!(out.join("content/a.bin").exists());
    }

    #[test]
    fn refuses_path_traversal() {
        let dir = tempfile::tempdir().unwrap();
        let zp = dir.path().join("a.zip");
        make_zip(&zp, &[("../evil.txt", "x")]);
        assert!(extract_zip(&zp, &dir.path().join("out"), false).is_err());
        assert!(!dir.path().join("evil.txt").exists());
    }
}
