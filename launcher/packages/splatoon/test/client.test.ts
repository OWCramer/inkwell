import { describe, expect, it } from "vitest";
import { GEAR_SLOTS, SplatoonError, abilityPicture, gearPicture, playState, setupSteps, weaponPictures } from "../src";
import { createMockClient, placeholderPicture } from "../src/mock";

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

describe("armory", () => {
  it("is unavailable until a dump is chosen", async () => {
    const client = createMockClient({ ...fast, scenario: "fresh" });
    const a = await client.armory.get();
    expect(a.state).toBe("unavailable");
    expect(a.message).toMatch(/game dump/);
  });

  it("extracts in the background, then has a picture for every catalog item", async () => {
    const client = createMockClient({ ...fast, armoryTakes: 5 });
    expect((await client.armory.get()).state).toBe("extracting");
    await new Promise<void>((done) => client.on("armory", () => done()));
    const a = await client.armory.get();
    expect(a.state).toBe("ready");
    const { catalog, subAbilities } = await client.loadout.get();
    for (const w of catalog!.weapons) {
      expect(weaponPictures(a, w.id).main).toMatch(/^data:image\/svg\+xml/);
      expect(weaponPictures(a, w.id).sub).toBeTruthy();
      expect(weaponPictures(a, w.id).special).toBeTruthy();
    }
    for (const slot of GEAR_SLOTS) {
      for (const g of catalog!.gear[slot]) {
        expect(gearPicture(a, slot, g.id)).toBeTruthy();
        expect(abilityPicture(a, g.ability)).toBeTruthy();
      }
    }
    for (const name of subAbilities) expect(abilityPicture(a, name)).toBeTruthy();
    expect(weaponPictures(a, 999_999)).toEqual({ main: null, sub: null, special: null });
  });

  it("draws its own placeholder art", () => {
    const svg = decodeURIComponent(placeholderPicture("weapon", "Splattershot Jr.").split(",")[1]);
    expect(svg).toContain(">SJ</text>");
    expect(svg.startsWith("<svg")).toBe(true);
  });
});
