//! Unit tests use synthetic data only. The coverage tests read the player's dump and are
//! ignored by default:
//!
//! ```text
//! INKWELL_DUMP=/path/to/Splatoon.wua [INKWELL_UPDATE=/path/to/update/folder] \
//! INKWELL_MODEL_OUT=/some/scratch/dir cargo test --release armory::model -- --ignored --nocapture
//! ```
//! Output goes only to `INKWELL_MODEL_OUT` (a temp folder if unset).

use super::bfres::{Curve, f16_to_f32};
use super::character::invert_affine;
use super::convert::{IDENTITY, apply, linear_to_srgb, mul, srgb_to_linear, trs};
use super::glb::{GlbBuilder, MaterialOut, Primitive, png};
use super::*;

fn parse_glb(g: &[u8]) -> (serde_json::Value, Vec<u8>) {
    assert_eq!(&g[..4], b"glTF");
    assert_eq!(u32::from_le_bytes(g[4..8].try_into().unwrap()), 2);
    assert_eq!(u32::from_le_bytes(g[8..12].try_into().unwrap()) as usize, g.len());
    let jl = u32::from_le_bytes(g[12..16].try_into().unwrap()) as usize;
    assert_eq!(&g[16..20], b"JSON");
    assert_eq!(jl % 4, 0);
    let doc: serde_json::Value = serde_json::from_slice(&g[20..20 + jl]).unwrap();
    let bl = u32::from_le_bytes(g[20 + jl..24 + jl].try_into().unwrap()) as usize;
    assert_eq!(&g[24 + jl..28 + jl], b"BIN\0");
    (doc, g[28 + jl..28 + jl + bl].to_vec())
}

/// Structural checks a glTF validator would also make: views in range, accessors fit,
/// indices in range, materials/images referenced exist.
fn check_glb(g: &[u8]) {
    let (doc, bin) = parse_glb(g);
    assert_eq!(doc["buffers"][0]["byteLength"].as_u64().unwrap() as usize, bin.len());
    let views = doc["bufferViews"].as_array().unwrap();
    for v in views {
        let o = v["byteOffset"].as_u64().unwrap() as usize;
        assert!(o + v["byteLength"].as_u64().unwrap() as usize <= bin.len());
        assert_eq!(o % 4, 0);
    }
    let acc = doc["accessors"].as_array().unwrap();
    for m in doc["meshes"].as_array().unwrap() {
        for p in m["primitives"].as_array().unwrap() {
            let pos = &acc[p["attributes"]["POSITION"].as_u64().unwrap() as usize];
            let n = pos["count"].as_u64().unwrap();
            assert!(pos["min"].is_array() && pos["max"].is_array());
            for a in ["NORMAL", "TEXCOORD_0"] {
                if let Some(i) = p["attributes"].get(a) {
                    assert_eq!(acc[i.as_u64().unwrap() as usize]["count"].as_u64().unwrap(), n);
                }
            }
            let ia = &acc[p["indices"].as_u64().unwrap() as usize];
            assert_eq!(ia["count"].as_u64().unwrap() % 3, 0);
            let v = &views[ia["bufferView"].as_u64().unwrap() as usize];
            let o = v["byteOffset"].as_u64().unwrap() as usize;
            let c = ia["count"].as_u64().unwrap() as usize;
            let max = if ia["componentType"] == 5123 {
                bin[o..o + 2 * c].chunks(2).map(|x| u16::from_le_bytes([x[0], x[1]]) as u64).max()
            } else {
                bin[o..o + 4 * c].chunks(4).map(|x| u32::from_le_bytes(x.try_into().unwrap()) as u64).max()
            };
            assert!(max.unwrap_or(0) < n, "index out of range");
            assert!(p["material"].as_u64().unwrap() < doc["materials"].as_array().unwrap().len() as u64);
        }
    }
    if let Some(t) = doc.get("textures") {
        for t in t.as_array().unwrap() {
            assert!(t["source"].as_u64().unwrap() < doc["images"].as_array().unwrap().len() as u64);
        }
    }
}

