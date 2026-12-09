//! Yaz0 compression and SARC archives (Nintendo's packs: .pack, .szs, .arc, .bfres containers).

use anyhow::{Context, Result, bail, ensure};

/// Decompress Yaz0 data; anything without the Yaz0 magic is returned unchanged.
pub fn yaz0(d: &[u8]) -> Result<Vec<u8>> {
    if !d.starts_with(b"Yaz0") {
        return Ok(d.to_vec());
    }
    ensure!(d.len() >= 16, "truncated Yaz0 data");
    let size = u32::from_be_bytes(d[4..8].try_into().unwrap()) as usize;
    ensure!(size < 1 << 30, "Yaz0 data too large");
    let mut out = Vec::with_capacity(size);
    let mut i = 16;
    let byte = |i: usize| d.get(i).copied().context("truncated Yaz0 data");
    while out.len() < size {
        let code = byte(i)?;
        i += 1;
        for bit in 0..8 {
            if out.len() >= size {
                break;
            }
            if code & (0x80 >> bit) != 0 {
                out.push(byte(i)?);
                i += 1;
            } else {
                let (b1, b2) = (byte(i)? as usize, byte(i + 1)? as usize);
                i += 2;
                let dist = ((b1 & 0xf) << 8 | b2) + 1;
                let n = if b1 >> 4 == 0 {
                    i += 1;
                    byte(i - 1)? as usize + 0x12
                } else {
                    (b1 >> 4) + 2
                };
                ensure!(dist <= out.len(), "damaged Yaz0 data");
                for _ in 0..n {
                    out.push(out[out.len() - dist]);
                }
            }
        }
    }
    out.truncate(size);
    Ok(out)
}

/// A parsed SARC archive (Yaz0-compressed input is decompressed first).
pub struct Sarc {
    data: Vec<u8>,
    /// (name, start, end) into `data`.
    files: Vec<(String, usize, usize)>,
}

impl Sarc {
    pub fn parse(bytes: &[u8]) -> Result<Self> {
        let d = yaz0(bytes)?;
        ensure!(d.len() >= 0x14 && &d[..4] == b"SARC", "not a SARC archive");
        let little = d[6..8] == [0xff, 0xfe];
        let u16_at = |o: usize| -> Result<usize> {
            let b: [u8; 2] = d.get(o..o + 2).context("truncated SARC")?.try_into().unwrap();
            Ok((if little { u16::from_le_bytes(b) } else { u16::from_be_bytes(b) }) as usize)
        };
        let u32_at = |o: usize| -> Result<usize> {
            let b: [u8; 4] = d.get(o..o + 4).context("truncated SARC")?.try_into().unwrap();
            Ok((if little { u32::from_le_bytes(b) } else { u32::from_be_bytes(b) }) as usize)
        };
        let header_len = u16_at(4)?;
        let data_off = u32_at(12)?;
        let o = header_len;
        ensure!(d.get(o..o + 4) == Some(b"SFAT"), "damaged SARC (no SFAT)");
        let count = u16_at(o + 6)?;
        let sfnt = o + 12 + count * 16;
        ensure!(d.get(sfnt..sfnt + 4) == Some(b"SFNT"), "damaged SARC (no SFNT)");
        let names = sfnt + 8;
        let mut files = Vec::with_capacity(count);
        for i in 0..count {
            let e = o + 12 + i * 16;
            let attr = u32_at(e + 4)?;
            let (s, t) = (u32_at(e + 8)?, u32_at(e + 12)?);
            let name = if attr & 0x0100_0000 != 0 {
                let p = names + (attr & 0xffff) * 4;
                let end = p + d.get(p..).context("damaged SARC name")?.iter().position(|&c| c == 0).context("damaged SARC name")?;
                String::from_utf8_lossy(&d[p..end]).into_owned()
            } else {
                format!("{:08x}", u32_at(e)?)
            };
            let (start, end) = (data_off + s, data_off + t);
            if start > end || end > d.len() {
                bail!("damaged SARC (file {name} out of range)");
            }
            files.push((name, start, end));
        }
        Ok(Self { data: d, files })
    }

