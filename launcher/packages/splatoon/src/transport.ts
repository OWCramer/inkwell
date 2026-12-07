// How the client reaches the launcher's backend. In the app this is Tauri; in a plain
// browser it is the mock (see "@inkwell/splatoon/mock").

export type Unlisten = () => void;

export type FileFilter = { name: string; extensions: string[] };

export interface PickFileOptions {
  title: string;
  filters?: FileFilter[];
}

export interface Transport {
  invoke<T>(command: string, args?: Record<string, unknown>): Promise<T>;
  listen<T>(event: string, handler: (payload: T) => void): Promise<Unlisten>;
  /** Native "open file" dialog. Resolves to the chosen path, or null if cancelled. */
  pickFile(options: PickFileOptions): Promise<string | null>;
}

/** The real backend, through Tauri. Imported lazily so the mock runs in any browser. */
export function tauriTransport(): Transport {
  return {
    async invoke<T>(command: string, args?: Record<string, unknown>) {
      const { invoke } = await import("@tauri-apps/api/core");
      return invoke<T>(command, args);
    },
    async listen<T>(event: string, handler: (payload: T) => void) {
      const { listen } = await import("@tauri-apps/api/event");
      return listen<T>(event, (e) => handler(e.payload));
    },
    async pickFile({ title, filters }: PickFileOptions) {
      const { open } = await import("@tauri-apps/plugin-dialog");
      const picked = await open({ title, multiple: false, directory: false, filters });
      return typeof picked === "string" ? picked : null;
    },
  };
}

/** True inside the Tauri app (false in a plain browser, e.g. while designing against the mock). */
export function isTauri(): boolean {
  return typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;
}
