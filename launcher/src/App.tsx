// The launcher's one screen: header, loadout and news, setup steps, and the Play bar.
import { useState } from "react";
import {
  useAccount, useLauncherUpdate, useLoadout, usePlay, useProgress, useSetup, useStatus,
} from "@inkwell/splatoon/react";
import type { SetupStep as Step, Status } from "@inkwell/splatoon";
import { Badge, Button, InkMeter, Panel, SetupStep } from "./inkwell/react";
import { AuthDialog } from "./AuthDialog";
import { SettingsDialog } from "./SettingsDialog";
import { Loadout } from "./Loadout";

const mb = (n: number) => `${(n / 1048576).toFixed(0)} MB`;

export function App() {
  const { status, error: statusError } = useStatus();
  const { steps, chooseGame, chooseUpdate } = useSetup();
  const account = useAccount();
  const play = usePlay();
  const loadout = useLoadout();
  const [authOpen, setAuthOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);

  // One error line, like before: whichever action failed last shows here.
  const error =
    play.error ?? chooseUpdate.error ?? chooseGame.error ?? account.signOut.error ?? account.importWiiU.error ??
    loadout.error ?? statusError;

  const onStep = (step: Step) => {
    switch (step.action) {
      case "chooseGame": return void chooseGame.run();
      case "chooseUpdate": return void chooseUpdate.run();
      case "signOut": return void account.signOut.run();
      case "signIn": return setAuthOpen(true);
      case "importWiiU": return void account.importWiiU.run();
    }
  };

  const copying = chooseUpdate.pending;
  const canPlay = play.canPlay && !copying;

  return (
    <div className="grid h-full grid-rows-[auto_auto_1fr_auto]">
      <Header status={status} onSettings={() => setSettingsOpen(true)} />
      <LauncherUpdateBar />

      <main className="grid min-h-0 grid-cols-[1fr_340px] gap-4 px-6 pt-2 pb-4">
        <Panel className="min-h-0 overflow-auto">
          <h2 className="ik-panel-label">Loadout</h2>
          <Loadout state={loadout} />
          <h2 className="ik-panel-label mt-6">News</h2>
          <News status={status} />
          <h2 className="ik-panel-label mt-6">Installed content</h2>
          <Packs status={status} />
        </Panel>

        <Panel label="Setup" className="min-h-0 overflow-auto">
          {steps ? (
            steps.map((step) => (
              <SetupStep
                key={step.id}
                title={step.title}
                detail={step.id === "update" && copying ? "Copying the update… this can take a minute" : step.detail}
                done={step.done}
                action={
                  step.action && step.actionLabel ? (
                    <Button variant="ghost" size="sm" className="shrink-0" onClick={() => onStep(step)}
                      disabled={step.action === "chooseUpdate" && copying}>
                      {step.actionLabel}
                    </Button>
                  ) : null
                }
              />
            ))
          ) : (
            <p className="text-ink-muted">Loading…</p>
          )}
          {error ? <p className="selectable mt-3 text-[13px] text-err">{error.message}</p> : null}
        </Panel>
      </main>

      <footer className="flex items-center gap-5 px-6 pt-4 pb-6">
        <ProgressBar />
        <Button variant="lime" size="big" drip className="min-w-[200px]" disabled={!canPlay}
          title={play.reason ?? undefined} onClick={() => void play.play()}>
          {play.label}
        </Button>
      </footer>

      <AuthDialog open={authOpen} onClose={() => setAuthOpen(false)} hideGuest={!!status?.account?.guest}
        onImportWiiU={() => void account.importWiiU.run()} />
      <SettingsDialog open={settingsOpen} onClose={() => setSettingsOpen(false)} />
    </div>
  );
}

function Header({ status, onSettings }: { status: Status | null; onSettings: () => void }) {
  const online = status?.online;
  const title = status && !online
    ? `Can't reach ${status.manifestUrl}${status.serverError ? `\n${status.serverError}` : ""}`
    : undefined;
  return (
    <header className="ik-glow flex items-center justify-between px-6 py-[18px]">
      <div className="flex items-center gap-3">
        <span className="size-[30px] rounded-splat bg-linear-135 from-lime to-violet" aria-hidden="true" />
        <span className="font-display text-[22px] leading-none tracking-[-0.01em]">{status?.networkName ?? "Inkwell"}</span>
      </div>
      <div className="flex items-center gap-2.5">
        {status === null ? (
          <Badge>Connecting…</Badge>
        ) : (
          <Badge tone={online ? "ok" : "warn"} title={title}>{online ? "Online" : "Offline"}</Badge>
        )}
        <Button variant="ghost" size="sm" onClick={onSettings}>Settings</Button>
      </div>
    </header>
  );
}

function LauncherUpdateBar() {
  const { available, install } = useLauncherUpdate();
  if (!available) return null;
  return (
    <div className="mx-6 mb-3 flex items-center justify-between gap-3 rounded-md border-2 border-violet bg-surface-sunken px-3.5 py-2.5 text-[13px]">
      <span>
        Inkwell {available.version} is available (you have {available.current}).
        {install.error ? <span className="selectable ml-2 text-err">{install.error.message}</span> : null}
      </span>
      <Button size="sm" disabled={install.pending} onClick={() => void install.run()}>
        {install.pending ? "Updating…" : "Update and restart"}
      </Button>
    </div>
  );
}

function News({ status }: { status: Status | null }) {
  if (!status?.news.length) return <p className="text-ink-muted">Nothing yet.</p>;
  return (
    <div>
      {status.news.map((n, i) => (
        <article key={i} className="border-b border-surface-sunken py-2.5 last:border-b-0">
          <div className="text-xs text-ink-muted">{n.date}</div>
          <h3 className="mt-0.5 mb-1 text-[15px] font-semibold">{n.title}</h3>
          <p className="leading-[1.45]">{n.body}</p>
        </article>
      ))}
    </div>
  );
}

function Packs({ status }: { status: Status | null }) {
  if (!status) return null;
  if (!status.packs.length) return <p className="text-ink-muted">No custom content on this network yet.</p>;
  return (
    <ul>
      {status.packs.map((p) => (
        <li key={p.id} className="border-b border-surface-sunken py-2 last:border-b-0">
          <div className="flex justify-between gap-3">
            <span className="font-semibold">{p.name}</span>
            <span className="text-xs text-ink-muted">{p.version}{p.installed ? "" : " · update"}</span>
          </div>
          <div className="text-ink-muted">{p.description}</div>
        </li>
      ))}
    </ul>
  );
}

function ProgressBar() {
  const { progress, fraction, active } = useProgress();
  const label = progress
    ? progress.total ? `${progress.label} · ${mb(progress.done)} / ${mb(progress.total)}` : progress.label
    : "";
  return (
    <div className="flex-1">
      <div className="h-[18px] text-xs text-ink-muted">{label}</div>
      <InkMeter value={active ? fraction : 0} tone="violet" />
    </div>
  );
}