#[test]
fn glb_writer_makes_a_valid_file() {
    let mut b = GlbBuilder::default();
    b.images.push(png(&[255, 0, 0, 255, 0, 255, 0, 128, 0, 0, 255, 255, 9, 9, 9, 255], 2, 2).unwrap());
    b.materials.push(MaterialOut { name: "m".into(), image: Some(0), base_color: [1.0; 4], alpha_mask: true, blend: false, double_sided: true });
    b.primitives.push(Primitive {
        name: "tri".into(),
        positions: vec![[0., 0., 0.], [1., 0., 0.], [0., 1., 0.]],
        normals: vec![[0., 0., 1.]; 3],
        uvs: Some(vec![[0., 0.], [1., 0.], [0., 1.]]),
        indices: vec![0, 1, 2],
        material: 0,
    });
    let g = b.build();
    check_glb(&g);
    let (doc, _) = parse_glb(&g);
    assert_eq!(doc["materials"][0]["alphaMode"], "MASK");
    assert_eq!(doc["accessors"][0]["max"], serde_json::json!([1.0, 1.0, 0.0]));
}

#[test]
fn half_floats() {
    assert_eq!(f16_to_f32(0x3C00), 1.0);
    assert_eq!(f16_to_f32(0xC000), -2.0);
    assert_eq!(f16_to_f32(0x3555), 0.333_251_95);
    assert_eq!(f16_to_f32(0x0001), 5.960_464_5e-8);
}

#[test]
fn linear_curves_interpolate() {
    let c = Curve { target: 0, kind: 1, frames: vec![0.0, 2.0], keys: vec![vec![1.0, 2.0], vec![3.0, 0.0]] };
    assert_eq!(c.eval(0.0), 1.0);
    assert_eq!(c.eval(1.0), 2.0);
    assert_eq!(c.eval(5.0), 3.0);
}

#[test]
fn affine_inverse_round_trips() {
    let m = trs([1., 2., 3.], [0.2, 0.3, 0.1, 0.927], [1.5, 1.5, 1.5]);
    let id = mul(&m, &invert_affine(&m));
    for r in 0..4 {
        for c in 0..4 {
            assert!((id[r][c] - IDENTITY[r][c]).abs() < 1e-4);
        }
    }
    let p = apply(&invert_affine(&m), apply(&m, [4., 5., 6.]));
    assert!((p[0] - 4.).abs() < 1e-4 && (p[1] - 5.).abs() < 1e-4 && (p[2] - 6.).abs() < 1e-4);
}

#[test]
fn srgb_round_trip() {
    for v in [0u8, 10, 128, 200, 255] {
        assert_eq!(linear_to_srgb(srgb_to_linear(v)), v);
    }
}

#[test]
fn rel_paths_are_servable() {
    for p in [
        item_rel_path(ItemKind::Head, "CAP000", Body::Boy),
        item_rel_path(ItemKind::Weapon, "Shot_First00", Body::Girl),
        gear_on_character_rel_path(ItemKind::Shoes, "../x", Body::Girl),
    ] {
        assert!(p.split('/').count() <= 3, "{p}");
        assert!(p.split('/').all(|s| !s.is_empty() && !s.starts_with('.') && s.bytes().all(|c| c.is_ascii_alphanumeric() || b"_-.".contains(&c))), "{p}");
    }
}

// ---- Against the player's dump (ignored by default) ----

fn dump() -> Option<GameFs> {
    let base = std::env::var("INKWELL_DUMP").ok()?;
    let mut srcs = vec![PathBuf::from(base)];
    if let Ok(u) = std::env::var("INKWELL_UPDATE") {
        srcs.push(PathBuf::from(u));
    }
    Some(GameFs::open(&srcs).expect("open dump"))
}

fn out_dir() -> PathBuf {
    let p = std::env::var("INKWELL_MODEL_OUT").map(PathBuf::from).unwrap_or_else(|_| std::env::temp_dir().join("inkwell-model-test"));
    std::fs::create_dir_all(&p).unwrap();
    p
}

