//! A reader for the parts of a Wii U BFRES (FRES version 3.x, big-endian) that a
//! static model viewer needs: FMDL models with their FVTX vertex buffers, FSHP shapes
//! (highest LOD only), FSKL skeleton and FMAT materials, plus embedded FTEX textures.
//!
//! Offsets in this version are self-relative: a field at `p` holding `v` points at `p + v`
//! (0 means none).

use anyhow::{Context, Result, anyhow, bail};
use std::collections::HashMap;

pub struct Bfres<'a> {
    pub d: &'a [u8],
    pub models: Vec<Model>,
    /// Embedded textures by name (data offset into `d`).
    pub textures: HashMap<String, Ftex>,
}

pub struct Model {
    pub name: String,
    pub skeleton: Skeleton,
    pub vertex_buffers: Vec<VertexBuffer>,
    pub shapes: Vec<Shape>,
    pub materials: Vec<Material>,
}

pub struct Bone {
    pub name: String,
    pub parent: Option<usize>,
    pub scale: [f32; 3],
    /// Quaternion (x, y, z, w), already converted from Euler if the bone used Euler angles.
    pub rotation: [f32; 4],
    pub translation: [f32; 3],
}

pub struct Skeleton {
    pub bones: Vec<Bone>,
    /// Matrix palette index -> bone index (smooth matrices first, then rigid).
    pub matrix_to_bone: Vec<u16>,
}

#[derive(Clone, Copy, Debug)]
pub struct Attribute {
    pub buffer: usize,
    pub offset: usize,
    pub format: u32,
}

pub struct VertexBuffer {
    pub count: usize,
    pub skin_count: u8,
    pub attributes: HashMap<String, Attribute>,
    /// (data offset into the file, size, stride) per buffer.
    pub buffers: Vec<(usize, usize, usize)>,
}

pub struct Shape {
    pub name: String,
    pub material: usize,
    pub bone: usize,
    pub vertex_buffer: usize,
    pub skin_count: u8,
    /// Triangle list indices of the highest LOD, first-vertex offset already added.
    pub indices: Vec<u32>,
}

pub struct Material {
    pub name: String,
    /// (sampler name such as "_a0", texture name) in order.
    pub textures: Vec<(String, String)>,
    /// Shader parameters that are plain float vectors (e.g. colour constants), by name.
    pub params: HashMap<String, Vec<f32>>,
    /// Shader options (from the shader assign), by name.
    pub options: HashMap<String, String>,
    pub render_info: HashMap<String, Vec<String>>,
}

#[derive(Clone)]
pub struct Ftex {
    pub width: u32,
    pub height: u32,
    pub format: u32,
    pub tile_mode: u32,
    pub swizzle: u32,
    pub pitch: u32,
    pub comp_sel: [u8; 4],
    pub data: usize,
    pub size: usize,
}

pub(crate) struct R<'a>(pub &'a [u8]);

