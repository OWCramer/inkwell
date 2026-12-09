//! FTEX texture (level 0) to RGBA8: untiling via the armory's GX2 code, then BCn or plain
//! pixel decode, then the texture's component selection.
//!
//! BFRES textures need their own decode (not the BFLIM one): BC4/BC5 here are plain
//! red/red-green data (normal maps, masks) whose meaning comes from `comp_sel`.

use anyhow::{Result, bail};

use crate::armory::gx2;

fn rgb565(c: u16) -> [u8; 3] {
    let r = (c >> 11) & 31;
    let g = (c >> 5) & 63;
    let b = c & 31;
    [(r * 255 / 31) as u8, (g * 255 / 63) as u8, (b * 255 / 31) as u8]
}

fn bc1_block(b: &[u8], out: &mut [[u8; 4]; 16], force_opaque: bool) {
    let c0 = u16::from_le_bytes([b[0], b[1]]);
    let c1 = u16::from_le_bytes([b[2], b[3]]);
    let (a, bb) = (rgb565(c0), rgb565(c1));
    let mut pal = [[a[0], a[1], a[2], 255], [bb[0], bb[1], bb[2], 255], [0; 4], [0; 4]];
    let mix = |p: u32, q: u32, n: u32| -> [u8; 4] {
        let f = |i: usize| ((a[i] as u32 * p + bb[i] as u32 * q) / n) as u8;
        [f(0), f(1), f(2), 255]
    };
    if c0 > c1 || force_opaque {
        pal[2] = mix(2, 1, 3);
        pal[3] = mix(1, 2, 3);
    } else {
        pal[2] = mix(1, 1, 2);
        pal[3] = [0, 0, 0, 0];
    }
    let bits = u32::from_le_bytes([b[4], b[5], b[6], b[7]]);
    for i in 0..16 {
        out[i] = pal[((bits >> (2 * i)) & 3) as usize];
    }
}

fn bc4_block(b: &[u8], signed: bool) -> [u8; 16] {
    let (e0, e1) = if signed {
        (((b[0] as i8).max(-127) as i32 + 127) * 255 / 254, ((b[1] as i8).max(-127) as i32 + 127) * 255 / 254)
    } else {
        (b[0] as i32, b[1] as i32)
    };
    let raw0 = if signed { b[0] as i8 as i32 } else { b[0] as i32 };
    let raw1 = if signed { b[1] as i8 as i32 } else { b[1] as i32 };
    let mut pal = [0i32; 8];
    pal[0] = e0;
    pal[1] = e1;
    if raw0 > raw1 {
        for i in 1..7 {
            pal[i + 1] = ((7 - i as i32) * e0 + i as i32 * e1) / 7;
        }
    } else {
        for i in 1..5 {
            pal[i + 1] = ((5 - i as i32) * e0 + i as i32 * e1) / 5;
        }
        pal[6] = 0;
        pal[7] = 255;
    }
    let mut bits = 0u64;
    for i in 0..6 {
        bits |= (b[2 + i] as u64) << (8 * i);
    }
    let mut out = [0u8; 16];
    for i in 0..16 {
        out[i] = pal[((bits >> (3 * i)) & 7) as usize].clamp(0, 255) as u8;
    }
    out
}

/// Decodes level 0 of a GX2 texture to straight RGBA8 (component selection applied).
pub fn decode(
    data: &[u8],
    width: u32,
    height: u32,
    format: u32,
    pitch: u32,
    tile: u32,
    swizzle: u32,
    comp_sel: [u8; 4],
) -> Result<Vec<u8>> {
    let fmt = format & 0x3F;
    let signed = format & 0x200 != 0;
    let (block, bpp) = match fmt {
        0x31 | 0x34 => (true, 64),
        0x32 | 0x33 | 0x35 => (true, 128),
        0x1A | 0x19 => (false, 32),
        0x07 | 0x08 | 0x0A | 0x0B => (false, 16),
        0x01 | 0x02 => (false, 8),
        _ => bail!("texture format {format:#x}"),
    };
    let (ew, eh) = if block { (width.div_ceil(4), height.div_ceil(4)) } else { (width, height) };
    let _ = pitch; // gx2::untile derives the pitch from the width, as GX2 does
    let surface = gx2::Surface { width: ew, height: eh, bpp, tile_mode: tile, swizzle };
    let lin = gx2::untile(&surface, data)?;
    let (w, h) = (width as usize, height as usize);
    let mut rgba = vec![0u8; w * h * 4];
    let mut put = |x: usize, y: usize, p: [u8; 4]| {
        if x < w && y < h {
            rgba[(y * w + x) * 4..(y * w + x) * 4 + 4].copy_from_slice(&p);
        }
    };
    if block {
        let bs = (bpp / 8) as usize;
        for by in 0..eh as usize {
            for bx in 0..ew as usize {
                let b = &lin[(by * ew as usize + bx) * bs..][..bs];
                let mut px = [[0u8; 4]; 16];
                match fmt {
                    0x31 => bc1_block(b, &mut px, false),
                    0x32 => {
                        bc1_block(&b[8..], &mut px, true);
                        for i in 0..16 {
                            px[i][3] = ((b[i / 2] >> (4 * (i % 2))) & 0xF) * 17;
                        }
                    }
                    0x33 => {
                        bc1_block(&b[8..], &mut px, true);
                        let a = bc4_block(&b[..8], false);
                        for i in 0..16 {
                            px[i][3] = a[i];
                        }
                    }
                    0x34 => {
                        let r = bc4_block(b, signed);
                        for i in 0..16 {
                            px[i] = [r[i], 0, 0, 255];
                        }
                    }
                    _ => {
                        let r = bc4_block(&b[..8], signed);
                        let g = bc4_block(&b[8..], signed);
                        for i in 0..16 {
                            px[i] = [r[i], g[i], 0, 255];
                        }
                    }
                }
                for i in 0..16 {
                    put(bx * 4 + i % 4, by * 4 + i / 4, px[i]);
                }
            }
        }
    } else {
        let bs = (bpp / 8) as usize;
        for y in 0..h {
            for x in 0..w {
                let p = &lin[(y * w + x) * bs..][..bs];
                let c = match fmt {
                    0x1A => [p[0], p[1], p[2], p[3]],
                    0x01 => [p[0], 0, 0, 255],
                    0x07 => [p[0], p[1], 0, 255],
                    0x08 => {
                        let c = rgb565(u16::from_be_bytes([p[0], p[1]]));
                        [c[0], c[1], c[2], 255]
                    }
                    _ => bail!("texture format {format:#x}"),
                };
                put(x, y, c);
            }
        }
    }
    // Component selection: 0-3 = R,G,B,A of the decoded value, 4 = 0, 5 = 1.
    if comp_sel != [0, 1, 2, 3] {
        for p in rgba.chunks_exact_mut(4) {
            let src = [p[0], p[1], p[2], p[3]];
            for c in 0..4 {
                p[c] = match comp_sel[c] {
                    s @ 0..=3 => src[s as usize],
                    4 => 0,
                    _ => 255,
                };
            }
        }
    }
    Ok(rgba)
}