/// Converts every gear, weapon set, sub and special the game tables list.
#[test]
#[ignore]
fn converts_every_item_in_the_dump() {
    let Some(fs) = dump() else { return eprintln!("INKWELL_DUMP not set") };
    let out = out_dir();
    let mut report = String::new();
    let (mut ok, mut failed, mut missing) = (0, Vec::new(), Vec::new());
    let mut times = Vec::new();
    let mut sizes = Vec::new();
    let mut seen = std::collections::HashSet::new();
    let tables = [
        ("GearInfo_Head", ItemKind::Head),
        ("GearInfo_Clothes", ItemKind::Clothes),
        ("GearInfo_Shoes", ItemKind::Shoes),
        ("WeaponSet", ItemKind::Weapon),
        ("WeaponInfo_Sub", ItemKind::Sub),
        ("WeaponInfo_Special", ItemKind::Special),
    ];
    for (table, kind) in tables {
        let t = mush(&fs, table).unwrap();
        for row in t.as_array() {
            let key = row.str("Name").to_string();
            let bodies: &[Body] = if kind.is_gear() { &[Body::Girl, Body::Boy] } else { &[Body::Girl] };
            for &body in bodies {
                let src = match resolve(&fs, kind, &key, body) {
                    Ok(s) => s,
                    Err(e) => {
                        failed.push(format!("{} {key}: {e:#}", kind.as_str()));
                        continue;
                    }
                };
                // Unisex gear resolves to the same file for both bodies.
                if !seen.insert((src.files.clone(), src.model.clone())) {
                    continue;
                }
                let t0 = std::time::Instant::now();
                let bytes = match read_bfres(&fs, &src) {
                    Ok(b) => b,
                    Err(e) => {
                        missing.push(format!("{} {key} ({}): {e:#}", kind.as_str(), body.as_str()));
                        continue;
                    }
                };
                match bfres_to_glb(&bytes, src.model.as_deref()) {
                    Ok(g) => {
                        times.push(t0.elapsed().as_secs_f64() * 1000.0);
                        sizes.push(g.len());
                        check_glb(&g);
                        let name = item_rel_path(kind, &key, body).replace('/', "__");
                        std::fs::write(out.join(name), &g).unwrap();
                        ok += 1;
                    }
                    Err(e) => failed.push(format!("{} {key}: {e:#}", kind.as_str())),
                }
            }
        }
    }
    times.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let avg = |v: &[f64]| v.iter().sum::<f64>() / v.len().max(1) as f64;
    report += &format!(
        "converted {ok}, failed {}, not in dump {}\ntime per model: avg {:.1} ms, median {:.1} ms, max {:.1} ms\nsize: avg {} KB, max {} KB\n",
        failed.len(),
        missing.len(),
        avg(&times),
        times.get(times.len() / 2).copied().unwrap_or(0.0),
        times.last().copied().unwrap_or(0.0),
        sizes.iter().sum::<usize>() / sizes.len().max(1) / 1024,
        sizes.iter().max().copied().unwrap_or(0) / 1024
    );
    for f in &failed {
        report += &format!("FAIL {f}\n");
    }
    for m in &missing {
        report += &format!("MISSING {m}\n");
    }
    eprintln!("{report}");
    std::fs::write(out.join("report.txt"), &report).unwrap();
    assert!(failed.is_empty(), "{} items failed to convert", failed.len());
}

#[test]
#[ignore]
fn builds_characters_and_palette() {
    let Some(fs) = dump() else { return eprintln!("INKWELL_DUMP not set") };
    let out = out_dir();
    let pal = palette(&fs).unwrap();
    assert_eq!(pal.skin_tones.len(), 7);
    assert_eq!(pal.eye_colors.len(), 7);
    eprintln!("skin {:?}\neyes {:?}", pal.skin_tones, pal.eye_colors);
    write_previews(&fs, &out).unwrap();
    for f in ["palette.json", "character/girl.glb", "character/boy.glb"] {
        assert!(out.join(f).is_file(), "{f}");
    }
    check_glb(&std::fs::read(out.join("character/girl.glb")).unwrap());
    let req = CharacterRequest {
        body: Body::Boy,
        skin: Some(4),
        eyes: Some(2),
        head: Some("CAP000".into()),
        clothes: Some("TES000".into()),
        shoes: Some("SLO000".into()),
        pose: Pose::Standing,
    };
    let p = character_glb_path(&fs, &out, &req).unwrap();
    check_glb(&std::fs::read(&p).unwrap());
    let g = gear_on_character_glb_path(&fs, &out, ItemKind::Head, "CAP000", Body::Girl).unwrap();
    check_glb(&std::fs::read(&g).unwrap());
}
