// Settings dialog: graphics (runtime display options + graphic pack presets) and controls.
import { invoke } from "@tauri-apps/api/core";

type Graphics = {
  fullscreen: boolean; vsync: number; upscaleFilter: number; downscaleFilter: number;
  stretch: boolean; showFps: boolean; presets: Record<string, Record<string, string>>;
};
type Category = { name: string; options: string[]; selected: string };
type GraphicsView = { settings: Graphics; packs: { id: string; name: string; categories: Category[] }[] };
type Controls = {
  motion: boolean; aimSensitivity: number; invertY: boolean; invertX: boolean;
  rumble: number; deadzone: number; remap: Record<string, string>;
};
type ControlsView = { settings: Controls; bindings: [string, string][] };

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
const esc = (s: string) => { const d = document.createElement("div"); d.textContent = s; return d.innerHTML; };

// Browser Gamepad API "standard" layout -> the launcher's input names (SDL positional layout).
const BUTTONS = ["south", "east", "west", "north", "lb", "rb", "lt", "rt", "select", "start", "l3", "r3",
  "dup", "ddown", "dleft", "dright", "guide", "touchpad"];
const AXES = ["lx", "ly", "rx", "ry"];
const LABELS: Record<string, string> = {
  south: "Bottom face", east: "Right face", west: "Left face", north: "Top face", select: "Select / Share",
  guide: "Home / Guide", start: "Start / Options", l3: "L stick press", r3: "R stick press", lb: "Left bumper",
  rb: "Right bumper", lt: "Left trigger", rt: "Right trigger", dup: "D-pad up", ddown: "D-pad down",
  dleft: "D-pad left", dright: "D-pad right", misc: "Capture", touchpad: "Touchpad",
  "lx+": "L stick right", "lx-": "L stick left", "ly+": "L stick down", "ly-": "L stick up",
  "rx+": "R stick right", "rx-": "R stick left", "ry+": "R stick down", "ry-": "R stick up", "": "Not set",
};

let controls: ControlsView | null = null;
let listening: { target: string; btn: HTMLButtonElement } | null = null;
let poll = 0;

function setError(msg: string | null) {
  const el = $("settings-error");
  el.hidden = !msg;
  el.textContent = msg ?? "";
}

function showTab(tab: string) {
  document.querySelectorAll<HTMLButtonElement>(".stab").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
  document.querySelectorAll<HTMLElement>(".pane").forEach((p) => (p.hidden = p.dataset.pane !== tab));
}

// ---------- graphics ----------

function renderGraphics(v: GraphicsView) {

  const s = v.settings;
  $<HTMLInputElement>("g-fullscreen").checked = s.fullscreen;
  $<HTMLInputElement>("g-fps").checked = s.showFps;
  $<HTMLInputElement>("g-stretch").checked = s.stretch;
  $<HTMLSelectElement>("g-vsync").value = String(s.vsync);
  $<HTMLSelectElement>("g-up").value = String(s.upscaleFilter);
  $<HTMLSelectElement>("g-down").value = String(s.downscaleFilter);
  $("g-packs").innerHTML = v.packs.length
    ? v.packs.map((p) => `<div class="pack-title">${esc(p.name)}</div><div class="grid">${p.categories
        .map((c) => `<label>${esc(c.name)}<select data-pack="${esc(p.id)}" data-cat="${esc(c.name)}">${c.options
          .map((o) => `<option${o === c.selected ? " selected" : ""}>${esc(o)}</option>`).join("")}</select></label>`)
        .join("")}</div>`).join("")
    : `<p class="hint">Resolution and quality options appear after the first update. Press Play once.</p>`;
}

function readGraphics(): Graphics {
  const presets: Graphics["presets"] = {};
  document.querySelectorAll<HTMLSelectElement>("#g-packs select").forEach((sel) => {
    (presets[sel.dataset.pack!] ??= {})[sel.dataset.cat!] = sel.value;
  });
  return {
    fullscreen: $<HTMLInputElement>("g-fullscreen").checked,
    showFps: $<HTMLInputElement>("g-fps").checked,
    stretch: $<HTMLInputElement>("g-stretch").checked,
    vsync: Number($<HTMLSelectElement>("g-vsync").value),
    upscaleFilter: Number($<HTMLSelectElement>("g-up").value),
    downscaleFilter: Number($<HTMLSelectElement>("g-down").value),
    presets,
  };
}

// Changing aspect ratio changes which resolutions exist: re-resolve on every preset change.
async function onPresetChange() {
  try {
    renderGraphics(await invoke<GraphicsView>("set_graphics", { settings: readGraphics() }));
  } catch (e) { setError(String(e)); }
}

// ---------- controls ----------

function renderControls(v: ControlsView) {
  controls = v;
  $<HTMLInputElement>("c-motion").checked = v.settings.motion;
  $<HTMLInputElement>("c-sens").value = String(v.settings.aimSensitivity);
  showSensitivity();
  $<HTMLInputElement>("c-invert-y").checked = v.settings.invertY;
  $<HTMLInputElement>("c-invert-x").checked = v.settings.invertX;
  $<HTMLInputElement>("c-rumble").value = String(v.settings.rumble);
  $<HTMLInputElement>("c-deadzone").value = String(v.settings.deadzone);
  $("c-binds").innerHTML = v.bindings
    .map(([target, source]) => `<div class="bind"><span>${esc(target)}</span><button type="button" data-target="${esc(target)}" class="${
      source !== DEFAULT_LAYOUT[target] ? "changed" : ""}">${esc(LABELS[source] ?? source)}</button></div>`)
    .join("");
}

