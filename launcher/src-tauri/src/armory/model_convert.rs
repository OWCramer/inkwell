//! BFRES model -> GLB: bind pose applied, highest LOD, albedo texture per material.

use super::bfres::{self, Bfres, Model, Shape};
use super::glb::{GlbBuilder, MaterialOut, Primitive, png};
use super::texture;
use anyhow::{Result, anyhow, bail};
use std::collections::HashMap;

pub type Mat4 = [[f32; 4]; 4]; // row-major, column vectors: p' = M * p

pub fn mul(a: &Mat4, b: &Mat4) -> Mat4 {
    let mut o = [[0f32; 4]; 4];
    for i in 0..4 {
        for j in 0..4 {
            o[i][j] = (0..4).map(|k| a[i][k] * b[k][j]).sum();
        }
    }
    o
}

pub const IDENTITY: Mat4 = [[1., 0., 0., 0.], [0., 1., 0., 0.], [0., 0., 1., 0.], [0., 0., 0., 1.]];

pub fn trs(t: [f32; 3], q: [f32; 4], s: [f32; 3]) -> Mat4 {
    let [x, y, z, w] = q;
    let n = (x * x + y * y + z * z + w * w).sqrt().max(1e-12);
    let (x, y, z, w) = (x / n, y / n, z / n, w / n);
    let r = [
        [1. - 2. * (y * y + z * z), 2. * (x * y - z * w), 2. * (x * z + y * w)],
        [2. * (x * y + z * w), 1. - 2. * (x * x + z * z), 2. * (y * z - x * w)],
        [2. * (x * z - y * w), 2. * (y * z + x * w), 1. - 2. * (x * x + y * y)],
    ];
    [
        [r[0][0] * s[0], r[0][1] * s[1], r[0][2] * s[2], t[0]],
        [r[1][0] * s[0], r[1][1] * s[1], r[1][2] * s[2], t[1]],
        [r[2][0] * s[0], r[2][1] * s[1], r[2][2] * s[2], t[2]],
        [0., 0., 0., 1.],
    ]
}

pub fn apply(m: &Mat4, p: [f32; 3]) -> [f32; 3] {
    [
        m[0][0] * p[0] + m[0][1] * p[1] + m[0][2] * p[2] + m[0][3],
        m[1][0] * p[0] + m[1][1] * p[1] + m[1][2] * p[2] + m[1][3],
        m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2] + m[2][3],
    ]
}

pub fn apply_dir(m: &Mat4, p: [f32; 3]) -> [f32; 3] {
    let v = [
        m[0][0] * p[0] + m[0][1] * p[1] + m[0][2] * p[2],
        m[1][0] * p[0] + m[1][1] * p[1] + m[1][2] * p[2],
        m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2],
    ];
    let l = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
    if l > 1e-12 { [v[0] / l, v[1] / l, v[2] / l] } else { [0., 1., 0.] }
}

/// World (model-space) bind matrix of every bone.
pub fn bone_world(model: &Model) -> Vec<Mat4> {
    let bones = &model.skeleton.bones;
    let mut world: Vec<Option<Mat4>> = vec![None; bones.len()];
    fn get(i: usize, bones: &[bfres::Bone], world: &mut Vec<Option<Mat4>>, depth: usize) -> Mat4 {
        if let Some(m) = world[i] {
            return m;
        }
        let b = &bones[i];
        let local = trs(b.translation, b.rotation, b.scale);
        let m = match b.parent {
            Some(p) if p < bones.len() && depth < 256 => mul(&get(p, bones, world, depth + 1), &local),
            _ => local,
        };
        world[i] = Some(m);
        m
    }
    (0..bones.len()).map(|i| get(i, bones, &mut world, 0)).collect()
}

/// Mesh data of one shape in model space (bind pose).
pub struct ShapeMesh {
    pub positions: Vec<[f32; 3]>,
    pub normals: Vec<[f32; 3]>,
    pub uvs: Option<Vec<[f32; 2]>>,
    pub indices: Vec<u32>,
    /// Per-vertex bone influences (bone index, weight), weights summing to 1.
    pub influences: Vec<[(u16, f32); 4]>,
}

