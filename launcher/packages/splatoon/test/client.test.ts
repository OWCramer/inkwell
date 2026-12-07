import { describe, expect, it } from "vitest";
import { SplatoonError, playState, setupSteps } from "../src";
import { createMockClient } from "../src/mock";

const fast = { latency: 0, slowness: 0, gameRunsFor: 20 };

describe("client against the mock", () => {
  it("loads status and publishes it", async () => {
    const client = createMockClient({ ...fast, scenario: "fresh" });
    expect(client.status.get()).toBeNull();
    let seen = 0;
    client.status.subscribe(() => seen++);
    const s = await client.refresh();
    expect(client.status.get()).toBe(s);
    expect(seen).toBe(1);
    expect(playState(s).reason).toBe("Choose your game dump first");
  });

  it("walks through setup to a playable state", async () => {
    const client = createMockClient({ ...fast, scenario: "fresh" });
    await client.game.choose();
    expect(setupSteps(client.status.get()!).find((x) => x.id === "game")!.done).toBe(true);
    expect(playState(client.status.get()).reason).toMatch(/2\.12\.1/);
    const progress: (number | null)[] = [];
    client.progress.subscribe(() => progress.push(client.progress.get()?.done ?? null));
    await client.update.choose();
    expect(progress.length).toBeGreaterThan(1);
    expect(client.progress.get()).toBeNull();
    expect(playState(client.status.get()).canPlay).toBe(true);
  });

  it("plays, then refreshes when the game exits", async () => {
    const client = createMockClient({ ...fast, scenario: "needsUpdate" });
    await client.update.install("/x/code/app.xml");
    await client.play();
    expect(client.status.get()!.running).toBe(true);
    expect(client.status.get()!.account?.guest).toBe(true);
    await new Promise((r) => setTimeout(r, 60));
    expect(client.status.get()!.running).toBe(false);
  });

  it("turns refusals into SplatoonError", async () => {
    const client = createMockClient({ ...fast, failures: { sign_in: "Wrong password" } });
    const err = await client.account.signIn({ username: "a", password: "b" }).catch((e) => e);
    expect(err).toBeInstanceOf(SplatoonError);
    expect(err.message).toBe("Wrong password");
    expect(err.command).toBe("sign_in");
  });

  it("returns null when a picker is cancelled", async () => {
    const client = createMockClient({ ...fast, scenario: "fresh", pickFile: () => null });
    expect(await client.game.choose()).toBeNull();
    expect(await client.account.chooseWiiU()).toBeNull();
  });
});
