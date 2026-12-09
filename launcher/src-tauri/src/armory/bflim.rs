//! BFLIM layout images (the game's 2D UI textures) to RGBA8, and RGBA8 to PNG.
//!
//! A BFLIM is the raw GX2 surface followed by a 0x28-byte footer: a FLIM header and an
//! `imag` block (width, height, alignment, format, tile mode and swizzle, data size).
//! The `^q`/`^t`/... in file names is the format tag; the footer's format byte is what counts.

use anyhow::{Context, Result, ensure};

use super::gx2;

/// A decoded image: `width * height` RGBA8 pixels, rows top to bottom.
pub struct Image {
    pub width: u32,
    pub height: u32,
    pub rgba: Vec<u8>,
}

/// BFLIM formats (NW4F numbering).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Format {
    L8,
    A8,
    La4,
    La8,
    Rgb565,
    Rgb5a1,
    Rgba4,
    Rgba8,
    Bc1,
    Bc2,
    Bc3,
    /// BC4 as luminance (grey, opaque).
    Bc4L,
    /// BC4 as alpha (white).
    Bc4A,
    /// BC5 as luminance + alpha.
    Bc5La,
}

impl Format {
    fn from_byte(b: u8) -> Option<Format> {
        Some(match b {
            0 => Format::L8,
            1 => Format::A8,
            2 => Format::La4,
            3 => Format::La8,
            5 | 25 => Format::Rgb565,
            7 => Format::Rgb5a1,
            8 => Format::Rgba4,
            9 | 20 => Format::Rgba8,
            12 | 21 => Format::Bc1,
            13 | 22 => Format::Bc2,
            14 | 23 => Format::Bc3,
            15 => Format::Bc4L,
            16 => Format::Bc4A,
            17 => Format::Bc5La,
            _ => return None,
        })
    }
    fn block(self) -> bool {
        matches!(self, Format::Bc1 | Format::Bc2 | Format::Bc3 | Format::Bc4L | Format::Bc4A | Format::Bc5La)
    }
    /// Bits per element (a 4x4 block for BCn).
    fn bpp(self) -> u32 {
        match self {
            Format::L8 | Format::A8 | Format::La4 => 8,
            Format::La8 | Format::Rgb565 | Format::Rgb5a1 | Format::Rgba4 => 16,
            Format::Rgba8 => 32,
            Format::Bc1 | Format::Bc4L | Format::Bc4A => 64,
            Format::Bc2 | Format::Bc3 | Format::Bc5La => 128,
        }
    }
}

/// Decode a BFLIM file to RGBA8.
pub fn decode(file: &[u8]) -> Result<Image> {
    ensure!(file.len() >= 0x28, "not a BFLIM image");
    let foot = &file[file.len() - 0x28..];
    ensure!(&foot[..4] == b"FLIM" && &foot[0x14..0x18] == b"imag", "not a BFLIM image");
    let little = foot[4..6] == [0xff, 0xfe];
    let u16_at = |o: usize| {
        let b = [foot[o], foot[o + 1]];
        if little { u16::from_le_bytes(b) } else { u16::from_be_bytes(b) }
    };
    let u32_at = |o: usize| {
        let b: [u8; 4] = foot[o..o + 4].try_into().unwrap();
        if little { u32::from_le_bytes(b) } else { u32::from_be_bytes(b) }
    };
    let (width, height) = (u16_at(0x1c) as u32, u16_at(0x1e) as u32);
    let format = Format::from_byte(foot[0x22]).with_context(|| format!("unsupported BFLIM format {}", foot[0x22]))?;
    let tile = foot[0x23] as u32;
    let size = u32_at(0x24) as usize;
    ensure!(width > 0 && height > 0 && width <= 4096 && height <= 4096, "bad BFLIM size");
    let data = file.get(..size).context("BFLIM data is truncated")?;

    let (ew, eh) = if format.block() { (width.div_ceil(4), height.div_ceil(4)) } else { (width, height) };
    let surface = gx2::Surface {
        width: ew,
        height: eh,
        bpp: format.bpp(),
        tile_mode: tile & 0x1f,
        swizzle: ((tile >> 5) & 7) << 8,
    };
    let linear = gx2::untile(&surface, data)?;
    let rgba = if format.block() { decode_blocks(format, &linear, width, height) } else { decode_pixels(format, &linear) };
    Ok(Image { width, height, rgba })
}