impl R<'_> {
    pub fn u8(&self, o: usize) -> Result<u8> {
        self.0.get(o).copied().ok_or_else(|| anyhow!("read past end at {o:#x}"))
    }
    pub fn u16(&self, o: usize) -> Result<u16> {
        let b = self.0.get(o..o + 2).ok_or_else(|| anyhow!("read past end at {o:#x}"))?;
        Ok(u16::from_be_bytes([b[0], b[1]]))
    }
    pub fn u32(&self, o: usize) -> Result<u32> {
        let b = self.0.get(o..o + 4).ok_or_else(|| anyhow!("read past end at {o:#x}"))?;
        Ok(u32::from_be_bytes([b[0], b[1], b[2], b[3]]))
    }
    pub fn f32(&self, o: usize) -> Result<f32> {
        Ok(f32::from_bits(self.u32(o)?))
    }
    /// Follows a self-relative offset; None if it is 0.
    pub fn ptr(&self, o: usize) -> Result<Option<usize>> {
        let v = self.u32(o)? as i32;
        if v == 0 {
            return Ok(None);
        }
        let t = o as i64 + v as i64;
        if t < 0 || t as usize >= self.0.len() {
            bail!("offset at {o:#x} points outside the file");
        }
        Ok(Some(t as usize))
    }
    pub fn str_at(&self, p: usize) -> Result<String> {
        let end = self.0[p..].iter().position(|&c| c == 0).ok_or_else(|| anyhow!("unterminated string"))?;
        Ok(String::from_utf8_lossy(&self.0[p..p + end]).into_owned())
    }
    pub fn string(&self, o: usize) -> Result<String> {
        match self.ptr(o)? {
            Some(p) => self.str_at(p),
            None => Ok(String::new()),
        }
    }
    /// Index group (dictionary): (name, data position) for every entry but the root.
    pub fn dict(&self, o: usize) -> Result<Vec<(String, Option<usize>)>> {
        let Some(p) = self.ptr(o)? else { return Ok(Vec::new()) };
        let n = self.u32(p + 4)? as usize;
        let mut out = Vec::with_capacity(n);
        for i in 1..=n {
            let e = p + 8 + i * 16;
            out.push((self.string(e + 8)?, self.ptr(e + 12)?));
        }
        Ok(out)
    }
}

fn expect_magic(r: &R, p: usize, m: &[u8; 4]) -> Result<()> {
    if r.0.get(p..p + 4) != Some(&m[..]) {
        bail!("expected {} at {p:#x}", String::from_utf8_lossy(m));
    }
    Ok(())
}

pub fn parse(d: &[u8]) -> Result<Bfres<'_>> {
    let r = R(d);
    expect_magic(&r, 0, b"FRES")?;
    let version = r.u32(4)?;
    if version >> 24 != 3 {
        bail!("unsupported BFRES version {version:#x} (only Wii U 3.x)");
    }
    let mut models = Vec::new();
    for (name, p) in r.dict(0x20)? {
        let p = p.ok_or_else(|| anyhow!("model {name} has no data"))?;
        models.push(parse_model(&r, p).with_context(|| format!("model {name}"))?);
    }
    let mut textures = HashMap::new();
    for (name, p) in r.dict(0x24)? {
        if let Some(p) = p {
            textures.insert(name.clone(), parse_ftex(&r, p).with_context(|| format!("texture {name}"))?);
        }
    }
    Ok(Bfres { d, models, textures })
}

fn parse_model(r: &R, p: usize) -> Result<Model> {
    expect_magic(r, p, b"FMDL")?;
    let name = r.string(p + 4)?;
    let skel = r.ptr(p + 0x0C)?.ok_or_else(|| anyhow!("no skeleton"))?;
    let skeleton = parse_skeleton(r, skel)?;
    let nvtx = r.u16(p + 0x20)? as usize;
    let mut vertex_buffers = Vec::with_capacity(nvtx);
    if let Some(va) = r.ptr(p + 0x10)? {
        for i in 0..nvtx {
            vertex_buffers.push(parse_fvtx(r, va + i * 0x20)?);
        }
    }
    let mut shapes = Vec::new();
    for (sname, sp) in r.dict(p + 0x14)? {
        let sp = sp.ok_or_else(|| anyhow!("shape {sname} has no data"))?;
        shapes.push(parse_shape(r, sp).with_context(|| format!("shape {sname}"))?);
    }
    let mut materials = Vec::new();
    for (mname, mp) in r.dict(p + 0x18)? {
        let mp = mp.ok_or_else(|| anyhow!("material {mname} has no data"))?;
        materials.push(parse_material(r, mp).with_context(|| format!("material {mname}"))?);
    }
    Ok(Model { name, skeleton, vertex_buffers, shapes, materials })
}

