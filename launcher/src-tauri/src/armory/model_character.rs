//! The player character (Inkling girl `Player00`, boy `Player01`) as GLB, standing, with the
//! chosen skin tone and eye colour and optionally wearing gear.
//!
//! Where the colours come from: the game picks them with shader-parameter animations in
//! `content/Pack/Player.pack` > `Model/Player00_anim.szs` (and `Player01_anim`): `Color_Skin`
//! animates `albedo_tex_color` of the `M_Body` and `M_Eyelid` materials and `Color_Eye`
//! animates `multi_tex_reg0` of `M_Eye`; the frame number is the index stored in the save
//! (skin 0 lightest .. 6 darkest; eyes Brown, Pink, Blue, Orange, Green, Black, Yellow).
//! These are linear-light multipliers; [`Palette`] gives them as sRGB for swatches.
//!
//! Model layout, so a viewer can recolour without a new file:
//! - material `Skin` (body, face, mouth) and `SkinEyelid`: base colour = skin tone (linear
//!   factor times the skin texture, as the game's shader does);
//! - material `EyeIris`: untextured, base colour = eye colour; it is overlaid by
//!   `EyeOverlay` (alpha-blended sclera, pupil and iris shading), as the game's
//!   `lerp(eye colour, texture, texture alpha)`.
//! Set the colour factors from the "#rrggbb" swatches (sRGB, as three.js `Color` expects).
//!
//! Pose: the bind pose is a T-pose, so the first frame of the `Wait` skeletal animation is
//! applied (linear blend skinning with the model's weights). Gear is moved onto the
//! character by bone name (clothes and shoes are skinned to the same bone names; hats hang
//! off `head`), shoes are mirrored for the right foot as the game does.

use std::collections::HashMap;

use anyhow::{Context, Result, anyhow};

use super::bfres::{self, Bfres, Model, Shape};
use super::convert::{self, Hooks, IDENTITY, Mat4, ShapeMesh, apply, apply_dir, linear_to_srgb, mul, trs};
use super::glb::{GlbBuilder, MaterialOut, Primitive};
use super::{Body, ItemKind, read_bfres, resolve, szs_bfres};
use crate::gamefs::GameFs;

/// The game's skin tones and eye colours, indexed like the save.
#[derive(Clone, Debug, PartialEq)]
pub struct Palette {
    /// sRGB swatches (the linear factors below, encoded).
    pub skin_tones: Vec<[u8; 3]>,
    pub eye_colors: Vec<[u8; 3]>,
    /// The linear-light factors the game's shaders use.
    pub skin_linear: Vec<[f32; 3]>,
    pub eye_linear: Vec<[f32; 3]>,
}

const SKIN_TONES: usize = 7;
const EYE_COLORS: usize = 7;

fn player_file(fs: &GameFs, name: &str) -> Result<Vec<u8>> {
    let pack = fs.sarc("content/Pack/Player.pack")?;
    let entry = format!("Model/{name}.szs");
    let szs = pack.get(&entry).ok_or_else(|| anyhow!("{entry} not in Player.pack"))?;
    szs_bfres(szs).with_context(|| entry.clone())
}

fn anim_colors(anims: &[bfres::ParamAnim], anim: &str, mat: &str, param: &str, n: usize) -> Result<Vec<[f32; 3]>> {
    let a = anims.iter().find(|a| a.name == anim).ok_or_else(|| anyhow!("animation {anim} not found"))?;
    let (_, params) = a.materials.iter().find(|(m, _)| m == mat).ok_or_else(|| anyhow!("{anim} has no {mat}"))?;
    let (_, curves, consts) = params.iter().find(|(p, ..)| p == param).ok_or_else(|| anyhow!("{anim} has no {mat}.{param}"))?;
    let comp = |f: f32, c: u32| -> f32 {
        curves
            .iter()
            .find(|cv| cv.target == 4 * c)
            .map(|cv| cv.eval(f))
            .or_else(|| consts.iter().find(|(t, _)| *t == 4 * c).map(|(_, v)| *v))
            .unwrap_or(1.0)
    };
    Ok((0..n).map(|i| [comp(i as f32, 0), comp(i as f32, 1), comp(i as f32, 2)]).collect())
}

