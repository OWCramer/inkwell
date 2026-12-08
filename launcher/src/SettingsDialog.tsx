// Settings: graphics (runtime display options + graphic pack presets) and controls.
import { useEffect, useRef, useState } from "react";
import { useControls, useGraphics, useSplatoon } from "@inkwell/splatoon/react";
import { SplatoonError, type ControlSettings, type GraphicsSettings, type GraphicsView } from "@inkwell/splatoon";
import { Badge, Button, Dialog, Select, Slider, Tabs, Toggle, cx } from "./inkwell/react";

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

// Mirrors DEFAULT_MAP in controls.rs, for marking changed bindings and "Reset".
const DEFAULT_LAYOUT: Record<string, string> = {
  A: "east", B: "south", X: "north", Y: "west", L: "lb", R: "rb", ZL: "lt", ZR: "rt", "+": "start", "-": "select",
  Up: "dup", Down: "ddown", Left: "dleft", Right: "dright", "L stick press": "l3", "R stick press": "r3",
  "L stick up": "ly-", "L stick down": "ly+", "L stick left": "lx-", "L stick right": "lx+",
  "R stick up": "ry-", "R stick down": "ry+", "R stick left": "rx-", "R stick right": "rx+",
  "Show GamePad screen": "touchpad", Home: "guide",
};

const FILTERS = ["Bilinear", "Bicubic", "Bicubic (sharp)", "Nearest neighbour"];

type Tab = "graphics" | "controls";

export function SettingsDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  return (
    <Dialog open={open} onClose={onClose} className="w-[min(640px,calc(100vw-32px))]">
      <SettingsBody onClose={onClose} />
    </Dialog>
  );
}

