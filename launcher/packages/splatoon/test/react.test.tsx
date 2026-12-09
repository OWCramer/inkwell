// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { SplatoonProvider, useArmory, useArmoryModels, useLoadout, usePlay, useSetup } from "../src/react";
import type { ArmoryModelRequest } from "../src";
import { createMockClient } from "../src/mock";

const fast = { latency: 0, slowness: 0, gameRunsFor: 10_000 };

function PlayButton() {
  const { play, canPlay, label, reason } = usePlay();
  return <button disabled={!canPlay} title={reason ?? ""} onClick={play}>{label}</button>;
}

function Steps() {
  const { steps } = useSetup();
  return <ul>{steps?.map((s) => <li key={s.id}>{s.title}: {s.done ? "done" : s.detail}</li>)}</ul>;
}

function WeaponName() {
  const { weapon, setWeapon } = useLoadout();
  return <button onClick={() => setWeapon(1010)}>{weapon?.name ?? "…"}</button>;
}

function WeaponPicture() {
  const { state, weapon } = useArmory();
  const src = weapon(1040).main;
  return <p>{state}{src ? <img alt="Splattershot" src={src} /> : null}</p>;
}

afterEach(cleanup);

describe("react hooks", () => {
  it("shows setup steps and enables Play once ready", async () => {
    const client = createMockClient({ ...fast, scenario: "needsUpdate" });
    render(<SplatoonProvider client={client}><Steps /><PlayButton /></SplatoonProvider>);
    await screen.findByText(/Game update: Online play needs/);
    expect(screen.getByRole("button", { name: /Play/ })).toHaveProperty("disabled", true);
    await act(() => client.update.install("/x/code/app.xml"));
    await waitFor(() => expect(screen.getByRole("button", { name: /Play/ })).toHaveProperty("disabled", false));
    await act(async () => screen.getByRole("button", { name: /Play/ }).click());
    await screen.findByText("Playing");
  });

  it("updates the loadout immediately", async () => {
    const client = createMockClient(fast);
    render(<SplatoonProvider client={client}><WeaponName /></SplatoonProvider>);
    const btn = await screen.findByText("Splattershot");
    await act(async () => btn.click());
    expect(screen.getByRole("button").textContent).toBe("Splattershot Jr.");
    expect((await client.loadout.get()).loadout.weapon).toBe(1010);
    // Still there once the save has finished (it used to roll back on success).
    await act(() => new Promise((r) => setTimeout(r, 30)));
    expect(screen.getByRole("button").textContent).toBe("Splattershot Jr.");
  });

  it("fetches 3D models, with null for items that have none", async () => {
    const client = createMockClient({ ...fast, models: "http://models.test" });
    function Models() {
      const { urls, loading } = useArmoryModels(REQUESTS);
      return <p>{loading ? "loading" : urls.map(String).join(" ")}</p>;
    }
    render(<SplatoonProvider client={client}><Models /></SplatoonProvider>);
    await screen.findByText("http://models.test/models/on-boy/head_CAP000.glb http://models.test/models/weapon/Shot_Normal00.glb");
    const bare = createMockClient(fast);
    await expect(bare.armory.model(REQUESTS[0]!)).rejects.toThrow(/no 3D models/);
  });

  it("shows armory pictures once extraction finishes", async () => {
    const client = createMockClient({ ...fast, armoryTakes: 10 });
    render(<SplatoonProvider client={client}><WeaponPicture /></SplatoonProvider>);
    await screen.findByText("extracting");
    const img = await screen.findByAltText("Splattershot");
    expect(img.getAttribute("src")).toMatch(/^data:image\/svg\+xml/);
  });
});

const REQUESTS: ArmoryModelRequest[] = [
  { kind: "head", key: "CAP000", gender: 1, onCharacter: true },
  { kind: "weapon", key: "Shot_Normal00", gender: 0, onCharacter: false },
];