fn euler_to_quat(x: f32, y: f32, z: f32) -> [f32; 4] {
    // Rotation applied X, then Y, then Z (matrix Rz * Ry * Rx).
    let (sx, cx) = (x * 0.5).sin_cos();
    let (sy, cy) = (y * 0.5).sin_cos();
    let (sz, cz) = (z * 0.5).sin_cos();
    [
        sx * cy * cz - cx * sy * sz,
        cx * sy * cz + sx * cy * sz,
        cx * cy * sz - sx * sy * cz,
        cx * cy * cz + sx * sy * sz,
    ]
}

fn parse_skeleton(r: &R, p: usize) -> Result<Skeleton> {
    expect_magic(r, p, b"FSKL")?;
    let nbone = r.u16(p + 0x08)? as usize;
    let nsmooth = r.u16(p + 0x0A)? as usize;
    let nrigid = r.u16(p + 0x0C)? as usize;
    let arr = r.ptr(p + 0x14)?.ok_or_else(|| anyhow!("no bone array"))?;
    // Bone stride: 0x40 in 3.4+, 0x70 (with an inline inverse matrix) before.
    let stride = if nbone > 1 {
        let dict = r.dict(p + 0x10)?;
        match (dict.first().and_then(|e| e.1), dict.get(1).and_then(|e| e.1)) {
            (Some(a), Some(b)) if b > a => b - a,
            _ => 0x40,
        }
    } else {
        0x40
    };
    let mut bones = Vec::with_capacity(nbone);
    for i in 0..nbone {
        let b = arr + i * stride;
        let name = r.string(b)?;
        let parent = r.u16(b + 6)?;
        let flags = r.u32(b + 0x10)?;
        let f = |k: usize| r.f32(b + 0x14 + 4 * k);
        let scale = [f(0)?, f(1)?, f(2)?];
        let rot = [f(3)?, f(4)?, f(5)?, f(6)?];
        let translation = [f(7)?, f(8)?, f(9)?];
        let rotation = if flags & 0x1000 != 0 { euler_to_quat(rot[0], rot[1], rot[2]) } else { rot };
        bones.push(Bone {
            name,
            parent: if parent == 0xFFFF { None } else { Some(parent as usize) },
            scale,
            rotation,
            translation,
        });
    }
    let mut matrix_to_bone = Vec::new();
    if let Some(m) = r.ptr(p + 0x18)? {
        for i in 0..nsmooth + nrigid {
            matrix_to_bone.push(r.u16(m + 2 * i)?);
        }
    }
    Ok(Skeleton { bones, matrix_to_bone })
}

fn parse_fvtx(r: &R, p: usize) -> Result<VertexBuffer> {
    expect_magic(r, p, b"FVTX")?;
    let nattr = r.u8(p + 4)? as usize;
    let nbuf = r.u8(p + 5)? as usize;
    let count = r.u32(p + 8)? as usize;
    let skin_count = r.u8(p + 0x0C)?;
    let mut attributes = HashMap::new();
    if let Some(a) = r.ptr(p + 0x10)? {
        for i in 0..nattr {
            let e = a + i * 0x0C;
            attributes.insert(
                r.string(e)?,
                Attribute { buffer: r.u8(e + 4)? as usize, offset: r.u16(e + 6)? as usize, format: r.u32(e + 8)? },
            );
        }
    }
    let mut buffers = Vec::with_capacity(nbuf);
    if let Some(b) = r.ptr(p + 0x18)? {
        for i in 0..nbuf {
            let e = b + i * 0x18;
            let size = r.u32(e + 4)? as usize;
            let stride = r.u16(e + 0x0C)? as usize;
            let data = r.ptr(e + 0x14)?.ok_or_else(|| anyhow!("vertex buffer without data"))?;
            if data + size > r.0.len() {
                bail!("vertex buffer past end of file");
            }
            buffers.push((data, size, stride));
        }
    }
    Ok(VertexBuffer { count, skin_count, attributes, buffers })
}

