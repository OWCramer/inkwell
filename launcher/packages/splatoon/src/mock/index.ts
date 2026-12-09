// A pretend backend for building screens in a plain browser (`vite dev`, Storybook, tests).
//
//   import { createMockClient } from "@inkwell/splatoon/mock";
//   const client = createMockClient({ scenario: "needsUpdate" });
//   <SplatoonProvider client={client}><App /></SplatoonProvider>
//
// It behaves like the real one: commands take a moment, Play streams progress events and the
// "game" closes again after a while, and any command can be made to fail.
import { createClient, type SplatoonClient } from "../client";
import type { CommandName, Commands } from "../commands";
import { GAMEPAD_INPUTS, SUB_ABILITIES } from "../generated";
import type {
  ControlSettings, GraphicsSettings, GraphicsView, Loadout, ProgressEvent, Status,
} from "../generated";
import type { PickFileOptions, Transport } from "../transport";
import { SAMPLE_CATALOG } from "./catalog";
import { emptyArmory, mockArmory, placeholderPicture } from "./armory";

export { SAMPLE_CATALOG, mockArmory, placeholderPicture };

export type MockScenario =
  /** First run: nothing chosen yet. */
  | "fresh"
  /** Game chosen, but not the 2.12.1 update. */
  | "needsUpdate"
  /** Everything set up, playing as a guest. */
  | "ready"
  /** Set up and signed in to a network account. */
  | "signedIn"
  /** The network can't be reached. */
  | "offline";

export interface MockOptions {
  scenario?: MockScenario;
  /** Delay before each command answers, in ms. Default 250. */
  latency?: number;
  /** Multiplies how long downloads and copies take. Default 1; 0 makes them instant. */
  slowness?: number;
  /** How long the pretend game stays open, in ms. Default 8000. */
  gameRunsFor?: number;
  /** Make commands fail with this message, e.g. { sign_in: "Wrong password" }. */
  failures?: Partial<Record<CommandName, string>>;
  /** What the file pickers "choose". Return null to act as if the player cancelled. */
  pickFile?: (options: PickFileOptions) => string | null;
  /** The armory's pictures: "extracting" (default) reads them for `armoryTakes` ms after the first
   *  request, then sends the `armory` event; "ready" has them at once; "unavailable" never does. */
  armory?: "ready" | "extracting" | "unavailable";
  /** How long the pretend extraction takes, in ms. Default 1500. */
  armoryTakes?: number;
  /** Where to load 3D models from, laid out like the launcher's armory cache
   *  (`character/girl.glb`, `models/on-girl/head_CAP000.glb`, ...). The mock has no models of its
   *  own: point this at a folder you converted from your own dump, served locally, to work on the
   *  3D preview in a browser. Unset, the character is null and `armory.model` rejects. */
  models?: string;
}

const NEWS = [
  { title: "Welcome to Inkwell", body: "Pick your loadout, press Play, and you're in.", date: "2026-12-01" },
  { title: "Turf War all weekend", body: "Every stage, every hour.", date: "2026-11-28" },
];

const DEFAULT_LOADOUT: Loadout = {
  weapon: 1040,
  head: { id: 1, subs: [6, 4, 0] },
  clothes: { id: 2, subs: [2, 5, 9] },
  shoes: { id: 1, subs: [6, 6, 11] },
  gender: 0,
  skin: 2,
  eyes: 1,
};

function initialStatus(scenario: MockScenario): Status {
  const ready = scenario === "ready" || scenario === "signedIn" || scenario === "offline";
  return {
    networkName: scenario === "offline" ? null : "Inkwell",
    manifestUrl: "https://updates.inkwell.example/manifest.json",
    online: scenario !== "offline",
    serverError: scenario === "offline" ? "connection refused" : null,
    gamePath: scenario === "fresh" ? null : "C:/Games/Splatoon/code/Gambit.rpx",
    gameUpdate: ready ? { titleId: 0x0005000e10176900, version: 288 } : null,
    needsUpdate: !ready,
    onlineFiles: { otp: ready, seeprom: ready, account: ready, systemCerts: false },
    account:
      scenario === "signedIn"
        ? { username: "inkling42", miiName: "Inky", pid: 1000001, guest: false }
        : ready
          ? { username: "guest-7f3a", miiName: "Guest", pid: 1000002, guest: true }
          : null,
    canSignIn: true,
    runtimeReady: ready,
    updatesPending: ready ? [] : ["Game runtime 2.6", "Inkwell Core 0.1.0"],
    packs: [
      { id: "core", name: "Inkwell Core", version: "0.1.0", description: "Base pack for the network.", installed: ready },
      { id: "graphics", name: "Graphics", version: "1.2.0", description: "Resolution and aspect ratio.", installed: ready },
    ],
    news: NEWS,
    running: false,
    busy: false,
  };
}