fn palette_from(anim_bfres: &[u8]) -> Result<Palette> {
    let anims = bfres::parse_param_anims(anim_bfres)?;
    let skin_linear = anim_colors(&anims, "Color_Skin", "M_Body", "albedo_tex_color", SKIN_TONES)?;
    let eye_linear = anim_colors(&anims, "Color_Eye", "M_Eye", "multi_tex_reg0", EYE_COLORS)?;
    let srgb = |c: &[f32; 3]| [linear_to_srgb(c[0]), linear_to_srgb(c[1]), linear_to_srgb(c[2])];
    Ok(Palette {
        skin_tones: skin_linear.iter().map(srgb).collect(),
        eye_colors: eye_linear.iter().map(srgb).collect(),
        skin_linear,
        eye_linear,
    })
}

/// Reads the skin tones and eye colours from the dump (`Player00_anim`).
pub fn palette(fs: &GameFs) -> Result<Palette> {
    palette_from(&player_file(fs, "Player00_anim")?)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub enum Pose {
    /// Standing: first frame of the `Wait` animation.
    #[default]
    Standing,
    /// The model's bind pose (a T-pose).
    Bind,
}

/// A character to build.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct CharacterRequest {
    pub body: Body,
    /// Skin tone index (0..7); None = tone 0, for a viewer to recolour.
    pub skin: Option<u8>,
    /// Eye colour index (0..7); None = colour 0.
    pub eyes: Option<u8>,
    /// Gear keys (catalog name like `CAP000`, or id) per slot.
    pub head: Option<String>,
    pub clothes: Option<String>,
    pub shoes: Option<String>,
    pub pose: Pose,
}

impl CharacterRequest {
    pub fn cache_name(&self) -> String {
        let g = |s: &Option<String>| s.as_deref().map(super::safe).unwrap_or_else(|| "-".into());
        format!(
            "{}_s{}_e{}_{}_{}_{}{}",
            self.body.as_str(),
            self.skin.unwrap_or(0),
            self.eyes.unwrap_or(0),
            g(&self.head),
            g(&self.clothes),
            g(&self.shoes),
            if self.pose == Pose::Bind { "_bind" } else { "" }
        )
    }
}

/// Inverse of an affine matrix (rotation/scale + translation).
pub fn invert_affine(m: &Mat4) -> Mat4 {
    let a = [[m[0][0], m[0][1], m[0][2]], [m[1][0], m[1][1], m[1][2]], [m[2][0], m[2][1], m[2][2]]];
    let det = a[0][0] * (a[1][1] * a[2][2] - a[1][2] * a[2][1]) - a[0][1] * (a[1][0] * a[2][2] - a[1][2] * a[2][0])
        + a[0][2] * (a[1][0] * a[2][1] - a[1][1] * a[2][0]);
    if det.abs() < 1e-12 {
        return IDENTITY;
    }
    let inv_det = 1.0 / det;
    let mut i = [[0f32; 3]; 3];
    i[0][0] = (a[1][1] * a[2][2] - a[1][2] * a[2][1]) * inv_det;
    i[0][1] = (a[0][2] * a[2][1] - a[0][1] * a[2][2]) * inv_det;
    i[0][2] = (a[0][1] * a[1][2] - a[0][2] * a[1][1]) * inv_det;
    i[1][0] = (a[1][2] * a[2][0] - a[1][0] * a[2][2]) * inv_det;
    i[1][1] = (a[0][0] * a[2][2] - a[0][2] * a[2][0]) * inv_det;
    i[1][2] = (a[0][2] * a[1][0] - a[0][0] * a[1][2]) * inv_det;
    i[2][0] = (a[1][0] * a[2][1] - a[1][1] * a[2][0]) * inv_det;
    i[2][1] = (a[0][1] * a[2][0] - a[0][0] * a[2][1]) * inv_det;
    i[2][2] = (a[0][0] * a[1][1] - a[0][1] * a[1][0]) * inv_det;
    let t = [m[0][3], m[1][3], m[2][3]];
    let mut o = IDENTITY;
    for r in 0..3 {
        for c in 0..3 {
            o[r][c] = i[r][c];
        }
        o[r][3] = -(i[r][0] * t[0] + i[r][1] * t[1] + i[r][2] * t[2]);
    }
    o
}

