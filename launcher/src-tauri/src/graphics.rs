//! Graphics settings shown in the launcher.
//!
//! Two kinds of settings end up in Cemu's `settings.xml`:
//! - display settings of the runtime itself (fullscreen, vsync, filters, FPS overlay);
//! - graphic pack presets. Packs such as the resolution pack declare `[Preset]` sections
//!   grouped by `category`, optionally with a `condition` on the pack's variables (the
//!   resolution list depends on the chosen aspect ratio). The launcher reads those straight
//!   from the installed `rules.txt`, so the server can ship new options without a launcher
//!   update.

use std::collections::{BTreeMap, HashMap};

use serde::{Deserialize, Serialize};

/// Cemu `Graphic/VSync` on Vulkan: 0 off, 1 double buffering, 2 triple buffering.
pub const VSYNC_MAX: u8 = 2;
/// Cemu `UpscalingFilter`: 0 linear, 1 bicubic, 2 bicubic hermite, 3 nearest.
pub const FILTER_MAX: u8 = 3;

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct GraphicsSettings {
    pub fullscreen: bool,
    pub vsync: u8,
    pub upscale_filter: u8,
    pub downscale_filter: u8,
    /// Stretch to fill the screen instead of keeping the aspect ratio.
    pub stretch: bool,
    pub show_fps: bool,
    /// pack id -> category -> preset name chosen by the player.
    pub presets: BTreeMap<String, BTreeMap<String, String>>,
}

impl Default for GraphicsSettings {
    fn default() -> Self {
        Self {
            fullscreen: true,
            vsync: 1,
            upscale_filter: 2,
            downscale_filter: 0,
            stretch: false,
            show_fps: false,
            presets: BTreeMap::new(),
        }
    }
}

