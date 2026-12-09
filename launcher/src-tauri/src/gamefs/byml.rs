//! BYML (v1/v2, big-endian) tables and MSBT text, enough to read the game's item lists and names.

use std::collections::BTreeMap;

use anyhow::{Context, Result, bail, ensure};

#[derive(Clone, Debug, PartialEq)]
pub enum Byml {
    Str(String),
    Array(Vec<Byml>),
    Map(BTreeMap<String, Byml>),
    Bool(bool),
    Int(i32),
    Float(f32),
    UInt(u32),
    Null,
}

impl Byml {
    pub fn parse(d: &[u8]) -> Result<Byml> {
        ensure!(d.len() >= 16 && &d[..2] == b"BY", "not a BYML file");
        let u32_at = |o: usize| -> Result<usize> {
            Ok(u32::from_be_bytes(d.get(o..o + 4).context("truncated BYML")?.try_into().unwrap()) as usize)
        };
        let (keys_off, strs_off) = (u32_at(4)?, u32_at(8)?);
        let mut root = u32_at(12)?;
        if root != 0 && !matches!(d.get(root), Some(0xc0 | 0xc1)) {
            root = u32_at(16)?; // v1 with a path table before the root
        }
        let table = |off: usize| -> Result<Vec<String>> {
            if off == 0 {
                return Ok(Vec::new());
            }
            let n = u32_at(off)? & 0xff_ffff;
            (0..n)
                .map(|i| {
                    let s = off + u32_at(off + 4 + 4 * i)?;
                    let e = s + d.get(s..).context("truncated BYML")?.iter().position(|&c| c == 0).context("truncated BYML")?;
                    Ok(String::from_utf8_lossy(&d[s..e]).into_owned())
                })
                .collect()
        };
        let p = Parser { d, keys: table(keys_off)?, strs: table(strs_off)? };
        if root == 0 { Ok(Byml::Null) } else { p.node(root, 0) }
    }

    pub fn as_array(&self) -> &[Byml] {
        if let Byml::Array(a) = self { a } else { &[] }
    }
    pub fn get(&self, key: &str) -> Option<&Byml> {
        if let Byml::Map(m) = self { m.get(key) } else { None }
    }
    pub fn as_str(&self) -> Option<&str> {
        if let Byml::Str(s) = self { Some(s) } else { None }
    }
    pub fn as_int(&self) -> Option<i64> {
        match self {
            Byml::Int(i) => Some(*i as i64),
            Byml::UInt(u) => Some(*u as i64),
            _ => None,
        }
    }
    /// `self[key]` as a string, or "".
    pub fn str(&self, key: &str) -> &str {
        self.get(key).and_then(Byml::as_str).unwrap_or("")
    }
}

struct Parser<'a> {
    d: &'a [u8],
    keys: Vec<String>,
    strs: Vec<String>,
}

impl Parser<'_> {
    fn u32_at(&self, o: usize) -> Result<u32> {
        Ok(u32::from_be_bytes(self.d.get(o..o + 4).context("truncated BYML")?.try_into().unwrap()))
    }
    fn value(&self, t: u8, v: u32, depth: usize) -> Result<Byml> {
        Ok(match t {
            0xa0 => Byml::Str(self.strs.get(v as usize).context("bad BYML string")?.clone()),
            0xc0 | 0xc1 => self.node(v as usize, depth + 1)?,
            0xd0 => Byml::Bool(v != 0),
            0xd1 => Byml::Int(v as i32),
            0xd2 => Byml::Float(f32::from_bits(v)),
            0xd3 => Byml::UInt(v),
            0xff => Byml::Null,
            _ => Byml::Null, // binary, 64-bit values etc. aren't used by the tables we read
        })
    }
    fn node(&self, off: usize, depth: usize) -> Result<Byml> {
        ensure!(depth < 64, "BYML nested too deeply");
        let head = self.u32_at(off)?;
        let (t, n) = ((head >> 24) as u8, (head & 0xff_ffff) as usize);
        match t {
            0xc0 => {
                let types = self.d.get(off + 4..off + 4 + n).context("truncated BYML")?;
                let vals = off + 4 + ((n + 3) & !3);
                let items = (0..n).map(|i| self.value(types[i], self.u32_at(vals + 4 * i)?, depth)).collect::<Result<_>>()?;
                Ok(Byml::Array(items))
            }
            0xc1 => {
                let mut m = BTreeMap::new();
                for i in 0..n {
                    let e = off + 4 + 8 * i;
                    let kt = self.u32_at(e)?;
                    let key = self.keys.get((kt >> 8) as usize).context("bad BYML key")?.clone();
                    m.insert(key, self.value(kt as u8, self.u32_at(e + 4)?, depth)?);
                }
                Ok(Byml::Map(m))
            }
            _ => bail!("unexpected BYML node {t:#x}"),
        }
    }
}

/// Label -> text from an MSBT message file (UTF-16, either byte order; control codes dropped).
pub fn msbt(d: &[u8]) -> Result<BTreeMap<String, String>> {
    ensure!(d.len() >= 0x20 && &d[..8] == b"MsgStdBn", "not an MSBT file");
    let le = d[8..10] == [0xff, 0xfe];
    let u32_at = |o: usize| -> Result<usize> {
        let b: [u8; 4] = d.get(o..o + 4).context("truncated MSBT")?.try_into().unwrap();
        Ok((if le { u32::from_le_bytes(b) } else { u32::from_be_bytes(b) }) as usize)
    };
    let u16_at = |o: usize| -> Option<u16> {
        let b: [u8; 2] = d.get(o..o + 2)?.try_into().ok()?;
        Some(if le { u16::from_le_bytes(b) } else { u16::from_be_bytes(b) })
    };
    let (mut labels, mut texts) = (Vec::new(), Vec::new());
    let mut o = 0x20;
    while o + 16 <= d.len() {
        let (magic, size, body) = (&d[o..o + 4], u32_at(o + 4)?, o + 16);
        if magic == b"LBL1" {
            let groups = u32_at(body)?;
            for g in 0..groups {
                let (count, mut p) = (u32_at(body + 4 + g * 8)?, body + u32_at(body + 8 + g * 8)?);
                for _ in 0..count {
                    let len = *d.get(p).context("truncated MSBT")? as usize;
                    let name = String::from_utf8_lossy(d.get(p + 1..p + 1 + len).context("truncated MSBT")?).into_owned();
                    labels.push((name, u32_at(p + 1 + len)?));
                    p += 1 + len + 4;
                }
            }
        } else if magic == b"TXT2" {
            let n = u32_at(body)?;
            for i in 0..n {
                let start = body + u32_at(body + 4 + 4 * i)?;
                let end = if i + 1 < n { body + u32_at(body + 8 + 4 * i)? } else { body + size };
                let mut units = Vec::new();
                let mut p = start;
                while p + 1 < end {
                    let c = u16_at(p).unwrap_or(0);
                    if c == 0 {
                        break;
                    }
                    if c == 0x0e {
                        // control code: group, type, parameter size, parameters
                        let len = u16_at(p + 6).unwrap_or(0) as usize;
                        p += 8 + len;
                        continue;
                    }
                    units.push(c);
                    p += 2;
                }
                texts.push(String::from_utf16_lossy(&units));
            }
        }
        o = (body + size + 15) & !15;
    }
    Ok(labels.into_iter().filter_map(|(l, i)| Some((l, texts.get(i)?.clone()))).collect())
}
