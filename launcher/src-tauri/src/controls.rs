//! Controller setup chosen in the launcher, written as the runtime's input profile.
//!
//! The runtime (our Cemu fork) reads `controllerProfiles/controller0.xml`. We emulate a
//! Wii U GamePad driven by "any connected controller": an SDL entry with an all-zero GUID,
//! which the fork binds to whatever controller is plugged in (first one for player 1).
//! Inputs are named after SDL's positional game controller layout, which is also the browser
//! Gamepad API "standard" layout the launcher uses to capture remaps.

use std::collections::BTreeMap;
use std::path::Path;

use anyhow::{Result, bail};
use serde::{Deserialize, Serialize};

use crate::paths::Layout;

/// SDL GUID meaning "any controller" in the Inkwell runtime.
const ANY_CONTROLLER_UUID: &str = "0_00000000000000000000000000000000";

/// Wii U GamePad inputs: (name shown/stored, Cemu VPAD mapping id).
pub const GAMEPAD_BUTTONS: &[(&str, u32)] = &[
    ("A", 1),
    ("B", 2),
    ("X", 3),
    ("Y", 4),
    ("L", 5),
    ("R", 6),
    ("ZL", 7),
    ("ZR", 8),
    ("+", 9),
    ("-", 10),
    ("Up", 11),
    ("Down", 12),
    ("Left", 13),
    ("Right", 14),
    ("L stick press", 15),
    ("R stick press", 16),
    ("L stick up", 17),
    ("L stick down", 18),
    ("L stick left", 19),
    ("L stick right", 20),
    ("R stick up", 21),
    ("R stick down", 22),
    ("R stick left", 23),
    ("R stick right", 24),
    ("Show GamePad screen", 26),
    ("Home", 27),
];

/// Physical inputs (SDL / browser standard layout) -> Cemu `Buttons2` code.
/// Face buttons are positional: south, east, west, north.
pub const SOURCES: &[(&str, u64)] = &[
    ("south", 0),
    ("east", 1),
    ("west", 2),
    ("north", 3),
    ("select", 4),
    ("guide", 5),
    ("start", 6),
    ("l3", 7),
    ("r3", 8),
    ("lb", 9),
    ("rb", 10),
    ("dup", 11),
    ("ddown", 12),
    ("dleft", 13),
    ("dright", 14),
    ("misc", 15),
    ("touchpad", 20),
    ("lt", 42),
    ("rt", 43),
    ("lx+", 38),
    ("ly+", 39),
    ("rx+", 40),
    ("ry+", 41),
    ("lx-", 44),
    ("ly-", 45),
    ("rx-", 46),
    ("ry-", 47),
];

/// Same layout as a Wii U GamePad / Switch controller: the east button is A.
const DEFAULT_MAP: &[(&str, &str)] = &[
    ("A", "east"),
    ("B", "south"),
    ("X", "north"),
    ("Y", "west"),
    ("L", "lb"),
    ("R", "rb"),
    ("ZL", "lt"),
    ("ZR", "rt"),
    ("+", "start"),
    ("-", "select"),
    ("Up", "dup"),
    ("Down", "ddown"),
    ("Left", "dleft"),
    ("Right", "dright"),
    ("L stick press", "l3"),
    ("R stick press", "r3"),
    ("L stick up", "ly-"),
    ("L stick down", "ly+"),
    ("L stick left", "lx-"),
    ("L stick right", "lx+"),
    ("R stick up", "ry-"),
    ("R stick down", "ry+"),
    ("R stick left", "rx-"),
    ("R stick right", "rx+"),
    ("Show GamePad screen", "touchpad"),
    ("Home", "guide"),
];

#[cfg_attr(test, derive(ts_rs::TS), ts(export))]
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct ControlSettings {
    /// Gyro aiming from the controller's motion sensor. Also the game's own Motion Controls
    /// option: off, the right stick aims up and down as well as left and right.
    pub motion: bool,
    /// The game's camera sensitivity, as its options menu shows it: -5..=5 in steps of 0.5.
    pub aim_sensitivity: f32,
    /// Invert vertical aiming.
    pub invert_y: bool,
    /// Invert horizontal aiming.
    pub invert_x: bool,
    /// 0..=1
    pub rumble: f32,
    /// Stick deadzone, 0..=0.9
    pub deadzone: f32,
    /// GamePad input -> physical input, overriding the default layout. "" unbinds.
    pub remap: BTreeMap<String, String>,
}

impl Default for ControlSettings {
    fn default() -> Self {
        Self {
            motion: false,
            aim_sensitivity: 0.0,
            invert_y: false,
            invert_x: false,
            rumble: 0.5,
            deadzone: 0.15,
            remap: BTreeMap::new(),
        }
    }
}

impl ControlSettings {
    pub fn validate(mut self) -> Result<Self> {
        self.rumble = self.rumble.clamp(0.0, 1.0);
        self.deadzone = self.deadzone.clamp(0.0, 0.9);
        self.aim_sensitivity = if self.aim_sensitivity.is_finite() {
            (self.aim_sensitivity.clamp(-5.0, 5.0) * 2.0).round() / 2.0
        } else {
            0.0
        };
        for (target, source) in &self.remap {
            if !GAMEPAD_BUTTONS.iter().any(|(n, _)| n == target) {
                bail!("unknown GamePad input {target:?}");
            }
            if !source.is_empty() && !SOURCES.iter().any(|(n, _)| n == source) {
                bail!("unknown controller input {source:?}");
            }
        }
        // drop entries equal to the default so new defaults reach players later
        self.remap.retain(|t, s| default_source(t) != Some(s.as_str()));
        Ok(self)
    }