function showSensitivity() {
  const v = Number($<HTMLInputElement>("c-sens").value);
  $("c-sens-out").textContent = v > 0 ? `+${v}` : String(v);
}

function currentBindings(): Record<string, string> {
  return Object.fromEntries(controls!.bindings);
}

function setBinding(target: string, source: string) {
  const b = currentBindings();
  b[target] = source;
  controls!.bindings = controls!.bindings.map(([t]) => [t, b[t]]);
  controls!.settings.remap = Object.fromEntries(Object.entries(b).filter(([t, s]) => DEFAULT_LAYOUT[t] !== s));
  renderControls(controls!);
}

function readControls(): Controls {
  return {
    motion: $<HTMLInputElement>("c-motion").checked,
    aimSensitivity: Number($<HTMLInputElement>("c-sens").value),
    invertY: $<HTMLInputElement>("c-invert-y").checked,
    invertX: $<HTMLInputElement>("c-invert-x").checked,
    rumble: Number($<HTMLInputElement>("c-rumble").value),
    deadzone: Number($<HTMLInputElement>("c-deadzone").value),
    remap: controls?.settings.remap ?? {},
  };
}

let baseline: { buttons: boolean[]; axes: number[] } | null = null;

function pressed(pad: Gamepad) {
  return { buttons: pad.buttons.map((b) => b.pressed || b.value > 0.6), axes: [...pad.axes] };
}

function tick() {
  const pads = [...navigator.getGamepads()].filter((p): p is Gamepad => !!p);
  $("c-pads").innerHTML = pads.length
    ? pads.map((p, i) => `<span class="pad ok">${i === 0 ? "Player 1: " : ""}${esc(p.id.replace(/\(.*?\)/g, "").trim() || "Controller")}</span>`).join("")
    : `<span class="pad">No controller detected yet. Press a button on it</span>`;
  if (listening && pads[0]) {
    const now = pressed(pads[0]);
    if (!baseline) baseline = now;
    let found: string | null = null;
    now.buttons.forEach((on, i) => { if (on && !baseline!.buttons[i] && BUTTONS[i]) found ??= BUTTONS[i]; });
    now.axes.forEach((v, i) => {
      if (AXES[i] && Math.abs(v) > 0.7 && Math.abs(baseline!.axes[i] ?? 0) < 0.3) found ??= AXES[i] + (v > 0 ? "+" : "-");
    });
    if (found) {
      listening.btn.classList.remove("listening");
      setBinding(listening.target, found);
      listening = null;
      baseline = null;
    }
  }
  poll = requestAnimationFrame(tick);
}

function onBindClick(e: Event) {
  const btn = (e.target as HTMLElement).closest<HTMLButtonElement>("button[data-target]");
  if (!btn) return;
  listening?.btn.classList.remove("listening");
  listening = { target: btn.dataset.target!, btn };
  baseline = null;
  btn.classList.add("listening");
  btn.textContent = "Press…";
}

// ---------- dialog ----------

export async function openSettings() {
  setError(null);
  try {
    const [g, c] = await Promise.all([invoke<GraphicsView>("get_graphics"), invoke<ControlsView>("get_controls")]);
    renderGraphics(g);
    renderControls(c);
  } catch (e) {
    setError(String(e));
  }
  showTab("graphics");
  $<HTMLDialogElement>("settings").showModal();
  poll = requestAnimationFrame(tick);
}

function close() {
  cancelAnimationFrame(poll);
  listening = null;
  $<HTMLDialogElement>("settings").close();
}

async function save() {
  try {
    await invoke("set_graphics", { settings: readGraphics() });
    await invoke("set_controls", { settings: readControls() });
    close();
  } catch (e) {
    setError(String(e));
  }
}

// Mirrors DEFAULT_MAP in controls.rs, for marking changed bindings and "Reset".
const DEFAULT_LAYOUT: Record<string, string> = {
  A: "east", B: "south", X: "north", Y: "west", L: "lb", R: "rb", ZL: "lt", ZR: "rt", "+": "start", "-": "select",
  Up: "dup", Down: "ddown", Left: "dleft", Right: "dright", "L stick press": "l3", "R stick press": "r3",
  "L stick up": "ly-", "L stick down": "ly+", "L stick left": "lx-", "L stick right": "lx+",
  "R stick up": "ry-", "R stick down": "ry+", "R stick left": "rx-", "R stick right": "rx+",
  "Show GamePad screen": "touchpad", Home: "guide",
};

export function initSettings() {
  $("settings-btn").addEventListener("click", openSettings);
  $("c-sens").addEventListener("input", showSensitivity);
  $("settings-cancel").addEventListener("click", close);
  $("settings-save").addEventListener("click", save);
  $<HTMLDialogElement>("settings").addEventListener("close", () => cancelAnimationFrame(poll));
  document.querySelectorAll<HTMLButtonElement>(".stab").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab!)));
  $("g-packs").addEventListener("change", onPresetChange);
  $("c-binds").addEventListener("click", onBindClick);
  $("c-reset").addEventListener("click", () => {
    if (!controls) return;
    controls.settings.remap = {};
    controls.bindings = controls.bindings.map(([t]) => [t, DEFAULT_LAYOUT[t] ?? ""]);
    renderControls(controls);
  });
}