/// The character's skeleton in bind and display pose.
struct Rig {
    bind: Vec<Mat4>,
    pose: Vec<Mat4>,
    index: HashMap<String, usize>,
}

impl Rig {
    fn new(model: &Model, anim: Option<&[u8]>, pose: Pose) -> Result<Rig> {
        let bind = convert::bone_world(model);
        let index: HashMap<String, usize> = model.skeleton.bones.iter().enumerate().map(|(i, b)| (b.name.clone(), i)).collect();
        let posed = match (pose, anim) {
            (Pose::Standing, Some(a)) => match bfres::skeletal_anim_frame(a, "Wait", 0.0) {
                Ok(frame) => {
                    let bones = &model.skeleton.bones;
                    let mut world: Vec<Mat4> = Vec::with_capacity(bones.len());
                    for (i, b) in bones.iter().enumerate() {
                        let p = frame.get(&b.name);
                        // Components the animation leaves out keep the bind value.
                        let v3 = |a: Option<[f32; 3]>, d: [f32; 3]| match a {
                            Some(a) => std::array::from_fn(|k| if a[k].is_finite() { a[k] } else { d[k] }),
                            None => d,
                        };
                        let rot = p.and_then(|p| p.rotation).filter(|q| q.iter().all(|c| c.is_finite())).unwrap_or(b.rotation);
                        let local = trs(v3(p.and_then(|p| p.translation), b.translation), rot, v3(p.and_then(|p| p.scale), b.scale));
                        // Parents come before children in the bone array.
                        let w = match b.parent {
                            Some(pi) if pi < i => mul(&world[pi], &local),
                            _ => local,
                        };
                        world.push(w);
                    }
                    world
                }
                Err(e) => {
                    eprintln!("armory: no standing pose ({e:#}); using the bind pose");
                    bind.clone()
                }
            },
            _ => bind.clone(),
        };
        Ok(Rig { bind, pose: posed, index })
    }
}

/// Per gear bone: matrices taking a gear model-space point to the character's bind space
/// and to its display pose, and the character bone it follows.
struct Attach {
    to_bind: Vec<Mat4>,
    to_pose: Vec<Mat4>,
    bone: Vec<usize>,
}

fn attach(gear: &Model, rig: &Rig, fallback: &str) -> Attach {
    let gw = convert::bone_world(gear);
    let bones = &gear.skeleton.bones;
    let fb = rig.index.get(fallback).copied().unwrap_or(0);
    let mut out = Attach { to_bind: Vec::new(), to_pose: Vec::new(), bone: Vec::new() };
    for i in 0..bones.len() {
        let mut j = i;
        let mut steps = 0;
        let (pb, anchor) = loop {
            // Every model has its own "root"; gear hangs off the fallback bone instead.
            if bones[j].name != "root" {
                if let Some(&p) = rig.index.get(&bones[j].name) {
                    break (p, j);
                }
            }
            match bones[j].parent {
                Some(p) if p < bones.len() && steps < 256 => {
                    j = p;
                    steps += 1;
                }
                _ => break (fb, j),
            }
        };
        let inv = invert_affine(&gw[anchor]);
        out.to_bind.push(mul(&rig.bind[pb], &inv));
        out.to_pose.push(mul(&rig.pose[pb], &inv));
        out.bone.push(pb);
    }
    out
}

fn blend(ms: &[Mat4], inf: &[(u16, f32); 4], p: [f32; 3], dir: bool) -> [f32; 3] {
    let mut o = [0f32; 3];
    for &(b, w) in inf {
        if w <= 0.0 {
            continue;
        }
        let Some(m) = ms.get(b as usize) else { continue };
        let q = if dir { apply_dir(m, p) } else { apply(m, p) };
        for k in 0..3 {
            o[k] += w * q[k];
        }
    }
    if dir {
        let l = (o[0] * o[0] + o[1] * o[1] + o[2] * o[2]).sqrt();
        if l > 1e-12 {
            return [o[0] / l, o[1] / l, o[2] / l];
        }
        return [0., 1., 0.];
    }
    o
}