    pub fn get(&self, name: &str) -> Option<&[u8]> {
        self.files.iter().find(|(n, ..)| n == name).map(|(_, s, e)| &self.data[*s..*e])
    }

    /// File names, in archive order.
    pub fn names(&self) -> impl Iterator<Item = &str> {
        self.files.iter().map(|(n, ..)| n.as_str())
    }

    pub fn iter(&self) -> impl Iterator<Item = (&str, &[u8])> {
        self.files.iter().map(|(n, s, e)| (n.as_str(), &self.data[*s..*e]))
    }

    /// Open a nested archive by name (e.g. `Layout/ItemIcon_00.szs`).
    pub fn open(&self, name: &str) -> Result<Sarc> {
        Sarc::parse(self.get(name).with_context(|| format!("{name} is missing"))?)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Builds a small big-endian SARC by hand.
    pub fn build_sarc(files: &[(&str, &[u8])]) -> Vec<u8> {
        let mut names = Vec::new();
        let mut sfat = Vec::new();
        let mut data = Vec::new();
        for (n, body) in files {
            let name_off = names.len() / 4;
            names.extend_from_slice(n.as_bytes());
            names.push(0);
            while names.len() % 4 != 0 {
                names.push(0);
            }
            let start = data.len();
            data.extend_from_slice(body);
            sfat.extend_from_slice(&0u32.to_be_bytes());
            sfat.extend_from_slice(&(0x0100_0000u32 | name_off as u32).to_be_bytes());
            sfat.extend_from_slice(&(start as u32).to_be_bytes());
            sfat.extend_from_slice(&(data.len() as u32).to_be_bytes());
            while data.len() % 8 != 0 {
                data.push(0);
            }
        }
        let mut out = Vec::new();
        let data_off = 0x14 + 12 + sfat.len() + 8 + names.len();
        out.extend_from_slice(b"SARC");
        out.extend_from_slice(&0x14u16.to_be_bytes());
        out.extend_from_slice(&[0xfe, 0xff]);
        out.extend_from_slice(&0u32.to_be_bytes());
        out.extend_from_slice(&(data_off as u32).to_be_bytes());
        out.extend_from_slice(&[1, 0, 0, 0]);
        out.extend_from_slice(b"SFAT");
        out.extend_from_slice(&12u16.to_be_bytes());
        out.extend_from_slice(&(files.len() as u16).to_be_bytes());
        out.extend_from_slice(&0x65u32.to_be_bytes());
        out.extend_from_slice(&sfat);
        out.extend_from_slice(b"SFNT");
        out.extend_from_slice(&8u16.to_be_bytes());
        out.extend_from_slice(&0u16.to_be_bytes());
        out.extend_from_slice(&names);
        out.extend_from_slice(&data);
        out
    }

    #[test]
    fn reads_sarc_and_yaz0() {
        let s = build_sarc(&[("a/b.txt", b"hello"), ("c", b"world!")]);
        let sarc = Sarc::parse(&s).unwrap();
        assert_eq!(sarc.get("a/b.txt"), Some(&b"hello"[..]));
        assert_eq!(sarc.get("c"), Some(&b"world!"[..]));
        assert_eq!(sarc.names().collect::<Vec<_>>(), ["a/b.txt", "c"]);

        // "abcabcabcX": 3 literals, a back-reference (dist 3, len 6), one literal
        let mut y = b"Yaz0".to_vec();
        y.extend_from_slice(&10u32.to_be_bytes());
        y.extend_from_slice(&[0; 8]);
        y.extend_from_slice(&[0b1110_1000, b'a', b'b', b'c', 0x40, 0x02, b'X']);
        assert_eq!(yaz0(&y).unwrap(), b"abcabcabcX");
        assert!(Sarc::parse(b"nope").is_err());
    }
}