fn parse_shape(r: &R, p: usize) -> Result<Shape> {
    expect_magic(r, p, b"FSHP")?;
    let name = r.string(p + 4)?;
    let material = r.u16(p + 0x0E)? as usize;
    let bone = r.u16(p + 0x10)? as usize;
    let vertex_buffer = r.u16(p + 0x12)? as usize;
    let skin_count = r.u8(p + 0x16)?;
    let nmesh = r.u8(p + 0x17)? as usize;
    if nmesh == 0 {
        bail!("no meshes");
    }
    let mesh = r.ptr(p + 0x24)?.ok_or_else(|| anyhow!("no mesh array"))?;
    // LOD 0 is the most detailed.
    let prim = r.u32(mesh)?;
    let ifmt = r.u32(mesh + 4)?;
    let count = r.u32(mesh + 8)? as usize;
    let ib = r.ptr(mesh + 0x14)?.ok_or_else(|| anyhow!("no index buffer"))?;
    let first_vertex = r.u32(mesh + 0x18)?;
    let data = r.ptr(ib + 0x14)?.ok_or_else(|| anyhow!("index buffer without data"))?;
    let mut idx = Vec::with_capacity(count);
    for i in 0..count {
        let v = match ifmt {
            0 => r.u16(data + 2 * i)?.swap_bytes() as u32, // GX2_INDEX_FORMAT_U16_LE
            1 => r.u32(data + 4 * i)?.swap_bytes(),        // GX2_INDEX_FORMAT_U32_LE
            4 => r.u16(data + 2 * i)? as u32,
            9 => r.u32(data + 4 * i)?,
            f => bail!("index format {f}"),
        };
        idx.push(v + first_vertex);
    }
    let indices = match prim {
        4 => idx, // triangles
        6 => {
            // triangle strip
            let mut out = Vec::new();
            for i in 2..idx.len() {
                let (a, b, c) = (idx[i - 2], idx[i - 1], idx[i]);
                if a == b || b == c || a == c {
                    continue;
                }
                if i % 2 == 0 { out.extend([a, b, c]) } else { out.extend([b, a, c]) }
            }
            out
        }
        p => bail!("primitive type {p}"),
    };
    Ok(Shape { name, material, bone, vertex_buffer, skin_count, indices })
}

fn parse_material(r: &R, p: usize) -> Result<Material> {
    expect_magic(r, p, b"FMAT")?;
    let name = r.string(p + 4)?;
    let nsampler = r.u8(p + 0x10)? as usize;
    let ntex = r.u8(p + 0x11)? as usize;
    let nparam = r.u16(p + 0x12)? as usize;
    let mut render_info = HashMap::new();
    for (k, rp) in r.dict(p + 0x1C)? {
        let Some(rp) = rp else { continue };
        // RenderInfo: u16 count, u8 type (0 int, 1 float, 2 string), pad, name offset, values.
        let n = r.u16(rp)? as usize;
        let ty = r.u8(rp + 2)?;
        let mut vals = Vec::new();
        for i in 0..n {
            let o = rp + 8 + 4 * i;
            vals.push(match ty {
                0 => (r.u32(o)? as i32).to_string(),
                1 => r.f32(o)?.to_string(),
                _ => r.string(o)?,
            });
        }
        render_info.insert(k, vals);
    }
    let mut options = HashMap::new();
    if let Some(sa) = r.ptr(p + 0x24)? {
        // ShaderAssign: archive name, model name, revision, u8 nattr, u8 nsampler, u16 noption,
        // attr dict, sampler dict, option dict.
        for (k, v) in r.dict(sa + 0x18).unwrap_or_default() {
            if let Some(v) = v {
                options.insert(k, r.str_at(v).unwrap_or_default());
            }
        }
    }
    let mut texnames = Vec::with_capacity(ntex);
    if let Some(t) = r.ptr(p + 0x28)? {
        for i in 0..ntex {
            texnames.push(r.string(t + i * 8)?);
        }
    }
    let mut samplers = Vec::with_capacity(nsampler);
    if let Some(s) = r.ptr(p + 0x2C)? {
        for i in 0..nsampler {
            // Sampler: GX2Sampler (12 bytes), handle, name offset, u8 index, pad.
            let e = s + i * 0x18;
            samplers.push(r.string(e + 0x10)?);
        }
    }
    let textures = texnames
        .into_iter()
        .enumerate()
        .map(|(i, t)| (samplers.get(i).cloned().unwrap_or_default(), t))
        .collect();
    let mut params = HashMap::new();
    if let (Some(pa), Some(src)) = (r.ptr(p + 0x34)?, r.ptr(p + 0x3C)?) {
        for i in 0..nparam {
            // ShaderParam: u8 type, u8 size, u16 data offset, i32 offset, u32 callback,
            // u16 depend index, u16 depend, name offset. (0x14 bytes)
            let e = pa + i * 0x14;
            let ty = r.u8(e)?;
            let off = r.u16(e + 2)? as usize;
            let pname = r.string(e + 0x10)?;
            // float, float2, float3, float4 are types 0x0C..0x0F
            if (0x0C..=0x0F).contains(&ty) {
                let n = (ty - 0x0B) as usize;
                let mut v = Vec::with_capacity(n);
                for k in 0..n {
                    v.push(r.f32(src + off + 4 * k)?);
                }
                params.insert(pname, v);
            }
        }
    }
    Ok(Material { name, textures, params, options, render_info })
}

