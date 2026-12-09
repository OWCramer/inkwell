//! Wii U (GX2 / R600 addrlib) surface tiling: turns a tiled texture into linear rows.
//!
//! Covers the thin tile modes textures use: linear (0, 1), 1D tiled thin (2) and 2D tiled
//! thin (4) with its pipe/bank swizzle. Coordinates are in elements: pixels, or 4x4 blocks
//! for BCn formats.

use anyhow::{Result, bail};

const BANKS: u32 = 4;
const PIPES: u32 = 2;
const GROUP_BITS: u32 = 8; // 256-byte pipe interleave
const PIPE_BITS: u32 = 1;
const BANK_BITS: u32 = 2;

/// How a surface is stored.
#[derive(Clone, Copy, Debug)]
pub struct Surface {
    /// Size in elements.
    pub width: u32,
    pub height: u32,
    /// Bits per element (32 for RGBA8, 64 for BC1/BC4, 128 for BC2/BC3/BC5).
    pub bpp: u32,
    pub tile_mode: u32,
    /// GX2 swizzle value (bits 8..10: bank and pipe swizzle).
    pub swizzle: u32,
}

impl Surface {
    /// (pitch, height) in elements after alignment.
    fn aligned(&self, mode: u32) -> (u32, u32) {
        match mode {
            0 | 1 => (align(self.width, (64 * 8 / self.bpp).max(1)), self.height),
            2 | 3 => (align(self.width, 8), align(self.height, 8)),
            _ => (align(self.width, 8 * BANKS), align(self.height, 8 * PIPES)),
        }
    }

    /// Bytes the stored (tiled) surface takes.
    pub fn size(&self) -> usize {
        self.size_in(self.tile_mode)
    }

    fn size_in(&self, mode: u32) -> usize {
        let (p, h) = self.aligned(mode);
        (p as usize * h as usize * self.bpp as usize).div_ceil(8)
    }
}

fn align(v: u32, a: u32) -> u32 {
    v.div_ceil(a) * a
}

/// Reorder a tiled surface into linear rows of `width` elements.
pub fn untile(s: &Surface, data: &[u8]) -> Result<Vec<u8>> {
    if !matches!(s.bpp, 8 | 16 | 32 | 64 | 128) {
        bail!("unsupported bits per element {}", s.bpp);
    }
    // addrlib drops 2D tiling to 1D for surfaces smaller than a macro tile; the data size
    // tells which one was used.
    let mode = if s.tile_mode == 4 && data.len() < s.size_in(4) && data.len() >= s.size_in(2) { 2 } else { s.tile_mode };
    if !matches!(mode, 0 | 1 | 2 | 4) {
        bail!("unsupported tile mode {mode}");
    }
    let (pitch, height) = s.aligned(mode);
    let bytes = (s.bpp / 8) as usize;
    let mut out = vec![0u8; s.width as usize * s.height as usize * bytes];
    let pipe_swizzle = (s.swizzle >> 8) & 1;
    let bank_swizzle = (s.swizzle >> 9) & 3;
    for y in 0..s.height {
        for x in 0..s.width {
            let addr = match mode {
                0 | 1 => ((y * pitch + x) * s.bpp / 8) as u64,
                2 => addr_micro(x, y, s.bpp, pitch),
                _ => addr_macro(x, y, s.bpp, pitch, height, pipe_swizzle, bank_swizzle),
            } as usize;
            let src = data.get(addr..addr + bytes);
            let Some(src) = src else { bail!("texture data is shorter than its size says") };
            let dst = (y as usize * s.width as usize + x as usize) * bytes;
            out[dst..dst + bytes].copy_from_slice(src);
        }
    }
    Ok(out)
}

