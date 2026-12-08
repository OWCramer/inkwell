// React hooks for the launcher. Wrap the app in <SplatoonProvider> only to swap the client
// (e.g. for the mock); without it the hooks use the app-wide Tauri client.
import {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, useSyncExternalStore,
  type ReactNode,
} from "react";
import { getClient, type SplatoonClient } from "../client";
import type { EventName, Events } from "../commands";
import {
  playState, progressFraction, setupSteps, findWeapon, findGear, type GearSlot, type PlayState, type SetupStep,
} from "../derive";
import { SplatoonError } from "../errors";
import type {
  Catalog, ControlSettings, ControlsView, GearPick, GraphicsSettings, GraphicsView, LauncherUpdate, Loadout,
  LoadoutView, ProgressEvent, Status,
} from "../generated";
import type { Readable } from "../store";

const SplatoonContext = createContext<SplatoonClient | null>(null);

export function SplatoonProvider({ client, children }: { client: SplatoonClient; children: ReactNode }) {
  return <SplatoonContext.Provider value={client}>{children}</SplatoonContext.Provider>;
}

/** The client: the provider's, or the app-wide one. */
export function useSplatoon(): SplatoonClient {
  return useContext(SplatoonContext) ?? getClient();
}

export function useReadable<T>(r: Readable<T>): T {
  return useSyncExternalStore(r.subscribe, r.get, r.get);
}

// ---------- actions ----------

export interface Action<A extends unknown[], R> {
  /** Runs the action. Never throws: failures land in `error`. Resolves to undefined on failure. */
  run: (...args: A) => Promise<R | undefined>;
  pending: boolean;
  error: SplatoonError | null;
  clearError: () => void;
}

/** Wrap an async call with pending and error state. */
export function useAction<A extends unknown[], R>(fn: (...args: A) => Promise<R>): Action<A, R> {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<SplatoonError | null>(null);
  const fnRef = useRef(fn);
  fnRef.current = fn;
  const run = useCallback(async (...args: A) => {
    setPending(true);
    setError(null);
    try {
      return await fnRef.current(...args);
    } catch (e) {
      setError(e instanceof SplatoonError ? e : new SplatoonError(String(e), "unknown"));
      return undefined;
    } finally {
      setPending(false);
    }
  }, []);
  return { run, pending, error, clearError: useCallback(() => setError(null), []) };
}

/** Listen to a backend event while the component is mounted. */
export function useBackendEvent<E extends EventName>(event: E, handler: (payload: Events[E]) => void) {
  const client = useSplatoon();
  const ref = useRef(handler);
  ref.current = handler;
  useEffect(() => client.on(event, (p) => ref.current(p)), [client, event]);
}

// ---------- status ----------

export interface UseStatus {
  /** Null until the first refresh finishes. */
  status: Status | null;
  refresh: () => Promise<Status | undefined>;
  refreshing: boolean;
  error: SplatoonError | null;
}

/** The launcher status. Loads it on first use; stays current as commands change it. */
export function useStatus(): UseStatus {
  const client = useSplatoon();
  const status = useReadable(client.status);
  const action = useAction(() => client.refresh());
  const { run } = action;
  useEffect(() => {
    if (client.status.get() === null) void run();
  }, [client, run]);
  return { status, refresh: run, refreshing: action.pending, error: action.error };
}

export interface UseProgress {
  progress: ProgressEvent | null;
  /** 0..1, or null for an indeterminate bar. */
  fraction: number | null;
  active: boolean;
}

export function useProgress(): UseProgress {
  const progress = useReadable(useSplatoon().progress);
  return { progress, fraction: progressFraction(progress), active: progress !== null };
}

// ---------- setup and play ----------

export interface UseSetup {
  /** Null until the status has loaded. */
  steps: SetupStep[] | null;
  chooseGame: Action<[], Status | null>;
  chooseUpdate: Action<[], Status | null>;
}

export function useSetup(): UseSetup {
  const client = useSplatoon();
  const { status } = useStatus();
  return {
    steps: useMemo(() => (status ? setupSteps(status) : null), [status]),
    chooseGame: useAction(() => client.game.choose()),
    chooseUpdate: useAction(() => client.update.choose()),
  };
}

export interface UsePlay extends PlayState {
  play: () => Promise<void>;
  pending: boolean;
  running: boolean;
  error: SplatoonError | null;
  clearError: () => void;
}

export function usePlay(): UsePlay {
  const client = useSplatoon();
  const { status } = useStatus();
  const action = useAction(() => client.play());
  const state = playState(status, { pending: action.pending });
  return {
    ...state,
    play: async () => void (await action.run()),
    pending: action.pending,
    running: !!status?.running,
    error: action.error,
    clearError: action.clearError,
  };
}