fn parse_ftex(r: &R, p: usize) -> Result<Ftex> {
    expect_magic(r, p, b"FTEX")?;
    let comp = r.u32(p + 0x88)?.to_be_bytes();
    let data = r.ptr(p + 0xB0)?.ok_or_else(|| anyhow!("no image data"))?;
    let size = r.u32(p + 0x24)? as usize;
    if data + size > r.0.len() {
        bail!("image data past end of file");
    }
    Ok(Ftex {
        width: r.u32(p + 0x08)?,
        height: r.u32(p + 0x0C)?,
        format: r.u32(p + 0x18)?,
        tile_mode: r.u32(p + 0x34)?,
        swizzle: r.u32(p + 0x38)?,
        pitch: r.u32(p + 0x40)?,
        comp_sel: comp,
        data,
        size,
    })
}

/// Reads one vertex attribute as up to 4 floats per vertex (normalised formats scaled to
/// -1..1 or 0..1; integer formats as plain numbers).
pub fn read_attribute(d: &[u8], vb: &VertexBuffer, a: &Attribute) -> Result<Vec<[f32; 4]>> {
    let &(data, size, stride) = vb.buffers.get(a.buffer).ok_or_else(|| anyhow!("bad buffer index"))?;
    let r = R(d);
    let kind = a.format >> 8; // 0 unorm, 1 uint, 2 snorm, 3 sint, 8 float
    let code = a.format & 0xFF;
    let mut out = Vec::with_capacity(vb.count);
    for i in 0..vb.count {
        let o = data + i * stride + a.offset;
        if o >= data + size {
            bail!("attribute past end of its buffer");
        }
        let mut v = [0f32, 0., 0., 1.];
        let int8 = |k: usize| -> Result<f32> {
            let b = r.u8(o + k)?;
            Ok(match kind {
                0 => b as f32 / 255.0,
                2 => ((b as i8) as f32 / 127.0).max(-1.0),
                3 => (b as i8) as f32,
                _ => b as f32,
            })
        };
        let int16 = |k: usize| -> Result<f32> {
            let b = r.u16(o + 2 * k)?;
            Ok(match kind {
                0 => b as f32 / 65535.0,
                2 => ((b as i16) as f32 / 32767.0).max(-1.0),
                3 => (b as i16) as f32,
                _ => b as f32,
            })
        };
        let half = |k: usize| -> Result<f32> { Ok(f16_to_f32(r.u16(o + 2 * k)?)) };
        match (kind, code) {
            (8, 0x06) => v[0] = r.f32(o)?,
            (8, 0x0D) => (v[0], v[1]) = (r.f32(o)?, r.f32(o + 4)?),
            (8, 0x11) => (v[0], v[1], v[2]) = (r.f32(o)?, r.f32(o + 4)?, r.f32(o + 8)?),
            (8, 0x13) => {
                for k in 0..4 {
                    v[k] = r.f32(o + 4 * k)?
                }
            }
            (8, 0x08) => (v[0], v[1]) = (half(0)?, half(1)?),
            (8, 0x0F) => {
                for k in 0..4 {
                    v[k] = half(k)?
                }
            }
            (_, 0x00) => v[0] = int8(0)?,
            (_, 0x04) => (v[0], v[1]) = (int8(0)?, int8(1)?),
            (_, 0x0A) => {
                for k in 0..4 {
                    v[k] = int8(k)?
                }
            }
            (_, 0x02) => v[0] = int16(0)?,
            (_, 0x07) => (v[0], v[1]) = (int16(0)?, int16(1)?),
            (_, 0x0E) => {
                for k in 0..4 {
                    v[k] = int16(k)?
                }
            }
            (_, 0x0B) => {
                // 10_10_10_2, x in the low bits of a big-endian word
                let w = r.u32(o)?;
                for k in 0..3 {
                    let raw = (w >> (10 * k)) & 0x3FF;
                    v[k] = match kind {
                        2 => (((raw << 22) as i32 >> 22) as f32 / 511.0).max(-1.0),
                        0 => raw as f32 / 1023.0,
                        _ => raw as f32,
                    };
                }
                v[3] = (w >> 30) as f32;
            }
            (_, 0x05) => v[0] = r.u32(o)? as f32,
            (_, 0x0C) => (v[0], v[1]) = (r.u32(o)? as f32, r.u32(o + 4)? as f32),
            _ => bail!("vertex attribute format {:#x}", a.format),
        }
        out.push(v);
    }
    Ok(out)
}

