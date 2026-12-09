// The launcher's backend as one typed object: setup, account, loadout, settings and playing.
import type { ArmoryModelRequest, CommandName, Commands, EventName, Events } from "./commands";
import { toSplatoonError } from "./errors";
import type {
  ArmoryView, ControlSettings, ControlsView, GraphicsSettings, GraphicsView, LauncherUpdate, Loadout, LoadoutView,
  ProgressEvent, Status,
} from "./generated";
import { Store, type Readable } from "./store";
import { type Transport, type Unlisten, tauriTransport } from "./transport";

type ArgsOf<C extends CommandName> = Commands[C]["args"];
type ResultOf<C extends CommandName> = Commands[C]["result"];

/** File types the pickers accept. */
export const GAME_FILES = { name: "Wii U game", extensions: ["wua", "wud", "wux", "rpx", "wuhb"] };
export const UPDATE_FILES = { name: "Wii U update", extensions: ["wua", "tmd", "app", "xml", "rpx"] };

export interface SplatoonClient {
  /** Latest launcher status; null until the first refresh. Every command that changes it updates it. */
  readonly status: Readable<Status | null>;
  /** Progress of the current download, copy or launch; null when idle. */
  readonly progress: Readable<ProgressEvent | null>;

  /** Re-check the network, files and installed content. */
  refresh(): Promise<Status>;

  game: {
    /** Open a file picker for the player's game dump. Resolves to null if they cancel. */
    choose(): Promise<Status | null>;
    setPath(path: string): Promise<Status>;
  };

  /** The 2.12.1 game update that online play needs. */
  update: {
    /** Open a file picker and install the chosen update (copies about 1 GB). Null if cancelled. */
    choose(): Promise<Status | null>;
    install(path: string): Promise<Status>;
  };

  account: {
    signIn(credentials: { username: string; password: string }): Promise<Status>;
    signUp(details: { username: string; email: string; miiName: string; password: string; inviteCode?: string | null }): Promise<Status>;
    playAsGuest(): Promise<Status>;
    signOut(): Promise<Status>;
    /** Use files dumped from a real Wii U instead of a network account. */
    importWiiU(files: { otp: string; seeprom: string; account: string }): Promise<Status>;
    /** Pick otp.bin, seeprom.bin and account.dat one after another, then import them. Null if cancelled. */
    chooseWiiU(): Promise<Status | null>;
  };

  loadout: {
    get(): Promise<LoadoutView>;
    set(loadout: Loadout): Promise<void>;
  };

  /** Pictures of weapons, gear and abilities, read from the player's own dump. */
  armory: {
    /** The armory now. The first call starts reading the dump in the background (state
     *  "extracting"); an `armory` event follows when it's done. */
    get(): Promise<ArmoryView>;
    /** A glTF binary (.glb) URL for one item, converted from the dump on first request
     *  (a few ms to a quarter second) and cached after. Rejects if the item has no model. */
    model(request: ArmoryModelRequest): Promise<string>;
  };

  graphics: {
    get(): Promise<GraphicsView>;
    set(settings: GraphicsSettings): Promise<GraphicsView>;
  };

  controls: {
    get(): Promise<ControlsView>;
    set(settings: ControlSettings): Promise<ControlsView>;
  };

  /** Install anything pending, then start the game. Resolves once it's running. */
  play(): Promise<void>;

  /** Updates of the launcher app itself. */
  launcher: {
    checkUpdate(): Promise<LauncherUpdate | null>;
    /** Download and install, then restart into the new version. */
    installUpdate(): Promise<void>;
  };

  /** Listen to a backend event. Returns a function that stops listening. */
  on<E extends EventName>(event: E, handler: (payload: Events[E]) => void): Unlisten;

  /** Call any command directly (escape hatch; prefer the methods above). */
  call<C extends CommandName>(command: C, ...args: ArgsOf<C> extends void ? [] : [ArgsOf<C>]): Promise<ResultOf<C>>;

  /** Stop listening to backend events. */
  dispose(): void;
}