pub fn shape_mesh(b: &Bfres, model: &Model, world: &[Mat4], shape: &Shape) -> Result<ShapeMesh> {
    let vb = model.vertex_buffers.get(shape.vertex_buffer).ok_or_else(|| anyhow!("bad vertex buffer index"))?;
    let attr = |n: &str| -> Result<Option<Vec<[f32; 4]>>> {
        match vb.attributes.get(n) {
            Some(a) => Ok(Some(bfres::read_attribute(b.d, vb, a)?)),
            None => Ok(None),
        }
    };
    let pos = attr("_p0")?.ok_or_else(|| anyhow!("no positions"))?;
    let nrm = attr("_n0")?;
    let uv = attr("_u0")?;
    let idx = attr("_i0")?;
    let wgt = attr("_w0")?;
    let n = pos.len();
    let m2b = &model.skeleton.matrix_to_bone;
    let mut positions = Vec::with_capacity(n);
    let mut normals = Vec::with_capacity(n);
    let mut influences = Vec::with_capacity(n);
    let skin = shape.skin_count.max(vb.skin_count) as usize;
    let last = world.len().saturating_sub(1);
    let to_bone = |mi: f32| -> usize { m2b.get(mi as usize).map(|&b| b as usize).unwrap_or(shape.bone).min(last) };
    for i in 0..n {
        let p = [pos[i][0], pos[i][1], pos[i][2]];
        let nn = nrm.as_ref().map(|v| [v[i][0], v[i][1], v[i][2]]).unwrap_or([0., 1., 0.]);
        let mut inf = [(0u16, 0f32); 4];
        match (&idx, skin) {
            (Some(ix), s) if s >= 2 => {
                let mut total = 0.0;
                for k in 0..s.min(4) {
                    let w = wgt.as_ref().map(|w| w[i][k]).unwrap_or(if k == 0 { 1.0 } else { 0.0 });
                    inf[k] = (to_bone(ix[i][k]) as u16, w);
                    total += w;
                }
                if total > 0.0 {
                    for k in 0..4 {
                        inf[k].1 /= total;
                    }
                } else {
                    inf[0].1 = 1.0;
                }
            }
            (Some(ix), 1) => inf[0] = (to_bone(ix[i][0]) as u16, 1.0),
            _ => inf[0] = (shape.bone.min(last) as u16, 1.0),
        }
        // Rigid shapes (0 or 1 influence) are stored relative to their bone; smooth-skinned
        // vertices are already in model space.
        if skin <= 1 && !world.is_empty() {
            let b = inf[0].0 as usize;
            positions.push(apply(&world[b], p));
            normals.push(apply_dir(&world[b], nn));
        } else {
            positions.push(p);
            normals.push(apply_dir(&IDENTITY, nn));
        }
        influences.push(inf);
    }
    let uvs = uv.map(|v| v.iter().map(|t| [t[0], t[1]]).collect());
    for &i in &shape.indices {
        if i as usize >= n {
            bail!("index {i} out of range ({n} vertices)");
        }
    }
    Ok(ShapeMesh { positions, normals, uvs, indices: shape.indices.clone(), influences })
}

/// Decodes a texture of the file to RGBA8.
pub fn texture_rgba(b: &Bfres, name: &str) -> Result<(Vec<u8>, u32, u32)> {
    let t = b.textures.get(name).ok_or_else(|| anyhow!("texture {name} not in the file"))?;
    let data = &b.d[t.data..t.data + t.size];
    let rgba = texture::decode(data, t.width, t.height, t.format, t.pitch, t.tile_mode, t.swizzle, t.comp_sel)?;
    Ok((rgba, t.width, t.height))
}

/// Should this shape be left out of a viewer model?
pub fn skip_shape(model: &Model, shape: &Shape) -> bool {
    let n = shape.name.to_ascii_lowercase();
    let m = model.materials.get(shape.material).map(|m| m.name.to_ascii_lowercase()).unwrap_or_default();
    ["shadow", "outline", "_sdw", "silhouette", "occluder", "collision"]
        .iter()
        .any(|k| n.contains(k) || m.contains(k))
}

/// Hooks that let the character builder adjust a model while it is converted.
#[derive(Default)]
pub struct Hooks<'a> {
    /// Leave out shapes for which this returns false.
    pub filter: Option<&'a dyn Fn(&Shape) -> bool>,
    /// Replace the albedo image of a material (rgba, width, height), e.g. to tint skin.
    pub texture: Option<&'a dyn Fn(&Bfres, &bfres::Material, &mut Vec<u8>, &mut u32, &mut u32)>,
    /// Adjust a material's output (colour factor).
    pub material: Option<&'a dyn Fn(&bfres::Material, &mut MaterialOut)>,
    /// Turn a shape's bind-pose mesh into the meshes to emit (pose it, mirror it, ...).
    pub mesh: Option<&'a dyn Fn(&Shape, ShapeMesh) -> Vec<ShapeMesh>>,
}

/// Picks the model: by exact name, else the first one.
pub fn pick_model<'b>(b: &'b Bfres, name: Option<&str>) -> Result<&'b Model> {
    match name {
        Some(n) => b
            .models
            .iter()
            .find(|m| m.name == n)
            .ok_or_else(|| anyhow!("model {n} not found (have {:?})", b.models.iter().map(|m| &m.name).collect::<Vec<_>>())),
        None => b.models.first().ok_or_else(|| anyhow!("no models in the file")),
    }
}