pub fn f16_to_f32(h: u16) -> f32 {
    let s = ((h >> 15) & 1) as u32;
    let e = ((h >> 10) & 0x1F) as i32;
    let m = (h & 0x3FF) as u32;
    let bits = if e == 0 {
        if m == 0 {
            s << 31
        } else {
            // subnormal
            let mut e = -14;
            let mut m = m;
            while m & 0x400 == 0 {
                m <<= 1;
                e -= 1;
            }
            (s << 31) | (((e + 127) as u32) << 23) | ((m & 0x3FF) << 13)
        }
    } else if e == 31 {
        (s << 31) | 0x7F80_0000 | (m << 13)
    } else {
        (s << 31) | (((e - 15 + 127) as u32) << 23) | (m << 13)
    };
    f32::from_bits(bits)
}

/// One animation curve (Wii U AnimCurve), evaluated with [`Curve::eval`].
#[derive(Clone, Debug)]
pub struct Curve {
    /// Byte offset of the animated component within the parameter (0 = x/r, 4 = y/g, ...).
    pub target: u32,
    pub kind: u8, // 0 cubic, 1 linear, 2 baked float, 4 step int, 5 baked int, 6 step bool, 7 baked bool
    pub frames: Vec<f32>,
    /// Per key: coefficients (cubic 4, linear 2, others 1), scale and offset applied.
    pub keys: Vec<Vec<f32>>,
}

impl Curve {
    pub fn eval(&self, f: f32) -> f32 {
        if self.frames.is_empty() {
            return 0.0;
        }
        let mut i = 0;
        while i + 1 < self.frames.len() && self.frames[i + 1] <= f {
            i += 1;
        }
        let k = &self.keys[i];
        let f0 = self.frames[i];
        match self.kind {
            0 | 1 if i + 1 < self.frames.len() && f > f0 => {
                let t = (f - f0) / (self.frames[i + 1] - f0).max(1e-6);
                k.iter().enumerate().map(|(n, c)| c * t.powi(n as i32)).sum()
            }
            _ => k[0],
        }
    }
}