fn pixel_index(x: u32, y: u32, bpp: u32) -> u32 {
    let (b0, b1, b2, b3, b4, b5) = match bpp {
        8 => (x & 1, (x & 2) >> 1, (x & 4) >> 2, (y & 2) >> 1, y & 1, (y & 4) >> 2),
        16 => (x & 1, (x & 2) >> 1, (x & 4) >> 2, y & 1, (y & 2) >> 1, (y & 4) >> 2),
        32 | 96 => (x & 1, (x & 2) >> 1, y & 1, (x & 4) >> 2, (y & 2) >> 1, (y & 4) >> 2),
        64 => (x & 1, y & 1, (x & 2) >> 1, (x & 4) >> 2, (y & 2) >> 1, (y & 4) >> 2),
        _ => (y & 1, x & 1, (x & 2) >> 1, (x & 4) >> 2, (y & 2) >> 1, (y & 4) >> 2), // 128
    };
    (b5 << 5) | (b4 << 4) | (b3 << 3) | (b2 << 2) | (b1 << 1) | b0
}

fn addr_micro(x: u32, y: u32, bpp: u32, pitch: u32) -> u64 {
    let micro_tile_bytes = (64 * bpp as u64).div_ceil(8);
    let tiles_per_row = (pitch >> 3) as u64;
    let tile_offset = micro_tile_bytes * ((x >> 3) as u64 + (y >> 3) as u64 * tiles_per_row);
    let pixel_offset = (bpp as u64 * pixel_index(x, y, bpp) as u64) >> 3;
    pixel_offset + tile_offset
}

fn addr_macro(x: u32, y: u32, bpp: u32, pitch: u32, _height: u32, pipe_swizzle: u32, bank_swizzle: u32) -> u64 {
    let elem_offset = (bpp as u64 * pixel_index(x, y, bpp) as u64) >> 3;

    let pipe = ((y >> 3) ^ (x >> 3)) & 1;
    let bank = (((y / (16 * PIPES)) ^ (x >> 3)) & 1) | ((((y / (8 * PIPES)) ^ (x >> 4)) & 1) << 1);
    let swizzle = pipe_swizzle + PIPES * bank_swizzle;
    let mut bank_pipe = pipe + PIPES * bank;
    bank_pipe ^= swizzle; // slice 0, no sample split, so no rotation term
    bank_pipe %= PIPES * BANKS;
    let (pipe, bank) = (bank_pipe % PIPES, bank_pipe / PIPES);

    let (macro_w, macro_h) = (8 * BANKS, 8 * PIPES);
    let tiles_per_row = (pitch / macro_w) as u64;
    let macro_bytes = (bpp as u64 * macro_h as u64 * macro_w as u64).div_ceil(8);
    let macro_offset = ((x / macro_w) as u64 + tiles_per_row * (y / macro_h) as u64) * macro_bytes;

    let group_mask = (1u64 << GROUP_BITS) - 1;
    let total = elem_offset + (macro_offset >> (BANK_BITS + PIPE_BITS));
    let high = (total & !group_mask) << (BANK_BITS + PIPE_BITS);
    let low = total & group_mask;
    ((bank as u64) << (PIPE_BITS + GROUP_BITS)) | ((pipe as u64) << GROUP_BITS) | low | high
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn linear_is_identity() {
        let s = Surface { width: 64, height: 2, bpp: 32, tile_mode: 1, swizzle: 0 };
        let data: Vec<u8> = (0..s.size()).map(|i| i as u8).collect();
        assert_eq!(untile(&s, &data).unwrap(), data[..64 * 2 * 4]);
    }

    #[test]
    fn tiled_addresses_are_a_permutation() {
        for (bpp, mode) in [(32, 4), (64, 4), (128, 4), (128, 2), (32, 2)] {
            let s = Surface { width: 64, height: 32, bpp, tile_mode: mode, swizzle: 0x500 };
            let n = (bpp / 8) as usize;
            assert_eq!(s.size(), 64 * 32 * n);
            // every element lands on a distinct, aligned slot inside the surface
            let mut seen = vec![false; s.size() / n];
            let (pitch, height) = s.aligned(mode);
            for y in 0..32 {
                for x in 0..64 {
                    let a = if mode == 2 { addr_micro(x, y, bpp, pitch) } else { addr_macro(x, y, bpp, pitch, height, 1, 2) } as usize;
                    assert_eq!(a % n, 0);
                    assert!(!seen[a / n], "bpp {bpp} mode {mode}: ({x},{y}) collides");
                    seen[a / n] = true;
                }
            }
        }
    }
}