    /// Every GamePad input with the physical input it is bound to ("" when unbound).
    pub fn bindings(&self) -> Vec<(String, String)> {
        GAMEPAD_BUTTONS
            .iter()
            .map(|(name, _)| {
                let src = self
                    .remap
                    .get(*name)
                    .map(String::as_str)
                    .or_else(|| default_source(name))
                    .unwrap_or("");
                (name.to_string(), src.to_string())
            })
            .collect()
    }
}

fn default_source(target: &str) -> Option<&'static str> {
    DEFAULT_MAP.iter().find(|(t, _)| *t == target).map(|(_, s)| *s)
}

fn xml_escape(s: &str) -> String {
    s.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;")
}

/// The runtime's controller profile for player 1.
pub fn profile_xml(c: &ControlSettings) -> String {
    let mut mappings = String::new();
    for (target, source) in c.bindings() {
        let Some(id) = GAMEPAD_BUTTONS.iter().find(|(n, _)| *n == target).map(|(_, id)| *id) else { continue };
        let Some(code) = SOURCES.iter().find(|(n, _)| *n == source).map(|(_, c)| *c) else { continue };
        mappings.push_str(&format!(
            "\t\t\t<entry>\n\t\t\t\t<mapping>{id}</mapping>\n\t\t\t\t<button>{code}</button>\n\t\t\t</entry>\n"
        ));
    }
    format!(
        r#"<?xml version="1.0" encoding="UTF-8"?>
<emulated_controller>
	<type>Wii U GamePad</type>
	<toggle_display>0</toggle_display>
	<controller>
		<api>SDLController</api>
		<uuid>{uuid}</uuid>
		<display_name>{name}</display_name>
		<motion>{motion}</motion>
		<rumble>{rumble}</rumble>
		<axis>
			<deadzone>{dz}</deadzone>
			<range>1</range>
		</axis>
		<rotation>
			<deadzone>{dz}</deadzone>
			<range>1</range>
		</rotation>
		<trigger>
			<deadzone>0.25</deadzone>
			<range>1</range>
		</trigger>
		<mappings>
{mappings}		</mappings>
	</controller>
</emulated_controller>
"#,
        uuid = ANY_CONTROLLER_UUID,
        name = xml_escape("Controller"),
        motion = c.motion,
        rumble = c.rumble,
        dz = c.deadzone,
    )
}

pub fn write_profile(layout: &Layout, c: &ControlSettings) -> Result<()> {
    let dir = layout.profile_dir().join("controllerProfiles");
    std::fs::create_dir_all(&dir)?;
    write_atomic(&dir.join("controller0.xml"), profile_xml(c).as_bytes())
}

fn write_atomic(path: &Path, bytes: &[u8]) -> Result<()> {
    let tmp = path.with_extension("xml.tmp");
    std::fs::write(&tmp, bytes)?;
    std::fs::rename(tmp, path)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_profile_is_complete_and_parses() {
        let xml = profile_xml(&ControlSettings::default());
        let root = xmltree::Element::parse(xml.as_bytes()).unwrap();
        assert_eq!(root.get_child("type").unwrap().get_text().unwrap(), "Wii U GamePad");
        let c = root.get_child("controller").unwrap();
        assert_eq!(c.get_child("uuid").unwrap().get_text().unwrap(), ANY_CONTROLLER_UUID);
        let entries: Vec<(u32, u64)> = c
            .get_child("mappings")
            .unwrap()
            .children
            .iter()
            .filter_map(|n| n.as_element())
            .map(|e| {
                (
                    e.get_child("mapping").unwrap().get_text().unwrap().parse().unwrap(),
                    e.get_child("button").unwrap().get_text().unwrap().parse().unwrap(),
                )
            })
            .collect();
        assert_eq!(entries.len(), GAMEPAD_BUTTONS.len());
        // Wii U A is the east face button (SDL B = 1); left stick up is -Y (kAxisYN = 45)
        assert!(entries.contains(&(1, 1)));
        assert!(entries.contains(&(17, 45)));
        assert!(entries.contains(&(8, 43)), "ZR on the right trigger");
    }

    #[test]
    fn remaps_apply_and_validate() {
        let mut c = ControlSettings::default();
        c.remap.insert("ZR".into(), "rb".into());
        c.remap.insert("A".into(), "east".into()); // same as default: dropped
        c.remap.insert("Home".into(), String::new());
        let c = c.validate().unwrap();
        assert_eq!(c.remap.len(), 2);
        let b: BTreeMap<_, _> = c.bindings().into_iter().collect();
        assert_eq!(b["ZR"], "rb");
        assert_eq!(b["Home"], "");
        let xml = profile_xml(&c);
        assert!(xml.contains("<mapping>8</mapping>\n\t\t\t\t<button>10</button>"));
        assert!(!xml.contains("<mapping>27</mapping>"), "unbound input is left out");

        let mut bad = ControlSettings::default();
        bad.remap.insert("ZR".into(), "laser".into());
        assert!(bad.validate().is_err());
    }
}
