// @vitest-environment jsdom
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { SplatoonProvider, useLoadout, usePlay, useSetup } from "../src/react";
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
  });
});