/// Shader parameter animation (FSHU): material name -> parameter name -> curves/constants.
pub struct ParamAnim {
    pub name: String,
    pub materials: Vec<(String, Vec<(String, Vec<Curve>, Vec<(u32, f32)>)>)>,
}

fn parse_curve(r: &R, p: usize) -> Result<Curve> {
    let flags = r.u16(p)?;
    let n = r.u16(p + 2)? as usize;
    let target = r.u32(p + 4)?;
    let scale = r.f32(p + 0x10)?;
    let offset = r.f32(p + 0x14)?;
    let fp = r.ptr(p + 0x1C)?.ok_or_else(|| anyhow!("curve without frames"))?;
    let kp = r.ptr(p + 0x20)?.ok_or_else(|| anyhow!("curve without keys"))?;
    let kind = ((flags >> 4) & 7) as u8;
    let mut frames = Vec::with_capacity(n);
    for i in 0..n {
        frames.push(match flags & 3 {
            0 => r.f32(fp + 4 * i)?,
            1 => (r.u16(fp + 2 * i)? as i16) as f32 / 32.0,
            _ => r.u8(fp + i)? as f32,
        });
    }
    let per = match kind {
        0 => 4,
        1 => 2,
        _ => 1,
    };
    let mut keys = Vec::with_capacity(n);
    for i in 0..n {
        let mut k = Vec::with_capacity(per);
        for c in 0..per {
            let j = i * per + c;
            let raw = match (flags >> 2) & 3 {
                0 => {
                    if kind >= 4 { r.u32(kp + 4 * j)? as i32 as f32 } else { r.f32(kp + 4 * j)? }
                }
                1 => (r.u16(kp + 2 * j)? as i16) as f32,
                _ => (r.u8(kp + j)? as i8) as f32,
            };
            // Only the constant term carries the offset.
            k.push(raw * scale + if c == 0 { offset } else { 0.0 });
        }
        keys.push(k);
    }
    Ok(Curve { target, kind, frames, keys })
}

/// Shader parameter animations of a BFRES (index groups 3-5: FSHU shader param, colour, tex SRT).
pub fn parse_param_anims(d: &[u8]) -> Result<Vec<ParamAnim>> {
    let r = R(d);
    expect_magic(&r, 0, b"FRES")?;
    let mut out = Vec::new();
    for g in 3..6 {
        for (name, p) in r.dict(0x20 + 4 * g)? {
            let Some(p) = p else { continue };
            expect_magic(&r, p, b"FSHU")?;
            let nmat = r.u16(p + 0x14)? as usize;
            let mut materials = Vec::new();
            if let Some(ma) = r.ptr(p + 0x2C)? {
                for m in 0..nmat {
                    let e = ma + m * 0x20;
                    let nparam = r.u16(e)? as usize;
                    let ncurve = r.u16(e + 2)? as usize;
                    let nconst = r.u16(e + 4)? as usize;
                    let mname = r.string(e + 0x10)?;
                    let mut curves = Vec::with_capacity(ncurve);
                    if let Some(cp) = r.ptr(e + 0x18)? {
                        for c in 0..ncurve {
                            curves.push(parse_curve(&r, cp + c * 0x24)?);
                        }
                    }
                    let mut consts = Vec::with_capacity(nconst);
                    if let Some(kp) = r.ptr(e + 0x1C)? {
                        for c in 0..nconst {
                            consts.push((r.u32(kp + 8 * c)?, r.f32(kp + 8 * c + 4)?));
                        }
                    }
                    let mut params = Vec::new();
                    if let Some(pp) = r.ptr(e + 0x14)? {
                        for i in 0..nparam {
                            let q = pp + i * 0x10;
                            let begin = r.u16(q)? as usize;
                            let nf = r.u16(q + 2)? as usize + r.u16(q + 4)? as usize;
                            let bc = r.u16(q + 6)? as usize;
                            let nc = r.u16(q + 8)? as usize;
                            let pname = r.string(q + 0x0C)?;
                            let cs = curves.get(begin..begin + nf).map(|s| s.to_vec()).unwrap_or_default();
                            let ks = consts.get(bc..bc + nc).map(|s| s.to_vec()).unwrap_or_default();
                            params.push((pname, cs, ks));
                        }
                    }
                    materials.push((mname, params));
                }
            }
            out.push(ParamAnim { name, materials });
        }
    }
    Ok(out)
}