// ---------- account ----------

export function useAccount() {
  const client = useSplatoon();
  const { status } = useStatus();
  return {
    /** Null when not signed in (a Wii U account or nothing). */
    account: status?.account ?? null,
    canSignIn: !!status?.canSignIn,
    signIn: useAction((c: { username: string; password: string }) => client.account.signIn(c)),
    signUp: useAction((d: { username: string; email: string; miiName: string; password: string; inviteCode?: string | null }) =>
      client.account.signUp(d),
    ),
    playAsGuest: useAction(() => client.account.playAsGuest()),
    signOut: useAction(() => client.account.signOut()),
    importWiiU: useAction(() => client.account.chooseWiiU()),
  };
}

// ---------- data loaded on demand ----------

function useResource<T>(load: () => Promise<T>) {
  const [data, setData] = useState<T | null>(null);
  const action = useAction(load);
  const { run } = action;
  const reload = useCallback(async () => {
    const v = await run();
    if (v !== undefined) setData(v);
    return v;
  }, [run]);
  useEffect(() => void reload(), [reload]);
  return { data, setData, reload, loading: action.pending, error: action.error };
}

export interface UseLoadout {
  /** Null while loading. */
  view: LoadoutView | null;
  loadout: Loadout | null;
  /** Null until the network's catalog has been fetched once. */
  catalog: Catalog | null;
  subAbilities: string[];
  /** Change part of the loadout. Shows immediately; saved in the background (rolled back on failure). */
  update: (patch: Partial<Loadout>) => void;
  setWeapon: (id: number) => void;
  setGear: (slot: GearSlot, pick: Partial<GearPick>) => void;
  setSub: (slot: GearSlot, index: 0 | 1 | 2, ability: number) => void;
  saving: boolean;
  error: SplatoonError | null;
  reload: () => Promise<unknown>;
  /** Lookups into the catalog for the current picks. */
  weapon: Catalog["weapons"][number] | undefined;
  gear: (slot: GearSlot) => Catalog["gear"]["head"][number] | undefined;
}

export function useLoadout(): UseLoadout {
  const client = useSplatoon();
  const { data: view, setData, reload, error: loadError } = useResource(() => client.loadout.get());
  const save = useAction((l: Loadout) => client.loadout.set(l));
  const viewRef = useRef(view);
  viewRef.current = view;

  const update = useCallback(
    (patch: Partial<Loadout>) => {
      const before = viewRef.current;
      if (!before) return;
      const next = { ...before.loadout, ...patch };
      setData({ ...before, loadout: next });
      void save.run(next).then((ok) => {
        if (ok === undefined && viewRef.current?.loadout === next) setData(before);
      });
    },
    [save.run, setData],
  );

  const loadout = view?.loadout ?? null;
  const catalog = view?.catalog ?? null;
  return {
    view,
    loadout,
    catalog,
    subAbilities: view?.subAbilities ?? [],
    update,
    setWeapon: (id) => update({ weapon: id }),
    setGear: (slot, pick) => loadout && update({ [slot]: { ...loadout[slot], ...pick } }),
    setSub: (slot, index, ability) => {
      if (!loadout) return;
      const subs = [...loadout[slot].subs] as [number, number, number];
      subs[index] = ability;
      update({ [slot]: { ...loadout[slot], subs } });
    },
    saving: save.pending,
    error: save.error ?? loadError,
    reload,
    weapon: catalog && loadout ? findWeapon(catalog, loadout.weapon) : undefined,
    gear: (slot) => (catalog && loadout ? findGear(catalog, slot, loadout[slot].id) : undefined),
  };
}

export function useGraphics() {
  const client = useSplatoon();
  const { data: view, setData, reload, loading, error } = useResource<GraphicsView>(() => client.graphics.get());
  const save = useAction(async (settings: GraphicsSettings) => {
    const v = await client.graphics.set(settings);
    setData(v);
    return v;
  });
  return { view, settings: view?.settings ?? null, save, reload, loading, error };
}

export function useControls() {
  const client = useSplatoon();
  const { data: view, setData, reload, loading, error } = useResource<ControlsView>(() => client.controls.get());
  const save = useAction(async (settings: ControlSettings) => {
    const v = await client.controls.set(settings);
    setData(v);
    return v;
  });
  return { view, settings: view?.settings ?? null, save, reload, loading, error };
}

export interface UseLauncherUpdate {
  /** Null when up to date (or the check hasn't finished). */
  available: LauncherUpdate | null;
  install: Action<[], void>;
}

export function useLauncherUpdate(): UseLauncherUpdate {
  const client = useSplatoon();
  const { data } = useResource(() => client.launcher.checkUpdate());
  return { available: data ?? null, install: useAction(() => client.launcher.installUpdate()) };
}