/// Poses a gear (or the character's own) mesh; `mirror` also emits the X-mirrored copy on
/// the right-side bones (for shoes, which only come as a left one).
fn pose_mesh(mesh: &ShapeMesh, at: &Attach, rig: &Rig, mirror: bool) -> Vec<ShapeMesh> {
    let skin: Vec<Mat4> = rig.pose.iter().zip(&rig.bind).map(|(p, b)| mul(p, &invert_affine(b))).collect();
    let mut out = Vec::new();
    let mut posed = ShapeMesh {
        positions: Vec::with_capacity(mesh.positions.len()),
        normals: Vec::with_capacity(mesh.positions.len()),
        uvs: mesh.uvs.clone(),
        indices: mesh.indices.clone(),
        influences: Vec::new(),
    };
    for i in 0..mesh.positions.len() {
        posed.positions.push(blend(&at.to_pose, &mesh.influences[i], mesh.positions[i], false));
        posed.normals.push(blend(&at.to_pose, &mesh.influences[i], mesh.normals[i], true));
    }
    out.push(posed);
    if mirror {
        // Bind space, mirrored in X, then posed with the right-side bones.
        let names: Vec<(&String, &usize)> = rig.index.iter().collect();
        let right_of = |b: usize| -> usize {
            let name = names.iter().find(|(_, i)| **i == b).map(|(n, _)| n.as_str()).unwrap_or("");
            name.strip_suffix("_L").and_then(|s| rig.index.get(&format!("{s}_R")).copied()).unwrap_or(b)
        };
        let mut m = ShapeMesh {
            positions: Vec::with_capacity(mesh.positions.len()),
            normals: Vec::with_capacity(mesh.positions.len()),
            uvs: mesh.uvs.clone(),
            indices: mesh.indices.chunks(3).flat_map(|t| [t[0], t[2], t[1]]).collect(),
            influences: Vec::new(),
        };
        for i in 0..mesh.positions.len() {
            let inf = &mesh.influences[i];
            let mut p = blend(&at.to_bind, inf, mesh.positions[i], false);
            let mut n = blend(&at.to_bind, inf, mesh.normals[i], true);
            p[0] = -p[0];
            n[0] = -n[0];
            let rinf: [(u16, f32); 4] = std::array::from_fn(|k| (right_of(at.bone.get(inf[k].0 as usize).copied().unwrap_or(0)) as u16, inf[k].1));
            m.positions.push(blend(&skin, &rinf, p, false));
            m.normals.push(blend(&skin, &rinf, n, true));
        }
        out.push(m);
    }
    out
}

fn multiply_into(dst: &mut [u8], dw: u32, dh: u32, src: &[u8], sw: u32, sh: u32) {
    for y in 0..dh {
        for x in 0..dw {
            let sx = (x as u64 * sw as u64 / dw as u64) as usize;
            let sy = (y as u64 * sh as u64 / dh as u64) as usize;
            let s = (sy * sw as usize + sx) * 4;
            let d = ((y * dw + x) * 4) as usize;
            for c in 0..3 {
                dst[d + c] = ((dst[d + c] as u32 * src[s + c] as u32 + 127) / 255) as u8;
            }
        }
    }
}

/// The skin materials' image: albedo times the "multi" texture (`*_MltA`, the face and
/// body detail), at the larger of the two sizes; the tone is the material's colour factor.
fn skin_texture(b: &Bfres, mat: &bfres::Material, rgba: &mut Vec<u8>, w: &mut u32, h: &mut u32) {
    let Some((_, mlt)) = mat.textures.iter().find(|(_, t)| t.ends_with("_MltA")) else { return };
    let Ok((m, mw, mh)) = convert::texture_rgba(b, mlt) else { return };
    if mw * mh > *w * *h {
        // Upsample: the detail texture's size, the albedo's alpha (eye openings).
        let mut out = m.clone();
        multiply_into(&mut out, mw, mh, rgba, *w, *h);
        for y in 0..mh {
            for x in 0..mw {
                let sx = (x as u64 * *w as u64 / mw as u64) as usize;
                let sy = (y as u64 * *h as u64 / mh as u64) as usize;
                out[((y * mw + x) * 4 + 3) as usize] = rgba[(sy * *w as usize + sx) * 4 + 3];
            }
        }
        *rgba = out;
        (*w, *h) = (mw, mh);
    } else {
        multiply_into(rgba, *w, *h, &m, mw, mh);
    }
}

