// What the UI shows, worked out from the status, so every screen agrees.
import type { ArmoryView, Catalog, Gear, ProgressEvent, Status, Weapon } from "./generated";

export type SetupStepId = "game" | "update" | "account" | "content";

export interface SetupStep {
  id: SetupStepId;
  title: string;
  /** One line under the title: what's there, or what's missing. */
  detail: string;
  done: boolean;
  /** What the step's button does, when it has one. */
  action: "chooseGame" | "chooseUpdate" | "signIn" | "signOut" | "importWiiU" | null;
  actionLabel: string | null;
}

export function setupSteps(s: Status): SetupStep[] {
  const fileName = (p: string) => p.split(/[\\/]/).pop() ?? p;
  const files = s.onlineFiles;
  const hasAccount = files.otp && files.seeprom && files.account;
  const signedIn = !!s.account && !s.account.guest;

  let accountDetail: string;
  let accountLabel: string;
  if (hasAccount && !files.systemCerts) {
    accountDetail =
      (s.account ? `${s.account.guest ? "Guest account" : s.account.username} ready, but ` : "") +
      "online play still needs Wii U system files (not yet supported without a Wii U)";
    accountLabel = signedIn ? "Sign out" : "Sign in";
  } else if (s.account?.guest && hasAccount) {
    accountDetail = "Playing as a guest. Sign in to keep your name and friends";
    accountLabel = "Sign in";
  } else if (signedIn && hasAccount) {
    accountDetail = `Signed in as ${s.account!.username}`;
    accountLabel = "Sign out";
  } else if (hasAccount) {
    accountDetail = "Using your Wii U account";
    accountLabel = s.canSignIn ? "Switch" : "Change";
  } else {
    accountDetail = s.canSignIn ? "Sign in, or just press Play to play as a guest" : "Import your Wii U account files";
    accountLabel = s.canSignIn ? "Sign in" : "Import…";
  }

  const upToDate = s.updatesPending.length === 0 && s.networkName !== null;
  let host = s.manifestUrl;
  try {
    host = new URL(s.manifestUrl).host;
  } catch {
    // keep the raw URL
  }
  return [
    {
      id: "game",
      title: "Your game",
      detail: s.gamePath ? fileName(s.gamePath) : "Choose your own Splatoon dump",
      done: !!s.gamePath,
      action: "chooseGame",
      actionLabel: "Choose…",
    },
    {
      id: "update",
      title: "Game update",
      detail: !s.needsUpdate
        ? `Version 2.12.1 (v${s.gameUpdate!.version}) installed`
        : s.gameUpdate
          ? `You have v${s.gameUpdate.version}; online play needs 2.12.1. Choose that update`
          : "Online play needs the 2.12.1 update. Choose your update dump",
      done: !s.needsUpdate,
      action: "chooseUpdate",
      actionLabel: "Choose…",
    },
    {
      id: "account",
      title: "Account",
      detail: accountDetail,
      done: hasAccount && files.systemCerts,
      action: signedIn ? "signOut" : s.canSignIn ? "signIn" : "importWiiU",
      actionLabel: accountLabel,
    },
    {
      id: "content",
      title: "Updates",
      detail: !s.online
        ? `Can't reach ${host}${s.serverError ? `: ${s.serverError}` : ""}`
        : upToDate
          ? "Everything is up to date"
          : `Will install: ${s.updatesPending.join(", ")}`,
      done: upToDate,
      action: null,
      actionLabel: null,
    },
  ];
}

export interface PlayState {
  canPlay: boolean;
  /** Button text: "Play", "Update & Play" or "Playing". */
  label: string;
  /** Why Play is disabled, when it is. */
  reason: string | null;
}

export function playState(s: Status | null, opts: { pending?: boolean } = {}): PlayState {
  if (!s) return { canPlay: false, label: "Play", reason: "Loading…" };
  const label = s.running ? "Playing" : s.updatesPending.length ? "Update & Play" : "Play";
  const reason = s.running
    ? "The game is running"
    : opts.pending || s.busy
      ? "Working…"
      : !s.gamePath
        ? "Choose your game dump first"
        : s.needsUpdate
          ? "Choose the 2.12.1 game update first"
          : s.networkName === null
            ? "Can't reach the network"
            : null;
  return { canPlay: reason === null, label, reason };
}

/** 0..1 for a progress bar, or null when the size is unknown (show an indeterminate bar). */
export function progressFraction(p: ProgressEvent | null): number | null {
  if (!p || !p.total) return null;
  return Math.min(1, p.done / p.total);
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  const units = ["KB", "MB", "GB"];
  let v = n / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(v < 10 ? 1 : 0)} ${units[i]}`;
}

export type GearSlot = "head" | "clothes" | "shoes";
export const GEAR_SLOTS: readonly GearSlot[] = ["head", "clothes", "shoes"];

export const findWeapon = (c: Catalog, id: number): Weapon | undefined => c.weapons.find((w) => w.id === id);
export const findGear = (c: Catalog, slot: GearSlot, id: number): Gear | undefined => c.gear[slot].find((g) => g.id === id);

// ---------- armory ----------

/** Picture URLs for one weapon set (main weapon, sub, special); null where there is none. */
export interface WeaponPictures {
  main: string | null;
  sub: string | null;
  special: string | null;
}

const NO_WEAPON: WeaponPictures = { main: null, sub: null, special: null };

/** The armory's picture for a weapon set id. */
export const weaponPictures = (a: ArmoryView | null, id: number): WeaponPictures => a?.weapons[id] ?? NO_WEAPON;
/** The armory's picture for a gear item. */
export const gearPicture = (a: ArmoryView | null, slot: GearSlot, id: number): string | null => a?.gear[slot][id] ?? null;
/** The armory's picture for an ability, by its English name (as in the catalog and SUB_ABILITIES). */
export const abilityPicture = (a: ArmoryView | null, name: string): string | null => a?.abilities[name] ?? null;
