// @inkwell/splatoon: the Inkwell launcher's backend as a typed client.
//   import { getClient } from "@inkwell/splatoon";            // plain TypeScript
//   import { useStatus, usePlay } from "@inkwell/splatoon/react"; // React
//   import { createMockClient } from "@inkwell/splatoon/mock";   // design in a browser
export * from "./generated";
export type { ArmoryItemKind, ArmoryModelRequest, Commands, CommandName, Events, EventName } from "./commands";
export { createClient, getClient, setDefaultClient, GAME_FILES, UPDATE_FILES, type SplatoonClient } from "./client";
export { SplatoonError } from "./errors";
export { Store, type Readable } from "./store";
export { tauriTransport, isTauri, type Transport, type PickFileOptions, type FileFilter, type Unlisten } from "./transport";
export * from "./derive";