fn decode_pixels(f: Format, d: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(d.len() * 4);
    let x5 = |v: u16| ((v as u32 * 255 + 15) / 31) as u8;
    let x6 = |v: u16| ((v as u32 * 255 + 31) / 63) as u8;
    let x4 = |v: u16| (v as u8) * 17;
    match f {
        Format::L8 => d.iter().for_each(|&l| out.extend_from_slice(&[l, l, l, 255])),
        Format::A8 => d.iter().for_each(|&a| out.extend_from_slice(&[255, 255, 255, a])),
        Format::La4 => d.iter().for_each(|&b| {
            let (l, a) = ((b >> 4) * 17, (b & 15) * 17);
            out.extend_from_slice(&[l, l, l, a])
        }),
        Format::La8 => d.chunks_exact(2).for_each(|c| out.extend_from_slice(&[c[0], c[0], c[0], c[1]])),
        Format::Rgba8 => out.extend_from_slice(d),
        _ => d.chunks_exact(2).for_each(|c| {
            let v = u16::from_be_bytes([c[0], c[1]]);
            out.extend_from_slice(&match f {
                Format::Rgb565 => [x5(v >> 11), x6((v >> 5) & 63), x5(v & 31), 255],
                Format::Rgb5a1 => [x5(v >> 11), x5((v >> 6) & 31), x5((v >> 1) & 31), if v & 1 != 0 { 255 } else { 0 }],
                _ => [x4(v >> 12), x4((v >> 8) & 15), x4((v >> 4) & 15), x4(v & 15)], // RGBA4
            })
        }),
    }
    out
}

/// BCn blocks (already in linear block order) to RGBA8.
fn decode_blocks(f: Format, d: &[u8], width: u32, height: u32) -> Vec<u8> {
    let (bw, bh) = (width.div_ceil(4) as usize, height.div_ceil(4) as usize);
    let block_bytes = (f.bpp() / 8) as usize;
    let mut out = vec![0u8; width as usize * height as usize * 4];
    for by in 0..bh {
        for bx in 0..bw {
            let b = &d[(by * bw + bx) * block_bytes..][..block_bytes];
            let mut px = [[0u8; 4]; 16];
            match f {
                Format::Bc1 => colour_block(b, true, &mut px),
                Format::Bc2 => {
                    colour_block(&b[8..], false, &mut px);
                    for (i, p) in px.iter_mut().enumerate() {
                        p[3] = ((b[i / 2] >> (4 * (i % 2))) & 15) * 17;
                    }
                }
                Format::Bc3 => {
                    colour_block(&b[8..], false, &mut px);
                    let a = alpha_block(&b[..8]);
                    px.iter_mut().zip(a).for_each(|(p, a)| p[3] = a);
                }
                Format::Bc4L => alpha_block(b).iter().zip(&mut px).for_each(|(&l, p)| *p = [l, l, l, 255]),
                Format::Bc4A => alpha_block(b).iter().zip(&mut px).for_each(|(&a, p)| *p = [255, 255, 255, a]),
                _ => {
                    // BC5: red = luminance, green = alpha
                    let (l, a) = (alpha_block(&b[..8]), alpha_block(&b[8..]));
                    for i in 0..16 {
                        px[i] = [l[i], l[i], l[i], a[i]];
                    }
                }
            }
            for (i, p) in px.iter().enumerate() {
                let (x, y) = (bx * 4 + i % 4, by * 4 + i / 4);
                if x < width as usize && y < height as usize {
                    let o = (y * width as usize + x) * 4;
                    out[o..o + 4].copy_from_slice(p);
                }
            }
        }
    }
    out
}

fn rgb565(v: u16) -> [i32; 3] {
    let (r, g, b) = ((v >> 11) as i32, ((v >> 5) & 63) as i32, (v & 31) as i32);
    [(r << 3) | (r >> 2), (g << 2) | (g >> 4), (b << 3) | (b >> 2)]
}

