//! ZArchive (.wua) reader: Cemu's compressed archive of one or more Wii U titles.
//!
//! Layout: 64 KiB blocks (zstd, or stored raw when compression didn't help), a table of
//! offset records (one per 16 blocks), a name table, a file tree, and a 144-byte footer.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;
use std::sync::Mutex;

use anyhow::{Context, Result, bail, ensure};

const BLOCK: u64 = 0x10000;
const FOOTER: usize = 144;
const MAGIC: [u8; 4] = [0x16, 0x9f, 0x52, 0xd6];

pub struct ZArchive {
    file: Mutex<File>,
    data_off: u64,
    records: Vec<u8>,
    names: Vec<u8>,
    tree: Vec<u8>,
}

/// A file inside the archive.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Entry {
    pub offset: u64,
    pub size: u64,
}

enum Node<'a> {
    File { name: &'a [u8], entry: Entry },
    Dir { name: &'a [u8], first: usize, count: usize },
}

impl ZArchive {
    pub fn open(path: &Path) -> Result<Self> {
        let mut f = File::open(path).with_context(|| format!("{} could not be opened", path.display()))?;
        let len = f.seek(SeekFrom::End(0))?;
        ensure!(len >= FOOTER as u64, "{} is not a .wua archive", path.display());
        f.seek(SeekFrom::End(-(FOOTER as i64)))?;
        let mut ft = [0u8; FOOTER];
        f.read_exact(&mut ft)?;
        if ft[140..144] != MAGIC {
            bail!("{} is not a .wua archive", path.display());
        }
        let sec = |i: usize| {
            let b = |at: usize| u64::from_be_bytes(ft[at..at + 8].try_into().unwrap());
            (b(i * 16), b(i * 16 + 8))
        };
        let mut read = |(off, size): (u64, u64)| -> Result<Vec<u8>> {
            ensure!(off.checked_add(size).is_some_and(|e| e <= len) && size < 1 << 30, "damaged .wua archive");
            let mut v = vec![0u8; size as usize];
            f.seek(SeekFrom::Start(off))?;
            f.read_exact(&mut v)?;
            Ok(v)
        };
        let records = read(sec(1))?;
        let names = read(sec(2))?;
        let tree = read(sec(3))?;
        ensure!(tree.len() >= 16, "damaged .wua archive (empty file tree)");
        Ok(Self { file: Mutex::new(f), data_off: sec(0).0, records, names, tree })
    }

    fn node(&self, i: usize) -> Option<Node<'_>> {
        let raw = self.tree.get(i * 16..i * 16 + 16)?;
        let w = |k: usize| u32::from_be_bytes(raw[k * 4..k * 4 + 4].try_into().unwrap());
        let (a, b, c, d) = (w(0), w(1), w(2), w(3));
        let name_off = (a & 0x7fff_ffff) as usize;
        let name: &[u8] = if name_off == 0x7fff_ffff {
            b""
        } else {
            let mut n = *self.names.get(name_off)? as usize;
            let mut p = name_off + 1;
            if n & 0x80 != 0 {
                n = (n & 0x7f) | ((*self.names.get(p)? as usize) << 7);
                p += 1;
            }
            self.names.get(p..p + n)?
        };
        Some(if a & 0x8000_0000 != 0 {
            let offset = b as u64 | (((d & 0xffff) as u64) << 32);
            let size = c as u64 | (((d >> 16) as u64) << 32);
            Node::File { name, entry: Entry { offset, size } }
        } else {
            Node::Dir { name, first: b as usize, count: c as usize }
        })
    }

    /// Children of a directory node, as (name, node index).
    fn children(&self, dir: usize) -> Vec<(&[u8], usize)> {
        match self.node(dir) {
            Some(Node::Dir { first, count, .. }) => (first..first.saturating_add(count))
                .filter_map(|i| match self.node(i)? {
                    Node::File { name, .. } | Node::Dir { name, .. } => Some((name, i)),
                })
                .collect(),
            _ => Vec::new(),
        }
    }

    /// Names of the archive's top-level folders (one per title, e.g. `0005000010176900_v288`).
    pub fn top_level(&self) -> Vec<String> {
        self.children(0).into_iter().map(|(n, _)| String::from_utf8_lossy(n).into_owned()).collect()
    }

    /// Look up a file by path ("a/b/c"), case-insensitively like the Wii U file system.
    pub fn find(&self, path: &str) -> Option<Entry> {
        let mut at = 0;
        let parts: Vec<&str> = path.split('/').filter(|p| !p.is_empty()).collect();
        for (i, part) in parts.iter().enumerate() {
            let (_, idx) = self.children(at).into_iter().find(|(n, _)| n.eq_ignore_ascii_case(part.as_bytes()))?;
            if i + 1 == parts.len() {
                return match self.node(idx)? {
                    Node::File { entry, .. } => Some(entry),
                    Node::Dir { .. } => None,
                };
            }
            at = idx;
        }
        None
    }

    /// Every file path in the archive (for tools and tests).
    pub fn walk(&self) -> Vec<(String, Entry)> {
        let mut out = Vec::new();
        let mut stack = vec![(0usize, String::new())];
        while let Some((i, prefix)) = stack.pop() {
            for (name, idx) in self.children(i) {
                let path = format!("{prefix}{}", String::from_utf8_lossy(name));
                match self.node(idx) {
                    Some(Node::File { entry, .. }) => out.push((path, entry)),
                    Some(Node::Dir { .. }) if idx != i => stack.push((idx, format!("{path}/"))),
                    _ => {}
                }
            }
        }
        out
    }

    fn block(&self, f: &mut File, index: u64, dec: &mut ruzstd::decoding::FrameDecoder) -> Result<Vec<u8>> {
        let r = (index / 16) as usize * 40;
        let rec = self.records.get(r..r + 40).context("damaged .wua archive (block table)")?;
        let base = u64::from_be_bytes(rec[..8].try_into().unwrap());
        let size_at = |k: usize| u16::from_be_bytes([rec[8 + k * 2], rec[9 + k * 2]]) as u64 + 1;
        let k = (index % 16) as usize;
        let off = base + (0..k).map(size_at).sum::<u64>();
        let size = size_at(k);
        let mut raw = vec![0u8; size as usize];
        f.seek(SeekFrom::Start(self.data_off + off))?;
        f.read_exact(&mut raw)?;
        if size == BLOCK {
            return Ok(raw);
        }
        let mut out = vec![0u8; BLOCK as usize];
        let n = dec.decode_all(&raw, &mut out).map_err(|e| anyhow::anyhow!("damaged .wua block: {e}"))?;
        out.truncate(n);
        Ok(out)
    }

    /// Read a whole file.
    pub fn read(&self, e: Entry) -> Result<Vec<u8>> {
        ensure!(e.size < 1 << 31, "file too large");
        let mut out = Vec::with_capacity(e.size as usize);
        let mut f = self.file.lock().unwrap();
        let mut dec = ruzstd::decoding::FrameDecoder::new();
        let (mut off, end) = (e.offset, e.offset + e.size);
        while off < end {
            let b = self.block(&mut f, off / BLOCK, &mut dec)?;
            let s = (off % BLOCK) as usize;
            let take = ((end - off) as usize).min(b.len().saturating_sub(s));
            ensure!(take > 0, "damaged .wua archive (short block)");
            out.extend_from_slice(&b[s..s + take]);
            off += take as u64;
        }
        Ok(out)
    }
}