function SettingsBody({ onClose }: { onClose: () => void }) {
  const client = useSplatoon();
  const graphics = useGraphics();
  const controls = useControls();
  const [tab, setTab] = useState<Tab>("graphics");
  const [g, setG] = useState<GraphicsSettings | null>(null);
  const [packs, setPacks] = useState<GraphicsView["packs"]>([]);
  const [c, setC] = useState<ControlSettings | null>(null);
  const [bindings, setBindings] = useState<[string, string][]>([]);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  // Take the loaded values as the starting draft.
  useEffect(() => {
    if (graphics.view && !g) {
      setG(graphics.view.settings);
      setPacks(graphics.view.packs);
    }
  }, [graphics.view, g]);
  useEffect(() => {
    if (controls.view && !c) {
      setC(controls.view.settings);
      setBindings(controls.view.bindings);
    }
  }, [controls.view, c]);

  const loadError = graphics.error ?? controls.error;

  // Changing aspect ratio changes which resolutions exist: re-resolve on every preset change.
  const setPreset = async (pack: string, category: string, value: string) => {
    if (!g) return;
    const next = { ...g, presets: { ...g.presets, [pack]: { ...g.presets[pack], [category]: value } } };
    setG(next);
    try {
      setError(null);
      const v = await client.graphics.set(next);
      setG(v.settings);
      setPacks(v.packs);
    } catch (e) {
      setError(e instanceof SplatoonError ? e.message : String(e));
    }
  };

  const setBinding = (target: string, source: string) => {
    if (!c) return;
    const next = bindings.map(([t, s]): [string, string] => [t, t === target ? source : s]);
    setBindings(next);
    setC({ ...c, remap: Object.fromEntries(next.filter(([t, s]) => DEFAULT_LAYOUT[t] !== s)) });
  };

  const resetLayout = () => {
    if (!c) return;
    setBindings(bindings.map(([t]) => [t, DEFAULT_LAYOUT[t] ?? ""]));
    setC({ ...c, remap: {} });
  };

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      if (g) await client.graphics.set(g);
      if (c) await client.controls.set(c);
      onClose();
    } catch (e) {
      setError(e instanceof SplatoonError ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const pads = useGamepads();

  return (
    <div className="grid gap-4">
      <Tabs<Tab>
        className="flex w-full [&>*]:flex-1"
        label="Settings"
        value={tab}
        onChange={setTab}
        items={[{ value: "graphics", label: "Graphics" }, { value: "controls", label: "Controls" }]}
      />

      {tab === "graphics" ? (
        g ? (
          <section className="grid gap-4">
            <div className="grid grid-cols-2 gap-x-4 gap-y-3">
              <Toggle label="Fullscreen" checked={g.fullscreen} onChange={(e) => setG({ ...g, fullscreen: e.target.checked })} />
              <Toggle label="Show FPS" checked={g.showFps} onChange={(e) => setG({ ...g, showFps: e.target.checked })} />
              <Toggle label="Stretch to fill the screen" checked={g.stretch} onChange={(e) => setG({ ...g, stretch: e.target.checked })} />
              <span />
              <Select label="VSync" value={g.vsync} onChange={(e) => setG({ ...g, vsync: Number(e.target.value) })}>
                <option value={0}>Off</option>
                <option value={1}>On</option>
                <option value={2}>Triple buffering</option>
              </Select>
              <span />
              <Select label="Upscaling filter" value={g.upscaleFilter} onChange={(e) => setG({ ...g, upscaleFilter: Number(e.target.value) })}>
                {FILTERS.map((f, i) => <option key={i} value={i}>{f}</option>)}
              </Select>
              <Select label="Downscaling filter" value={g.downscaleFilter} onChange={(e) => setG({ ...g, downscaleFilter: Number(e.target.value) })}>
                {FILTERS.map((f, i) => <option key={i} value={i}>{f}</option>)}
              </Select>
            </div>
            {packs.length ? (
              packs.map((p) => (
                <div key={p.id}>
                  <h3 className="ik-panel-label">{p.name}</h3>
                  <div className="grid grid-cols-2 gap-x-4 gap-y-3">
                    {p.categories.map((cat) => (
                      <Select key={cat.name} label={cat.name} value={cat.selected} onChange={(e) => void setPreset(p.id, cat.name, e.target.value)}>
                        {cat.options.map((o) => <option key={o}>{o}</option>)}
                      </Select>
                    ))}
                  </div>
                </div>
              ))
            ) : (
              <p className="text-xs text-ink-muted">Resolution and quality options appear after the first update. Press Play once.</p>
            )}
          </section>
        ) : (
          <p className="text-ink-muted">{loadError ? "" : "Loading…"}</p>
        )
      ) : c ? (
        <section className="grid gap-4">
          <p className="text-xs text-ink-muted">
            Plug in any controller. It plays as a Wii U GamePad, laid out like a Switch controller.
            Click an input, then press a button or move a stick to change it.
          </p>
          <div className="flex flex-wrap gap-1.5">
            {pads.length ? (
              pads.map((name, i) => <Badge key={i} tone="ok">{i === 0 ? "Player 1: " : ""}{name}</Badge>)
            ) : (
              <Badge dot={false}>No controller detected yet. Press a button on it</Badge>
            )}
          </div>
          <div className="grid grid-cols-2 gap-x-4 gap-y-3">
            <Toggle className="col-span-2" label="Gyro aiming (off: the right stick aims in every direction)"
              checked={c.motion} onChange={(e) => setC({ ...c, motion: e.target.checked })} />
            <Slider label="Aim sensitivity" min={-5} max={5} step={0.5} value={c.aimSensitivity}
              valueText={c.aimSensitivity > 0 ? `+${c.aimSensitivity}` : String(c.aimSensitivity)}
              onChange={(e) => setC({ ...c, aimSensitivity: Number(e.target.value) })} />
            <div className="grid content-end gap-2">
              <Toggle label="Invert up/down" checked={c.invertY} onChange={(e) => setC({ ...c, invertY: e.target.checked })} />
              <Toggle label="Invert left/right" checked={c.invertX} onChange={(e) => setC({ ...c, invertX: e.target.checked })} />
            </div>
            <Slider label="Rumble" min={0} max={1} step={0.05} value={c.rumble} valueText={`${Math.round(c.rumble * 100)}%`}
              onChange={(e) => setC({ ...c, rumble: Number(e.target.value) })} />
            <Slider label="Stick deadzone" min={0} max={0.5} step={0.01} value={c.deadzone} valueText={c.deadzone.toFixed(2)}
              onChange={(e) => setC({ ...c, deadzone: Number(e.target.value) })} />
          </div>
          <Bindings bindings={bindings} onBind={setBinding} />
          <Button variant="link" className="justify-self-start" onClick={resetLayout}>Reset to default layout</Button>
        </section>
      ) : (
        <p className="text-ink-muted">{loadError ? "" : "Loading…"}</p>
      )}

      {error ?? loadError ? <p className="selectable text-[13px] text-err">{error ?? loadError?.message}</p> : null}
      <div className="ik-dialog-actions mt-0">
        <span className="flex-1" />
        <Button variant="ghost" size="sm" onClick={onClose}>Cancel</Button>
        <Button size="sm" onClick={() => void save()} disabled={saving || (!g && !c)}>Save</Button>
      </div>
    </div>
  );
}

/** Names of the connected controllers, kept current while mounted. */
function useGamepads(): string[] {
  const [names, setNames] = useState<string[]>([]);
  useEffect(() => {
    let frame = 0;
    let last = "";
    const tick = () => {
      const now = [...navigator.getGamepads()]
        .filter((p): p is Gamepad => !!p)
        .map((p) => p.id.replace(/\(.*?\)/g, "").trim() || "Controller");
      const key = now.join("\n");
      if (key !== last) {
        last = key;
        setNames(now);
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, []);
  return names;
}

type Snapshot = { buttons: boolean[]; axes: number[] };
const snapshot = (pad: Gamepad): Snapshot => ({ buttons: pad.buttons.map((b) => b.pressed || b.value > 0.6), axes: [...pad.axes] });

/** The GamePad inputs and what each is bound to. Click one, then press a button or move a stick. */
function Bindings({ bindings, onBind }: { bindings: [string, string][]; onBind: (target: string, source: string) => void }) {
  const [listening, setListening] = useState<string | null>(null);
  const onBindRef = useRef(onBind);
  onBindRef.current = onBind;

  useEffect(() => {
    if (!listening) return;
    let frame = 0;
    let baseline: Snapshot | null = null;
    const tick = () => {
      const pad = [...navigator.getGamepads()].find((p): p is Gamepad => !!p);
      if (pad) {
        const now = snapshot(pad);
        const base = (baseline ??= now);
        let found: string | null = null;
        now.buttons.forEach((on, i) => {
          if (on && !base.buttons[i] && BUTTONS[i]) found ??= BUTTONS[i];
        });
        now.axes.forEach((v, i) => {
          if (AXES[i] && Math.abs(v) > 0.7 && Math.abs(base.axes[i] ?? 0) < 0.3) found ??= AXES[i] + (v > 0 ? "+" : "-");
        });
        if (found) {
          onBindRef.current(listening, found);
          setListening(null);
          return;
        }
      }
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [listening]);

  return (
    <div className="grid grid-cols-2 gap-x-4 gap-y-1">
      {bindings.map(([target, source]) => {
        const on = listening === target;
        const changed = source !== DEFAULT_LAYOUT[target];
        return (
          <div key={target} className="flex items-center justify-between py-0.5 text-[13px]">
            <span>{target}</span>
            <button
              type="button"
              onClick={() => setListening(target)}
              className={cx(
                "min-w-[120px] rounded-sm border-2 bg-surface-sunken px-2 py-1 text-xs",
                on ? "border-lime text-lime-text" : "border-line hover:border-violet-text",
                !on && changed && "text-violet-text",
              )}
            >
              {on ? "Press…" : LABELS[source] ?? source}
            </button>
          </div>
        );
      })}
    </div>
  );
}
