/** A command the backend refused. `message` is written for players and can be shown as-is. */
export class SplatoonError extends Error {
  constructor(
    message: string,
    /** The backend command that failed. */
    readonly command: string,
  ) {
    super(message);
    this.name = "SplatoonError";
  }
}

export function toSplatoonError(e: unknown, command: string): SplatoonError {
  if (e instanceof SplatoonError) return e;
  return new SplatoonError(e instanceof Error ? e.message : String(e), command);
}