impl GraphicsSettings {
    pub fn clamp(mut self) -> Self {
        self.vsync = self.vsync.min(VSYNC_MAX);
        self.upscale_filter = self.upscale_filter.min(FILTER_MAX);
        self.downscale_filter = self.downscale_filter.min(FILTER_MAX);
        self
    }
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Preset {
    pub name: String,
    pub category: String,
    pub condition: Option<String>,
    /// `default = 1`: selected when the player hasn't chosen (and it is available).
    pub default: bool,
    pub vars: Vec<(String, f64)>,
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct PackPresets {
    pub defaults: HashMap<String, f64>,
    /// Categories in file order.
    pub categories: Vec<String>,
    pub presets: Vec<Preset>,
}

/// A category as the launcher shows it: the presets currently available and the one in effect.
#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CategoryView {
    pub name: String,
    pub options: Vec<String>,
    pub selected: String,
}

/// Parse the `[Default]` variables and `[Preset]` sections of a graphic pack's rules.txt.
pub fn parse_presets(rules: &str) -> PackPresets {
    let mut out = PackPresets::default();
    let mut section = String::new();
    let mut current: Option<Preset> = None;
    let flush = |p: Option<Preset>, out: &mut PackPresets| {
        if let Some(p) = p.filter(|p| !p.name.is_empty()) {
            if !out.categories.contains(&p.category) {
                out.categories.push(p.category.clone());
            }
            out.presets.push(p);
        }
    };
    for raw in rules.lines() {
        let line = raw.split('#').next().unwrap_or("").trim();
        if line.is_empty() {
            continue;
        }
        if line.starts_with('[') && line.ends_with(']') {
            flush(current.take(), &mut out);
            section = line[1..line.len() - 1].trim().to_ascii_lowercase();
            if section == "preset" {
                current = Some(Preset::default());
            }
            continue;
        }
        let Some((k, v)) = line.split_once('=') else { continue };
        let (k, v) = (k.trim(), v.trim());
        match section.as_str() {
            "default" => {
                if let (Some(name), Some(n)) = (var_name(k), v.parse::<f64>().ok()) {
                    out.defaults.insert(name, n);
                }
            }
            "preset" => {
                let p = current.as_mut().expect("preset section");
                match k {
                    "name" => p.name = v.to_string(),
                    "category" => p.category = v.to_string(),
                    "condition" => p.condition = Some(v.to_string()),
                    "default" => p.default = v.parse::<i64>().is_ok_and(|n| n != 0),
                    _ => {
                        if let (Some(name), Some(n)) = (var_name(k), v.parse::<f64>().ok()) {
                            p.vars.push((name, n));
                        }
                    }
                }
            }
            _ => {}
        }
    }
    flush(current.take(), &mut out);
    out
}

/// `$width` or `$ultrawideHUD:int` -> `width` / `ultrawideHUD`.
fn var_name(key: &str) -> Option<String> {
    let k = key.strip_prefix('$')?;
    Some(k.split(':').next().unwrap_or(k).trim().to_string())
}

/// Resolve the player's choices against the pack: per category, the presets whose condition
/// holds given the presets chosen before it, and the one in effect (the saved choice if still
/// available, otherwise the first). Categories are resolved in file order, as Cemu does.
pub fn resolve(pack: &PackPresets, chosen: Option<&BTreeMap<String, String>>) -> Vec<CategoryView> {
    let mut vars = pack.defaults.clone();
    let mut views = Vec::new();
    for cat in &pack.categories {
        let available: Vec<&Preset> = pack
            .presets
            .iter()
            .filter(|p| &p.category == cat)
            .filter(|p| p.condition.as_deref().is_none_or(|c| eval(c, &vars).is_some_and(|v| v != 0.0)))
            .collect();
        let Some(first) = available.first() else { continue };
        let wanted = chosen.and_then(|c| c.get(cat));
        let sel = available
            .iter()
            .find(|p| Some(&p.name) == wanted)
            .or_else(|| available.iter().find(|p| p.default))
            .unwrap_or(first);
        for (k, v) in &sel.vars {
            vars.insert(k.clone(), *v);
        }
        views.push(CategoryView {
            name: cat.clone(),
            options: available.iter().map(|p| p.name.clone()).collect(),
            selected: sel.name.clone(),
        });
    }
    views
}

// ---------- condition expressions ----------
// Cemu's conditions are arithmetic over pack variables: numbers, $vars, + - * /, comparisons
// (== != < > <= >=, which yield 1 or 0) and parentheses.

#[derive(Debug, Clone, PartialEq)]
enum Tok {
    Num(f64),
    Var(String),
    Op(&'static str),
    LParen,
    RParen,
}

fn tokenize(s: &str) -> Option<Vec<Tok>> {
    let b = s.as_bytes();
    let mut i = 0;
    let mut out = Vec::new();
    while i < b.len() {
        let c = b[i] as char;
        if c.is_whitespace() {
            i += 1;
        } else if c.is_ascii_digit() || c == '.' {
            let start = i;
            while i < b.len() && ((b[i] as char).is_ascii_digit() || b[i] == b'.') {
                i += 1;
            }
            out.push(Tok::Num(s[start..i].parse().ok()?));
        } else if c == '$' {
            let start = i + 1;
            i += 1;
            while i < b.len() && ((b[i] as char).is_ascii_alphanumeric() || b[i] == b'_') {
                i += 1;
            }
            out.push(Tok::Var(s[start..i].to_string()));
        } else if c == '(' {
            out.push(Tok::LParen);
            i += 1;
        } else if c == ')' {
            out.push(Tok::RParen);
            i += 1;
        } else {
            let two = s.get(i..i + 2).unwrap_or("");
            let op = ["==", "!=", "<=", ">="].into_iter().find(|o| *o == two);
            if let Some(op) = op {
                out.push(Tok::Op(op));
                i += 2;
            } else {
                let op = ["+", "-", "*", "/", "<", ">"].into_iter().find(|o| o.as_bytes()[0] == b[i])?;
                out.push(Tok::Op(op));
                i += 1;
            }
        }
    }
    Some(out)
}

pub fn eval(expr: &str, vars: &HashMap<String, f64>) -> Option<f64> {
    let toks = tokenize(expr)?;
    let mut p = Parser { toks: &toks, pos: 0, vars };
    let v = p.comparison()?;
    (p.pos == toks.len()).then_some(v)
}

struct Parser<'a> {
    toks: &'a [Tok],
    pos: usize,
    vars: &'a HashMap<String, f64>,
}

impl Parser<'_> {
    fn peek_op(&self, ops: &[&str]) -> Option<&'static str> {
        match self.toks.get(self.pos) {
            Some(Tok::Op(o)) if ops.contains(o) => Some(o),
            _ => None,
        }
    }
    fn comparison(&mut self) -> Option<f64> {
        let mut l = self.sum()?;
        while let Some(op) = self.peek_op(&["==", "!=", "<", ">", "<=", ">="]) {
            self.pos += 1;
            let r = self.sum()?;
            let t = match op {
                "==" => l == r,
                "!=" => l != r,
                "<" => l < r,
                ">" => l > r,
                "<=" => l <= r,
                _ => l >= r,
            };
            l = if t { 1.0 } else { 0.0 };
        }
        Some(l)
    }
    fn sum(&mut self) -> Option<f64> {
        let mut l = self.product()?;
        while let Some(op) = self.peek_op(&["+", "-"]) {
            self.pos += 1;
            let r = self.product()?;
            l = if op == "+" { l + r } else { l - r };
        }
        Some(l)
    }
    fn product(&mut self) -> Option<f64> {
        let mut l = self.unary()?;
        while let Some(op) = self.peek_op(&["*", "/"]) {
            self.pos += 1;
            let r = self.unary()?;
            l = if op == "*" { l * r } else { l / r };
        }
        Some(l)
    }
    fn unary(&mut self) -> Option<f64> {
        if self.peek_op(&["-"]).is_some() {
            self.pos += 1;
            return Some(-self.unary()?);
        }
        let t = self.toks.get(self.pos)?.clone();
        self.pos += 1;
        match t {
            Tok::Num(n) => Some(n),
            Tok::Var(v) => self.vars.get(&v).copied(),
            Tok::LParen => {
                let v = self.comparison()?;
                matches!(self.toks.get(self.pos), Some(Tok::RParen)).then(|| self.pos += 1)?;
                Some(v)
            }
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const RULES: &str = r#"
[Definition]
titleIds = 0005000010176900
name = Graphic Options

[Default]
$width = 1280
$height = 720
$aspectRatioWidth = 16
$aspectRatioHeight = 9
$ultrawideHUD:int = 1

# Aspect Ratio
[Preset]
name = 16:9 (Default)
category = Aspect Ratio
$aspectRatioWidth = 16
$aspectRatioHeight = 9

[Preset]
name = 21:9
category = Aspect Ratio
$aspectRatioWidth = 21
$aspectRatioHeight = 9

[Preset]
name = 640x360
category = TV Resolution
condition = ((($aspectRatioWidth - 16) == 0) + (($aspectRatioHeight - 9) == 0)) == 2
$width = 640

[Preset]
name = 1280x720 (HD, Default)
category = TV Resolution
default = 1
condition = ((($aspectRatioWidth - 16) == 0) + (($aspectRatioHeight - 9) == 0)) == 2
$width = 1280

[Preset]
name = 1920x1080 (Full HD)
category = TV Resolution
default = 0
condition = ((($aspectRatioWidth - 16) == 0) + (($aspectRatioHeight - 9) == 0)) == 2
$width = 1920

[Preset]
name = 2560x1080
category = TV Resolution
condition = ((($aspectRatioWidth - 21) == 0) + (($aspectRatioHeight - 9) == 0)) == 2
$width = 2560

[Preset]
name = Low
category = Shadows
$shadowQuality = 0.5

[TextureRedefine]
width = 1280
"#;

    #[test]
    fn parses_presets_and_defaults() {
        let p = parse_presets(RULES);
        assert_eq!(p.categories, ["Aspect Ratio", "TV Resolution", "Shadows"]);
        assert_eq!(p.presets.len(), 7);
        assert_eq!(p.defaults["ultrawideHUD"], 1.0);
        assert_eq!(p.presets[6].vars, [("shadowQuality".to_string(), 0.5)]);
    }

    #[test]
    fn conditions_follow_earlier_choices() {
        let p = parse_presets(RULES);
        let v = resolve(&p, None);
        assert_eq!(v[1].options, ["640x360", "1280x720 (HD, Default)", "1920x1080 (Full HD)"]);
        assert_eq!(v[1].selected, "1280x720 (HD, Default)");
        assert_eq!(v[2].selected, "Low");

        let mut chosen = BTreeMap::new();
        chosen.insert("Aspect Ratio".to_string(), "21:9".to_string());
        chosen.insert("TV Resolution".to_string(), "1920x1080 (Full HD)".to_string());
        let v = resolve(&p, Some(&chosen));
        assert_eq!(v[0].selected, "21:9");
        assert_eq!(v[1].options, ["2560x1080"]);
        assert_eq!(v[1].selected, "2560x1080", "a choice that no longer applies falls back");
    }

    #[test]
    fn evaluates_expressions() {
        let mut vars = HashMap::new();
        vars.insert("a".to_string(), 16.0);
        assert_eq!(eval("(($a - 16) == 0) + 1", &vars), Some(2.0));
        assert_eq!(eval("$a / 2 * 3 >= 24", &vars), Some(1.0));
        assert_eq!(eval("-$a + 20", &vars), Some(4.0));
        assert_eq!(eval("$missing == 1", &vars), None);
        assert_eq!(eval("(1 + 2", &vars), None);
    }

    #[test]
    fn real_pack_resolves() {
        let rules = include_str!("../../../server/updates/packs/graphics/rules.txt");
        let p = parse_presets(rules);
        let v = resolve(&p, None);
        let names: Vec<_> = v.iter().map(|c| c.name.as_str()).collect();
        assert!(names.contains(&"TV Resolution"), "{names:?}");
        let tv = v.iter().find(|c| c.name == "TV Resolution").unwrap();
        assert!(tv.options.iter().any(|o| o.starts_with("1920x1080")), "{:?}", tv.options);
        assert!(tv.options.iter().all(|o| !o.starts_with("2560x1080")), "only 16:9 sizes by default");
        assert!(tv.selected.starts_with("1280x720"), "{}", tv.selected);
    }
}
