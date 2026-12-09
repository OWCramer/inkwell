// Every backend command and event, with its arguments and result.
import type {
  ArmoryView, ControlSettings, ControlsView, GraphicsSettings, GraphicsView, LauncherUpdate, Loadout, LoadoutView,
  ProgressEvent, Status,
} from "./generated";

export interface Commands {
  refresh: { args: void; result: Status };
  set_game_path: { args: { path: string }; result: Status };
  set_update_path: { args: { path: string }; result: Status };
  import_online_files: { args: { otp: string; seeprom: string; account: string }; result: Status };
  sign_in: { args: { username: string; password: string }; result: Status };
  sign_up: { args: { username: string; email: string; miiName: string; password: string; inviteCode?: string | null }; result: Status };
  play_as_guest: { args: void; result: Status };
  sign_out: { args: void; result: Status };
  get_graphics: { args: void; result: GraphicsView };
  set_graphics: { args: { settings: GraphicsSettings }; result: GraphicsView };
  get_controls: { args: void; result: ControlsView };
  set_controls: { args: { settings: ControlSettings }; result: ControlsView };
  get_loadout: { args: void; result: LoadoutView };
  set_loadout: { args: { loadout: Loadout }; result: null };
  get_armory: { args: void; result: ArmoryView };
  get_armory_model: { args: ArmoryModelRequest; result: string };
  play: { args: void; result: null };
  check_launcher_update: { args: void; result: LauncherUpdate | null };
  install_launcher_update: { args: void; result: null };
}

export type CommandName = keyof Commands;

export interface Events {
  /** Download / install / launch progress. `total` is null when the size is unknown. */
  progress: ProgressEvent;
  /** The game closed; the payload is its exit code when known. */
  "game-exited": number | null;
  /** The armory's pictures finished extracting (or failed): fetch it again. */
  armory: null;
}

export type EventName = keyof Events;

/** What a 3D model is of. Gear kinds match the loadout's slots. */
export type ArmoryItemKind = "head" | "clothes" | "shoes" | "weapon" | "sub" | "special";

export interface ArmoryModelRequest {
  kind: ArmoryItemKind;
  /** The catalog's `key` (e.g. "CAP000", "Shot_Normal00") or its numeric id as a string. */
  key: string;
  /** 0 girl, 1 boy: picks the gendered variant of gear that has one. */
  gender: number;
  /** True: posed to fit on the character model (`armory.character`), to add to the same scene.
   *  False: the item on its own. */
  onCharacter: boolean;
}