// The backend's default layout (DEFAULT_MAP in controls.rs): GamePad input -> controller input.
const DEFAULT_LAYOUT: Record<string, string> = {
  A: "east", B: "south", X: "north", Y: "west", L: "lb", R: "rb", ZL: "lt", ZR: "rt", "+": "start", "-": "select",
  Up: "dup", Down: "ddown", Left: "dleft", Right: "dright", "L stick press": "l3", "R stick press": "r3",
  "L stick up": "ly-", "L stick down": "ly+", "L stick left": "lx-", "L stick right": "lx+",
  "R stick up": "ry-", "R stick down": "ry+", "R stick left": "rx-", "R stick right": "rx+",
  "Show GamePad screen": "touchpad", Home: "guide",
};

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

export function createMockTransport(options: MockOptions = {}): Transport {
  const { latency = 250, slowness = 1, gameRunsFor = 8000, failures = {} } = options;
  let status = initialStatus(options.scenario ?? "ready");
  let loadout = DEFAULT_LOADOUT;
  let graphics: GraphicsSettings = {
    fullscreen: true, vsync: 1, upscaleFilter: 2, downscaleFilter: 0, stretch: false, showFps: false,
    presets: { graphics: { Resolution: "1920x1080", "Aspect ratio": "16:9" } },
  };
  let controls: ControlSettings = { motion: false, aimSensitivity: 0, invertY: false, invertX: false, rumble: 0.5, deadzone: 0.15, remap: {} };
  const listeners = new Map<string, Set<(p: unknown) => void>>();
  // With `models`, the character and (if the folder has palette.json, as the launcher's cache
  // does) the game's skin and eye colours come from that folder.
  let palette: Promise<{ skinTones: string[] | null; eyeColors: string[] | null }> | null = null;
  const withModels = async (view: ReturnType<typeof mockArmory>) => {
    if (!options.models) return view;
    palette ??= fetch(`${options.models}/palette.json`)
      .then((r) => (r.ok ? r.json() : { skinTones: null, eyeColors: null }))
      .catch(() => ({ skinTones: null, eyeColors: null }));
    const { skinTones, eyeColors } = await palette;
    return {
      ...view, skinTones: skinTones ?? null, eyeColors: eyeColors ?? null,
      character: { girl: `${options.models}/character/girl.glb`, boy: `${options.models}/character/boy.glb` },
    };
  };
  let armory: "ready" | "extracting" | "unavailable" | "idle" = options.armory === "extracting" || !options.armory ? "idle" : options.armory;

  const emit = (event: string, payload: unknown) => listeners.get(event)?.forEach((h) => h(payload));
  const set = (patch: Partial<Status>) => (status = { ...status, ...patch });
  const progress = async (label: string, total: number | null, ms: number) => {
    const steps = 20;
    for (let i = 0; i <= steps; i++) {
      emit("progress", { label, done: total ? Math.round((total * i) / steps) : 0, total } satisfies ProgressEvent);
      await sleep((ms * slowness) / steps);
    }
  };

  const graphicsView = (): GraphicsView => ({
    settings: graphics,
    packs: [
      {
        id: "graphics",
        name: "Graphics",
        categories: [
          { name: "Resolution", options: ["1280x720", "1920x1080", "2560x1440", "3840x2160"], selected: graphics.presets.graphics?.Resolution ?? "1920x1080" },
          { name: "Aspect ratio", options: ["16:9", "21:9", "32:9"], selected: graphics.presets.graphics?.["Aspect ratio"] ?? "16:9" },
        ],
      },
    ],
  });

  const handlers: { [C in CommandName]: (args: Commands[C]["args"]) => Promise<Commands[C]["result"]> | Commands[C]["result"] } = {
    refresh: () => status,
    set_game_path: ({ path }) => set({ gamePath: path }),
    async set_update_path() {
      set({ busy: true });
      await progress("Copying the game update", 1_300_000_000, 2500);
      return set({ busy: false, gameUpdate: { titleId: 0x0005000e10176900, version: 288 }, needsUpdate: false });
    },
    import_online_files: () => set({ onlineFiles: { ...status.onlineFiles, otp: true, seeprom: true, account: true }, account: null }),
    sign_in: ({ username }) =>
      set({ account: { username, miiName: username.slice(0, 10), pid: 1000003, guest: false }, onlineFiles: { ...status.onlineFiles, otp: true, seeprom: true, account: true } }),
    sign_up: ({ username, miiName }) =>
      set({ account: { username, miiName, pid: 1000004, guest: false }, onlineFiles: { ...status.onlineFiles, otp: true, seeprom: true, account: true } }),
    play_as_guest: () =>
      set({ account: { username: "guest-7f3a", miiName: "Guest", pid: 1000002, guest: true }, onlineFiles: { ...status.onlineFiles, otp: true, seeprom: true, account: true } }),
    sign_out: () => set({ account: null, onlineFiles: { ...status.onlineFiles, account: false } }),
    get_graphics: () => graphicsView(),
    set_graphics: ({ settings }) => ((graphics = settings), graphicsView()),
    get_controls: () => ({ settings: controls, bindings: GAMEPAD_INPUTS.map((b) => [b, controls.remap[b] ?? DEFAULT_LAYOUT[b] ?? ""] as [string, string]) }),
    set_controls: ({ settings }) => ((controls = settings), handlers.get_controls()),
    get_loadout: () => ({ loadout, catalog: SAMPLE_CATALOG, subAbilities: [...SUB_ABILITIES] }),
    set_loadout: ({ loadout: l }) => ((loadout = l), null),
    async get_armory() {
      if (!status.gamePath) return emptyArmory("unavailable", "Choose your game dump to see your gear.");
      if (armory === "unavailable") return emptyArmory("unavailable", "Couldn't read pictures from your game files.");
      if (armory === "ready") return withModels(mockArmory(SAMPLE_CATALOG));
      if (armory === "idle") {
        armory = "extracting";
        setTimeout(() => {
          armory = "ready";
          emit("armory", null);
        }, options.armoryTakes ?? 1500);
      }
      return emptyArmory("extracting");
    },
    get_armory_model({ kind, key, gender, onCharacter }) {
      if (!options.models) throw "the mock has no 3D models";
      const body = gender === 1 ? "boy" : "girl";
      return `${options.models}/models/${onCharacter ? `on-${body}/${kind}_${key}` : `${kind}/${key}`}.glb`;
    },
    async play() {
      if (status.running) throw "the game is already running";
      if (!status.gamePath) throw "choose your game dump first";
      if (status.needsUpdate) throw "online play needs the game's last update (2.12.1): choose your update dump first";
      set({ busy: true });
      if (!status.account) set({ account: { username: "guest-7f3a", miiName: "Guest", pid: 1000002, guest: true } });
      if (status.updatesPending.length) {
        await progress("Downloading game runtime", 48_000_000, 3000);
        await progress("Updating Inkwell Core", 2_000_000, 800);
        set({ updatesPending: [], runtimeReady: true, packs: status.packs.map((p) => ({ ...p, installed: true })) });
      }
      await progress("Connecting to the network", null, 600);
      await progress("Starting", null, 400);
      set({ busy: false, running: true });
      setTimeout(() => {
        set({ running: false });
        emit("game-exited", 0);
      }, gameRunsFor);
      return null;
    },
    check_launcher_update: () => ({ version: "0.2.0", current: "0.1.9", notes: "A brand new look." }),
    install_launcher_update: async () => {
      await sleep(1500);
      return null;
    },
  };

  return {
    async invoke<T>(command: string, args?: Record<string, unknown>) {
      await sleep(latency);
      const failure = failures[command as CommandName];
      if (failure) throw failure;
      const handler = handlers[command as CommandName] as ((a: unknown) => unknown) | undefined;
      if (!handler) throw `unknown command ${command}`;
      return (await handler(args)) as T;
    },
    async listen<T>(event: string, handler: (payload: T) => void) {
      const bucket = listeners.get(event) ?? new Set();
      listeners.set(event, bucket);
      const h = handler as (p: unknown) => void;
      bucket.add(h);
      return () => void bucket.delete(h);
    },
    async pickFile(o) {
      await sleep(latency);
      if (options.pickFile) return options.pickFile(o);
      return o.filters?.[0]?.extensions.includes("tmd") ? "C:/Games/Splatoon Update/code/app.xml" : "C:/Games/Splatoon/code/Gambit.rpx";
    },
  };
}

/** A client backed by the mock. */
export function createMockClient(options: MockOptions = {}): SplatoonClient {
  return createClient(createMockTransport(options));
}