struct Ctx<'a> {
    rig: Rig,
    player: &'a Model,
    skin: [f32; 3],
    eyes: [f32; 3],
}

fn is_skin(mat: &str) -> bool {
    mat == "M_Body" || mat == "M_Eyelid"
}

/// Emits the character's own shapes.
fn emit_player(b: &Bfres, cx: &Ctx, builder: &mut GlbBuilder, hide_underwear: bool) -> Result<()> {
    let model = cx.player;
    let at = attach(model, &cx.rig, "root"); // the character itself: root maps to root via the fallback
    let world = convert::bone_world(model);
    let skin = cx.skin;
    let tex_hook = |b: &Bfres, mat: &bfres::Material, rgba: &mut Vec<u8>, w: &mut u32, h: &mut u32| {
        if is_skin(&mat.name) {
            skin_texture(b, mat, rgba, w, h);
        }
    };
    let mat_hook = |mat: &bfres::Material, out: &mut MaterialOut| {
        if is_skin(&mat.name) {
            out.name = if mat.name == "M_Body" { "Skin".into() } else { "SkinEyelid".into() };
            out.base_color = [skin[0], skin[1], skin[2], 1.0];
        }
    };
    let hooks = Hooks { texture: Some(&tex_hook), material: Some(&mat_hook), ..Default::default() };
    let mut mats: HashMap<usize, usize> = HashMap::new();
    let prefix = format!("{}__", model.name);
    for shape in &model.shapes {
        let mat = &model.materials[shape.material];
        let keep = shape.name.starts_with(&prefix) || shape.name.starts_with("eyebrow0__") || shape.name.starts_with("mouth00__");
        if !keep || (hide_underwear && mat.name == "M_Underwear") {
            continue;
        }
        let mesh = convert::shape_mesh(b, model, &world, shape)?;
        let posed = pose_mesh(&mesh, &at, &cx.rig, false).remove(0);
        if mat.name == "M_Eye" {
            emit_eye(b, mat, posed, cx.eyes, builder)?;
            continue;
        }
        let mi = match mats.get(&shape.material) {
            Some(&m) => m,
            None => {
                let m = convert::material_out(b, mat, builder, &hooks)?;
                mats.insert(shape.material, m);
                m
            }
        };
        push(builder, shape, posed, mi);
    }
    Ok(())
}

fn push(builder: &mut GlbBuilder, shape: &Shape, m: ShapeMesh, material: usize) {
    builder.primitives.push(Primitive {
        name: shape.name.clone(),
        positions: m.positions,
        normals: m.normals,
        uvs: m.uvs,
        indices: m.indices,
        material,
    });
}

/// The eye: an untextured iris layer in the eye colour under an alpha-blended copy of the
/// eye texture (its alpha is opaque on the sclera and pupil, partial on the iris).
fn emit_eye(b: &Bfres, mat: &bfres::Material, mesh: ShapeMesh, eyes: [f32; 3], builder: &mut GlbBuilder) -> Result<()> {
    builder.materials.push(MaterialOut {
        name: "EyeIris".into(),
        image: None,
        base_color: [eyes[0], eyes[1], eyes[2], 1.0],
        alpha_mask: false,
        blend: false,
        double_sided: false,
    });
    let iris = builder.materials.len() - 1;
    let mut image = None;
    if let Some(tn) = convert::albedo_name(mat) {
        let (rgba, w, h) = convert::texture_rgba(b, tn)?;
        builder.images.push(super::glb::png(&rgba, w, h)?);
        image = Some(builder.images.len() - 1);
    }
    builder.materials.push(MaterialOut {
        name: "EyeOverlay".into(),
        image,
        base_color: [1.0; 4],
        alpha_mask: false,
        blend: true,
        double_sided: false,
    });
    let overlay = builder.materials.len() - 1;
    // The eyelid sits 0.005 in front of the eye; push the iris layer a little behind the
    // overlay so neither z-fights.
    let sunk: Vec<[f32; 3]> =
        mesh.positions.iter().zip(&mesh.normals).map(|(p, n)| [p[0] - n[0] * 0.004, p[1] - n[1] * 0.004, p[2] - n[2] * 0.004]).collect();
    builder.primitives.push(Primitive {
        name: "EyeIris".into(),
        positions: sunk,
        normals: mesh.normals.clone(),
        uvs: mesh.uvs.clone(),
        indices: mesh.indices.clone(),
        material: iris,
    });
    builder.primitives.push(Primitive {
        name: "EyeOverlay".into(),
        positions: mesh.positions,
        normals: mesh.normals,
        uvs: mesh.uvs,
        indices: mesh.indices,
        material: overlay,
    });
    Ok(())
}