/// One bone's pose in a skeletal animation frame (local transform); None = not animated.
#[derive(Clone, Debug)]
pub struct BonePose {
    pub scale: Option<[f32; 3]>,
    pub rotation: Option<[f32; 4]>,
    pub translation: Option<[f32; 3]>,
}

/// Evaluates a skeletal animation (FSKA) by name at `frame`: bone name -> local pose.
pub fn skeletal_anim_frame(d: &[u8], name: &str, frame: f32) -> Result<HashMap<String, BonePose>> {
    let r = R(d);
    expect_magic(&r, 0, b"FRES")?;
    let (_, p) = r
        .dict(0x28)?
        .into_iter()
        .find(|(n, _)| n == name)
        .ok_or_else(|| anyhow!("skeletal animation {name} not found"))?;
    let p = p.ok_or_else(|| anyhow!("animation {name} has no data"))?;
    expect_magic(&r, p, b"FSKA")?;
    let flags = r.u32(p + 0x0C)?;
    let euler = flags & 0x1000 != 0;
    let nbone = r.u16(p + 0x14)? as usize;
    let arr = r.ptr(p + 0x20)?.ok_or_else(|| anyhow!("no bone animations"))?;
    let mut out = HashMap::new();
    for i in 0..nbone {
        let e = arr + i * 0x18;
        let bflags = r.u32(e)?;
        let bname = r.string(e + 4)?;
        let ncurve = r.u8(e + 0x0A)? as usize;
        // Base values (BoneAnimData): scale, rotate, translate, as present.
        let mut vals = [f32::NAN; 10]; // 0..3 scale, 3..6 translate, 6..10 rotate
        let mut has = [false; 3];
        if let Some(base) = r.ptr(e + 0x14)? {
            let mut o = base;
            if bflags & (1 << 3) != 0 {
                for k in 0..3 {
                    vals[k] = r.f32(o + 4 * k)?;
                }
                o += 12;
                has[0] = true;
            }
            if bflags & (1 << 4) != 0 {
                for k in 0..4 {
                    vals[6 + k] = r.f32(o + 4 * k)?;
                }
                o += 16;
                has[2] = true;
            }
            if bflags & (1 << 5) != 0 {
                for k in 0..3 {
                    vals[3 + k] = r.f32(o + 4 * k)?;
                }
                has[1] = true;
            }
        }
        if let Some(cp) = r.ptr(e + 0x10)? {
            for c in 0..ncurve {
                let curve = parse_curve(&r, cp + c * 0x24)?;
                // Curve targets: 0x04 scale xyz, 0x10 translate xyz, 0x20 rotate xyzw.
                let slot = match curve.target {
                    t @ 0x04..=0x0C => (t as usize - 4) / 4,
                    t @ 0x10..=0x18 => 3 + (t as usize - 0x10) / 4,
                    t @ 0x20..=0x2C => 6 + (t as usize - 0x20) / 4,
                    _ => continue,
                };
                vals[slot] = curve.eval(frame);
                has[if slot < 3 { 0 } else if slot < 6 { 1 } else { 2 }] = true;
            }
        }
        let v3 = |o: usize| [vals[o], vals[o + 1], vals[o + 2]];
        let rotation = has[2].then(|| {
            if euler {
                euler_to_quat(vals[6], vals[7], vals[8])
            } else {
                [vals[6], vals[7], vals[8], vals[9]]
            }
        });
        out.insert(
            bname,
            BonePose { scale: has[0].then(|| v3(0)), translation: has[1].then(|| v3(3)), rotation },
        );
    }
    Ok(out)
}