export function createClient(transport: Transport = tauriTransport()): SplatoonClient {
  const status = new Store<Status | null>(null);
  const progress = new Store<ProgressEvent | null>(null);
  const cleanups: Promise<Unlisten>[] = [];

  async function call<C extends CommandName>(command: C, ...rest: unknown[]): Promise<ResultOf<C>> {
    try {
      return await transport.invoke<ResultOf<C>>(command, rest[0] as Record<string, unknown> | undefined);
    } catch (e) {
      throw toSplatoonError(e, command);
    }
  }

  /** Run a command that returns the new status, and publish it. */
  async function withStatus<C extends CommandName>(command: C, ...rest: unknown[]): Promise<Status> {
    const s = (await call(command, ...rest)) as Status;
    status.set(s);
    return s;
  }

  /** Run a long command, clearing its progress afterwards. */
  async function tracked<T>(run: () => Promise<T>): Promise<T> {
    try {
      return await run();
    } finally {
      progress.set(null);
    }
  }

  function on<E extends EventName>(event: E, handler: (payload: Events[E]) => void): Unlisten {
    const pending = transport.listen<Events[E]>(event, handler);
    cleanups.push(pending);
    return () => void pending.then((stop) => stop());
  }

  on("progress", (p) => progress.set(p));
  on("game-exited", () => void refresh().catch(() => {}));

  const refresh = () => withStatus("refresh");

  const client: SplatoonClient = {
    status,
    progress,
    refresh,

    game: {
      async choose() {
        const path = await transport.pickFile({ title: "Choose your Splatoon dump", filters: [GAME_FILES] });
        return path ? client.game.setPath(path) : null;
      },
      setPath: (path) => withStatus("set_game_path", { path }),
    },

    update: {
      async choose() {
        const path = await transport.pickFile({ title: "Choose your Splatoon 2.12.1 update", filters: [UPDATE_FILES] });
        return path ? client.update.install(path) : null;
      },
      install: (path) => tracked(() => withStatus("set_update_path", { path })),
    },

    account: {
      signIn: (c) => withStatus("sign_in", c),
      signUp: (d) => withStatus("sign_up", d),
      playAsGuest: () => withStatus("play_as_guest"),
      signOut: () => withStatus("sign_out"),
      importWiiU: (files) => withStatus("import_online_files", files),
      async chooseWiiU() {
        const pick = (name: string, ext: string) =>
          transport.pickFile({ title: `Choose ${name}`, filters: [{ name, extensions: [ext] }] });
        const otp = await pick("otp.bin", "bin");
        if (!otp) return null;
        const seeprom = await pick("seeprom.bin", "bin");
        if (!seeprom) return null;
        const account = await pick("account.dat", "dat");
        if (!account) return null;
        return client.account.importWiiU({ otp, seeprom, account });
      },
    },

    loadout: {
      get: () => call("get_loadout"),
      set: async (loadout) => void (await call("set_loadout", { loadout })),
    },

    armory: {
      get: () => call("get_armory"),
      model: (request) => call("get_armory_model", request),
    },

    graphics: {
      get: () => call("get_graphics"),
      set: (settings) => call("set_graphics", { settings }),
    },

    controls: {
      get: () => call("get_controls"),
      set: (settings) => call("set_controls", { settings }),
    },

    play: () =>
      tracked(async () => {
        try {
          await call("play");
        } finally {
          await refresh().catch(() => {});
        }
      }),

    launcher: {
      checkUpdate: () => call("check_launcher_update").catch(() => null),
      installUpdate: async () => void (await call("install_launcher_update")),
    },

    on,
    call: call as SplatoonClient["call"],
    dispose() {
      for (const c of cleanups.splice(0)) void c.then((stop) => stop());
    },
  };
  return client;
}

let defaultClient: SplatoonClient | null = null;

/** The app-wide client (Tauri unless `setDefaultClient` was called, e.g. with the mock). */
export function getClient(): SplatoonClient {
  return (defaultClient ??= createClient());
}

export function setDefaultClient(client: SplatoonClient) {
  defaultClient?.dispose();
  defaultClient = client;
}
