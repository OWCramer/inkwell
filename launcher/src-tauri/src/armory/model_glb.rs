//! A minimal glTF 2.0 binary (GLB) writer: triangle meshes with positions, normals,
//! one UV set and indices, plus base-colour PNG textures.

use serde_json::{Value, json};

pub struct Primitive {
    pub name: String,
    pub positions: Vec<[f32; 3]>,
    pub normals: Vec<[f32; 3]>,
    pub uvs: Option<Vec<[f32; 2]>>,
    pub indices: Vec<u32>,
    pub material: usize,
}

pub struct MaterialOut {
    pub name: String,
    /// Index into `GlbBuilder::images`.
    pub image: Option<usize>,
    pub base_color: [f32; 4],
    pub alpha_mask: bool,
    /// Alpha blending (for overlays); wins over `alpha_mask`.
    pub blend: bool,
    pub double_sided: bool,
}

#[derive(Default)]
pub struct GlbBuilder {
    pub primitives: Vec<Primitive>,
    pub materials: Vec<MaterialOut>,
    /// PNG bytes.
    pub images: Vec<Vec<u8>>,
}

struct Bin {
    data: Vec<u8>,
    views: Vec<Value>,
}

impl Bin {
    fn push(&mut self, bytes: &[u8], target: Option<u32>) -> usize {
        while self.data.len() % 4 != 0 {
            self.data.push(0);
        }
        let mut v = json!({"buffer": 0, "byteOffset": self.data.len(), "byteLength": bytes.len()});
        if let Some(t) = target {
            v["target"] = json!(t);
        }
        self.data.extend_from_slice(bytes);
        self.views.push(v);
        self.views.len() - 1
    }
}

fn f32s(v: impl Iterator<Item = f32>) -> Vec<u8> {
    v.flat_map(|f| f.to_le_bytes()).collect()
}

impl GlbBuilder {
    pub fn build(&self) -> Vec<u8> {
        let mut bin = Bin { data: Vec::new(), views: Vec::new() };
        let mut accessors = Vec::new();
        let mut meshes = Vec::new();
        let mut nodes = Vec::new();
        for p in &self.primitives {
            if p.positions.is_empty() || p.indices.is_empty() {
                continue;
            }
            let mut min = [f32::MAX; 3];
            let mut max = [f32::MIN; 3];
            for v in &p.positions {
                for k in 0..3 {
                    min[k] = min[k].min(v[k]);
                    max[k] = max[k].max(v[k]);
                }
            }
            let n = p.positions.len();
            let pv = bin.push(&f32s(p.positions.iter().flatten().copied()), Some(34962));
            accessors.push(json!({"bufferView": pv, "componentType": 5126, "count": n, "type": "VEC3", "min": min, "max": max}));
            let mut attrs = json!({"POSITION": accessors.len() - 1});
            let nv = bin.push(&f32s(p.normals.iter().flatten().copied()), Some(34962));
            accessors.push(json!({"bufferView": nv, "componentType": 5126, "count": n, "type": "VEC3"}));
            attrs["NORMAL"] = json!(accessors.len() - 1);
            if let Some(uv) = &p.uvs {
                let uvv = bin.push(&f32s(uv.iter().flatten().copied()), Some(34962));
                accessors.push(json!({"bufferView": uvv, "componentType": 5126, "count": n, "type": "VEC2"}));
                attrs["TEXCOORD_0"] = json!(accessors.len() - 1);
            }
            let (ibytes, ctype): (Vec<u8>, u32) = if n <= 65535 {
                (p.indices.iter().flat_map(|&i| (i as u16).to_le_bytes()).collect(), 5123)
            } else {
                (p.indices.iter().flat_map(|&i| i.to_le_bytes()).collect(), 5125)
            };
            let iv = bin.push(&ibytes, Some(34963));
            accessors.push(json!({"bufferView": iv, "componentType": ctype, "count": p.indices.len(), "type": "SCALAR"}));
            meshes.push(json!({"name": p.name, "primitives": [{
                "attributes": attrs, "indices": accessors.len() - 1, "material": p.material, "mode": 4
            }]}));
            nodes.push(json!({"name": p.name, "mesh": meshes.len() - 1}));
        }
        let mut images = Vec::new();
        let mut textures = Vec::new();
        for png in &self.images {
            let v = bin.push(png, None);
            images.push(json!({"bufferView": v, "mimeType": "image/png"}));
            textures.push(json!({"source": images.len() - 1, "sampler": 0}));
        }
        let materials: Vec<Value> = self
            .materials
            .iter()
            .map(|m| {
                let mut pbr = json!({"baseColorFactor": m.base_color, "metallicFactor": 0.0, "roughnessFactor": 0.8});
                if let Some(i) = m.image {
                    pbr["baseColorTexture"] = json!({"index": i});
                }
                let mut v = json!({"name": m.name, "pbrMetallicRoughness": pbr, "doubleSided": m.double_sided});
                if m.blend {
                    v["alphaMode"] = json!("BLEND");
                } else if m.alpha_mask {
                    v["alphaMode"] = json!("MASK");
                    v["alphaCutoff"] = json!(0.5);
                }
                v
            })
            .collect();
        while bin.data.len() % 4 != 0 {
            bin.data.push(0);
        }
        let node_ids: Vec<usize> = (0..nodes.len()).collect();
        let mut doc = json!({
            "asset": {"version": "2.0", "generator": "Inkwell launcher armory"},
            "scene": 0,
            "scenes": [{"nodes": node_ids}],
            "nodes": nodes,
            "meshes": meshes,
            "accessors": accessors,
            "bufferViews": bin.views,
            "buffers": [{"byteLength": bin.data.len()}],
        });
        if !materials.is_empty() {
            doc["materials"] = json!(materials);
        }
        if !images.is_empty() {
            doc["images"] = json!(images);
            doc["textures"] = json!(textures);
            // Repeat wrap, linear mipmapped filtering.
            doc["samplers"] = json!([{"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 10497}]);
        }
        let mut js = serde_json::to_vec(&doc).expect("json");
        while js.len() % 4 != 0 {
            js.push(b' ');
        }
        let total = 12 + 8 + js.len() + 8 + bin.data.len();
        let mut out = Vec::with_capacity(total);
        out.extend_from_slice(b"glTF");
        out.extend_from_slice(&2u32.to_le_bytes());
        out.extend_from_slice(&(total as u32).to_le_bytes());
        out.extend_from_slice(&(js.len() as u32).to_le_bytes());
        out.extend_from_slice(b"JSON");
        out.extend_from_slice(&js);
        out.extend_from_slice(&(bin.data.len() as u32).to_le_bytes());
        out.extend_from_slice(b"BIN\0");
        out.extend_from_slice(&bin.data);
        out
    }
}

/// RGBA8 -> PNG (RGB if fully opaque).
pub fn png(rgba: &[u8], w: u32, h: u32) -> anyhow::Result<Vec<u8>> {
    let opaque = rgba.chunks_exact(4).all(|p| p[3] == 255);
    let mut out = Vec::new();
    {
        let mut enc = png::Encoder::new(&mut out, w, h);
        enc.set_color(if opaque { png::ColorType::Rgb } else { png::ColorType::Rgba });
        enc.set_depth(png::BitDepth::Eight);
        enc.set_compression(png::Compression::Fast);
        let mut wr = enc.write_header()?;
        if opaque {
            let rgb: Vec<u8> = rgba.chunks_exact(4).flat_map(|p| [p[0], p[1], p[2]]).collect();
            wr.write_image_data(&rgb)?;
        } else {
            wr.write_image_data(rgba)?;
        }
    }
    Ok(out)
}