/// The 8-byte BC1 colour part (little-endian on every platform).
fn colour_block(b: &[u8], bc1: bool, px: &mut [[u8; 4]; 16]) {
    let (v0, v1) = (u16::from_le_bytes([b[0], b[1]]), u16::from_le_bytes([b[2], b[3]]));
    let (c0, c1) = (rgb565(v0), rgb565(v1));
    let mix = |a: i32, b: i32, wa: i32, wb: i32| ((a * wa + b * wb) / (wa + wb)) as u8;
    let mut pal = [[0u8; 4]; 4];
    pal[0] = [c0[0] as u8, c0[1] as u8, c0[2] as u8, 255];
    pal[1] = [c1[0] as u8, c1[1] as u8, c1[2] as u8, 255];
    if v0 > v1 || !bc1 {
        pal[2] = [mix(c0[0], c1[0], 2, 1), mix(c0[1], c1[1], 2, 1), mix(c0[2], c1[2], 2, 1), 255];
        pal[3] = [mix(c0[0], c1[0], 1, 2), mix(c0[1], c1[1], 1, 2), mix(c0[2], c1[2], 1, 2), 255];
    } else {
        pal[2] = [mix(c0[0], c1[0], 1, 1), mix(c0[1], c1[1], 1, 1), mix(c0[2], c1[2], 1, 1), 255];
        pal[3] = [0, 0, 0, 0];
    }
    let idx = u32::from_le_bytes([b[4], b[5], b[6], b[7]]);
    for (i, p) in px.iter_mut().enumerate() {
        *p = pal[((idx >> (2 * i)) & 3) as usize];
    }
}

/// An 8-byte BC4 / BC3-alpha block to 16 values.
fn alpha_block(b: &[u8]) -> [u8; 16] {
    let (a0, a1) = (b[0] as u32, b[1] as u32);
    let mut pal = [0u8; 8];
    pal[0] = a0 as u8;
    pal[1] = a1 as u8;
    if a0 > a1 {
        for i in 1..7 {
            pal[i + 1] = (((7 - i as u32) * a0 + i as u32 * a1) / 7) as u8;
        }
    } else {
        for i in 1..5 {
            pal[i + 1] = (((5 - i as u32) * a0 + i as u32 * a1) / 5) as u8;
        }
        pal[6] = 0;
        pal[7] = 255;
    }
    let bits = b[2..8].iter().rev().fold(0u64, |acc, &x| (acc << 8) | x as u64);
    let mut out = [0u8; 16];
    for (i, o) in out.iter_mut().enumerate() {
        *o = pal[((bits >> (3 * i)) & 7) as usize];
    }
    out
}

/// Encode RGBA8 as PNG.
pub fn to_png(img: &Image) -> Result<Vec<u8>> {
    let mut out = Vec::new();
    {
        let mut enc = png::Encoder::new(&mut out, img.width, img.height);
        enc.set_color(png::ColorType::Rgba);
        enc.set_depth(png::BitDepth::Eight);
        enc.set_compression(png::Compression::High);
        let mut w = enc.write_header()?;
        w.write_image_data(&img.rgba)?;
        w.finish()?;
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bc1_and_bc3_blocks() {
        // BC1: colour 0 red, colour 1 blue, all pixels index 0 except the last (index 1)
        let mut b = vec![0x00, 0xf8, 0x1f, 0x00, 0, 0, 0, 0x40];
        let mut px = [[0u8; 4]; 16];
        colour_block(&b, true, &mut px);
        assert_eq!(px[0], [255, 0, 0, 255]);
        assert_eq!(px[15], [0, 0, 255, 255]);
        // BC3 alpha: a0=255 a1=0, every index 1 -> 0
        let mut a = vec![255, 0];
        a.extend_from_slice(&[0b0100_1001, 0b1001_0010, 0b0010_0100, 0b0100_1001, 0b1001_0010, 0b0010_0100]);
        assert!(alpha_block(&a).iter().all(|&v| v == 0));
        b.splice(0..0, a);
        let img = decode_blocks(Format::Bc3, &b, 4, 4);
        assert_eq!(&img[..4], &[255, 0, 0, 0]);
    }

    #[test]
    fn decodes_a_linear_rgba8_bflim() {
        let (w, h) = (16u16, 2u16);
        let mut f: Vec<u8> = (0..w as usize * h as usize * 4).map(|i| i as u8).collect();
        let size = f.len() as u32;
        f.extend_from_slice(b"FLIM\xfe\xff\x00\x14\x02\x02\x00\x00");
        f.extend_from_slice(&(size + 0x28).to_be_bytes());
        f.extend_from_slice(&[0, 1, 0, 0]);
        f.extend_from_slice(b"imag");
        f.extend_from_slice(&0x10u32.to_be_bytes());
        f.extend_from_slice(&w.to_be_bytes());
        f.extend_from_slice(&h.to_be_bytes());
        f.extend_from_slice(&0x200u16.to_be_bytes());
        f.extend_from_slice(&[9, 1]); // RGBA8, linear aligned
        f.extend_from_slice(&size.to_be_bytes());
        let img = decode(&f).unwrap();
        assert_eq!((img.width, img.height), (16, 2));
        assert_eq!(img.rgba, f[..size as usize]);
        assert!(to_png(&img).unwrap().starts_with(b"\x89PNG"));
    }
}