/// Converts one model of a BFRES into GLB parts. Returns (shapes, shapes skipped).
pub fn convert_model(b: &Bfres, model: &Model, builder: &mut GlbBuilder, hooks: &Hooks) -> Result<(usize, usize)> {
    let world = bone_world(model);
    let mut mat_map: HashMap<usize, usize> = HashMap::new();
    let (mut total, mut skipped) = (0, 0);
    for shape in &model.shapes {
        total += 1;
        if skip_shape(model, shape) || hooks.filter.is_some_and(|f| !f(shape)) {
            skipped += 1;
            continue;
        }
        let mesh = shape_mesh(b, model, &world, shape)?;
        let meshes = match hooks.mesh {
            Some(h) => h(shape, mesh),
            None => vec![mesh],
        };
        let mi = match mat_map.get(&shape.material) {
            Some(&m) => m,
            None => {
                let mat = model.materials.get(shape.material).ok_or_else(|| anyhow!("bad material index"))?;
                let m = material_out(b, mat, builder, hooks)?;
                mat_map.insert(shape.material, m);
                m
            }
        };
        for mesh in meshes {
            builder.primitives.push(Primitive {
                name: shape.name.clone(),
                positions: mesh.positions,
                normals: mesh.normals,
                uvs: mesh.uvs,
                indices: mesh.indices,
                material: mi,
            });
        }
    }
    Ok((total, skipped))
}

/// The albedo texture name of a material.
pub fn albedo_name(mat: &bfres::Material) -> Option<&str> {
    mat.textures
        .iter()
        .find(|(s, _)| s == "_a0")
        .or_else(|| mat.textures.iter().find(|(_, t)| t.ends_with("_Alb")))
        .map(|(_, t)| t.as_str())
}

/// Adds a material (and its albedo image) to the builder; returns its index.
pub fn material_out(b: &Bfres, mat: &bfres::Material, builder: &mut GlbBuilder, hooks: &Hooks) -> Result<usize> {
    let team = mat.options.get("gambit_enable_team_color").map(String::as_str) == Some("1");
    let mut image = None;
    let mut alpha_mask = false;
    if let Some(tn) = albedo_name(mat) {
        if let Ok((mut rgba, mut w, mut h)) = texture_rgba(b, tn) {
            if team {
                apply_team_color(b, mat, &mut rgba, w, h);
            }
            if let Some(hook) = hooks.texture {
                hook(b, mat, &mut rgba, &mut w, &mut h);
            }
            alpha_mask = rgba.chunks_exact(4).any(|p| p[3] < 128);
            builder.images.push(png(&rgba, w, h)?);
            image = Some(builder.images.len() - 1);
        }
    }
    let face = mat.render_info.get("gsys_render_state_display_face").and_then(|v| v.first()).cloned();
    let double_sided = matches!(face.as_deref(), Some("both") | Some("none"));
    // The shader multiplies the albedo by albedo_tex_color; team-coloured parts get the team
    // colour instead, already blended into the image.
    let tint = mat.params.get("albedo_tex_color").filter(|v| v.len() >= 3 && !team);
    let base_color = match tint {
        Some(v) => [v[0].clamp(0., 1.), v[1].clamp(0., 1.), v[2].clamp(0., 1.), 1.],
        None => [1., 1., 1., 1.],
    };
    let mut out = MaterialOut { name: mat.name.clone(), image, base_color, alpha_mask, blend: false, double_sided };
    if let Some(hook) = hooks.material {
        hook(mat, &mut out);
    }
    builder.materials.push(out);
    Ok(builder.materials.len() - 1)
}

/// Ink colour shown on team-coloured parts (ink tanks, tentacles): a neutral orange of our
/// own choosing (the game sets the real one per match), linear RGB.
pub const TEAM_COLOR: [f32; 3] = [0.95, 0.30, 0.02];

pub fn srgb_to_linear(c: u8) -> f32 {
    let c = c as f32 / 255.0;
    if c <= 0.04045 { c / 12.92 } else { ((c + 0.055) / 1.055).powf(2.4) }
}

pub fn linear_to_srgb(v: f32) -> u8 {
    let v = v.clamp(0.0, 1.0);
    let s = if v <= 0.0031308 { v * 12.92 } else { 1.055 * v.powf(1.0 / 2.4) - 0.055 };
    (s * 255.0 + 0.5) as u8
}

/// Samples a texture of size (sw, sh) at the texel matching (x, y) of a (w, h) image.
fn resample(src: &[u8], sw: u32, sh: u32, x: u32, y: u32, w: u32, h: u32) -> [u8; 4] {
    let sx = (x as u64 * sw as u64 / w.max(1) as u64) as usize;
    let sy = (y as u64 * sh as u64 / h.max(1) as u64) as usize;
    let o = (sy * sw as usize + sx) * 4;
    [src[o], src[o + 1], src[o + 2], src[o + 3]]
}

/// Team-coloured materials: the team colour mask (`_tc0`, red channel) blends the
/// albedo toward the team colour.
fn apply_team_color(b: &Bfres, mat: &bfres::Material, rgba: &mut [u8], w: u32, h: u32) {
    let Some((_, tn)) = mat.textures.iter().find(|(s, _)| s == "_tc0") else { return };
    let Ok((mask, mw, mh)) = texture_rgba(b, tn) else { return };
    for y in 0..h {
        for x in 0..w {
            let m = resample(&mask, mw, mh, x, y, w, h)[0] as f32 / 255.0;
            let o = ((y * w + x) * 4) as usize;
            for c in 0..3 {
                let a = srgb_to_linear(rgba[o + c]);
                rgba[o + c] = linear_to_srgb(a + (TEAM_COLOR[c] - a) * m);
            }
        }
    }
}