/// Emits one gear item on the character.
fn emit_gear(fs: &GameFs, cx: &Ctx, body: Body, kind: ItemKind, key: &str, builder: &mut GlbBuilder) -> Result<super::ModelSource> {
    let src = resolve(fs, kind, key, body)?;
    let bytes = read_bfres(fs, &src)?;
    let b = bfres::parse(&bytes)?;
    let model = convert::pick_model(&b, src.model.as_deref())?;
    let fallback = match kind {
        ItemKind::Head => "head",
        ItemKind::Shoes => "leg2_L",
        _ => "joint_root",
    };
    let at = attach(model, &cx.rig, fallback);
    let mirror = kind == ItemKind::Shoes;
    let mesh_hook = |_: &Shape, m: ShapeMesh| pose_mesh(&m, &at, &cx.rig, mirror);
    let hooks = Hooks { mesh: Some(&mesh_hook), ..Default::default() };
    convert::convert_model(&b, model, builder, &hooks).with_context(|| format!("converting {key}"))?;
    Ok(src)
}

fn context<'a>(player: &'a Model, anim: &[u8], req_pose: Pose, skin: Option<u8>, eyes: Option<u8>) -> Result<Ctx<'a>> {
    let pal = palette_from(anim)?;
    let rig = Rig::new(player, Some(anim), req_pose)?;
    let skin = pal.skin_linear.get(skin.unwrap_or(0) as usize).copied().unwrap_or(pal.skin_linear[0]);
    let eyes = pal.eye_linear.get(eyes.unwrap_or(0) as usize).copied().unwrap_or(pal.eye_linear[0]);
    Ok(Ctx { rig, player, skin, eyes })
}

/// Builds the character as GLB.
pub fn character_glb(fs: &GameFs, req: &CharacterRequest) -> Result<Vec<u8>> {
    let player_bytes = player_file(fs, req.body.player())?;
    let anim = player_file(fs, &format!("{}_anim", req.body.player()))?;
    let b = bfres::parse(&player_bytes)?;
    let player = b.models.first().ok_or_else(|| anyhow!("no model in {}", req.body.player()))?;
    let cx = context(player, &anim, req.pose, req.skin, req.eyes)?;
    let mut builder = GlbBuilder::default();
    emit_player(&b, &cx, &mut builder, req.clothes.is_some())?;
    for (kind, key) in [(ItemKind::Head, &req.head), (ItemKind::Clothes, &req.clothes), (ItemKind::Shoes, &req.shoes)] {
        if let Some(key) = key {
            emit_gear(fs, &cx, req.body, kind, key, &mut builder)?;
        }
    }
    Ok(builder.build())
}

/// One gear item placed and posed on the character (same space as [`character_glb`] with
/// the default pose), without the character itself.
pub fn gear_on_character_glb(fs: &GameFs, body: Body, kind: ItemKind, key: &str) -> Result<Vec<u8>> {
    anyhow::ensure!(kind.is_gear(), "only gear goes on the character");
    let player_bytes = player_file(fs, body.player())?;
    let anim = player_file(fs, &format!("{}_anim", body.player()))?;
    let b = bfres::parse(&player_bytes)?;
    let player = b.models.first().ok_or_else(|| anyhow!("no model in {}", body.player()))?;
    let cx = context(player, &anim, Pose::Standing, None, None)?;
    let mut builder = GlbBuilder::default();
    emit_gear(fs, &cx, body, kind, key, &mut builder)?;
    Ok(builder.build())
}
