import { invoke } from "@tauri-apps/api/core";
import { listen } from "@tauri-apps/api/event";
import { open } from "@tauri-apps/plugin-dialog";
import { initSettings } from "./settings";
import { renderLoadout } from "./loadout";

type Status = {
  networkName: string | null;
  manifestUrl: string;
  online: boolean;
  serverError: string | null;
  gamePath: string | null;
  gameUpdate: { titleId: number; version: number } | null;
  needsUpdate: boolean;
  onlineFiles: { otp: boolean; seeprom: boolean; account: boolean; systemCerts: boolean };
  account: { username: string; miiName: string; pid: number; guest: boolean } | null;
  canSignIn: boolean;
  runtimeReady: boolean;
  updatesPending: string[];
  packs: { id: string; name: string; version: string; description: string; installed: boolean }[];
  news: { title: string; body: string; date: string }[];
  running: boolean;
  busy: boolean;
};

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;

let status: Status | null = null;
let working = false;

function setError(msg: string | null) {
  const el = $("error");
  el.hidden = !msg;
  el.textContent = msg ?? "";
}

function setStep(id: string, done: boolean) {
  $(id).classList.toggle("done", done);
}

function esc(s: string) {
  const d = document.createElement("div");
  d.textContent = s;
  return d.innerHTML;
}

function render(s: Status) {
  status = s;
  $("network-name").textContent = s.networkName ?? "Inkwell";
  const conn = $("conn");
  conn.textContent = s.online ? "Online" : "Offline";
  conn.className = "pill " + (s.online ? "ok" : "warn");
  conn.title = s.online ? "" : `Can't reach ${s.manifestUrl}${s.serverError ? `\n${s.serverError}` : ""}`;

  const hasGame = !!s.gamePath;
  setStep("step-game", hasGame);
  $("game-sub").textContent = hasGame ? fileName(s.gamePath!) : "Choose your own Splatoon dump";

  setStep("step-update", !s.needsUpdate);
  $("update-sub").textContent = !s.needsUpdate
    ? `Version 2.12.1 (v${s.gameUpdate!.version}) installed`
    : s.gameUpdate
      ? `You have v${s.gameUpdate.version}; online play needs 2.12.1. Choose that update`
      : "Online play needs the 2.12.1 update. Choose your update dump";

  const of = s.onlineFiles;
  const onlineReady = of.otp && of.seeprom && of.account;
  setStep("step-online", onlineReady && of.systemCerts);
  const accountBtn = $<HTMLButtonElement>("account-btn");
  if (onlineReady && !of.systemCerts) {
    $("online-sub").textContent =
      (s.account ? `${s.account.guest ? "Guest account" : s.account.username} ready, but ` : "") +
      "online play still needs Wii U system files (not yet supported without a Wii U)";
    accountBtn.textContent = s.account && !s.account.guest ? "Sign out" : "Sign in";
  } else if (s.account?.guest && onlineReady) {
    $("online-sub").textContent = "Playing as a guest. Sign in to keep your name and friends";
    accountBtn.textContent = "Sign in";
  } else if (s.account && onlineReady) {
    $("online-sub").textContent = `Signed in as ${s.account.username}`;
    accountBtn.textContent = "Sign out";
  } else if (onlineReady) {
    $("online-sub").textContent = "Using your Wii U account";
    accountBtn.textContent = s.canSignIn ? "Switch" : "Change";
  } else {
    $("online-sub").textContent = s.canSignIn
      ? "Sign in, or just press Play to play as a guest"
      : "Import your Wii U account files";
    accountBtn.textContent = s.canSignIn ? "Sign in" : "Import…";
  }

  const upToDate = s.updatesPending.length === 0 && s.networkName !== null;
  setStep("step-updates", upToDate);
  $("updates-sub").textContent =
    !s.online
      ? `Can't reach ${new URL(s.manifestUrl).host}${s.serverError ? `: ${s.serverError}` : ""}`
      : upToDate
        ? "Everything is up to date"
        : `Will install: ${s.updatesPending.join(", ")}`;

  $("news").innerHTML = s.news.length
    ? s.news
        .map(
          (n) =>
            `<article><div class="news-date">${esc(n.date)}</div><h3>${esc(n.title)}</h3><p>${esc(n.body)}</p></article>`,
        )
        .join("")
    : `<p class="muted">Nothing yet.</p>`;

  $("packs").innerHTML = s.packs.length
    ? s.packs
        .map(
          (p) =>
            `<li><span class="pack-name">${esc(p.name)}</span><span class="pack-ver">${esc(p.version)}${p.installed ? "" : " · update"}</span><div class="muted">${esc(p.description)}</div></li>`,
        )
        .join("")
    : `<li class="muted">No custom content on this network yet.</li>`;

  const play = $<HTMLButtonElement>("play");
  play.disabled = working || s.running || s.busy || !hasGame || s.needsUpdate || s.networkName === null;
  play.textContent = s.running ? "Playing" : s.updatesPending.length ? "Update & Play" : "Play";
}

function fileName(p: string) {
  return p.split(/[\\/]/).pop() ?? p;
}

function setProgress(label: string, done: number, total: number | null) {
  $("progress-label").textContent = label;
  const fill = $("progress-fill");
  fill.classList.toggle("indeterminate", !total);
  fill.style.width = total ? `${Math.min(100, (done / total) * 100).toFixed(1)}%` : "";
  if (total) $("progress-label").textContent = `${label} · ${mb(done)} / ${mb(total)}`;
}

function clearProgress() {
  $("progress-label").textContent = "";
  const fill = $("progress-fill");
  fill.classList.remove("indeterminate");
  fill.style.width = "0";
}

const mb = (n: number) => `${(n / 1048576).toFixed(0)} MB`;

async function call<T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> {
  try {
    setError(null);
    return await invoke<T>(cmd, args);
  } catch (e) {
    setError(String(e));
    return null;
  }
}

async function refresh() {
  const s = await call<Status>("refresh");
  if (s) render(s);
}

async function pickGame() {
  // Allow a file (.wua etc.) first; a dump folder can be picked from the same dialog on macOS.
  const path = await open({
    title: "Choose your Splatoon dump: a .wua/.wud/.wux, or code/Gambit.rpx in a dump folder",
    multiple: false,
    filters: [{ name: "Wii U game", extensions: ["wua", "wud", "wux", "rpx", "wuhb"] }],
  });
  if (!path) return;
  const s = await call<Status>("set_game_path", { path });
  if (s) render(s);
}

async function pickUpdate() {
  // A .wua, or any file in an extracted update folder (e.g. meta/meta.xml or code/Gambit.rpx).
  const path = await open({
    title: "Choose your 2.12.1 update: a .wua, title.tmd in a download folder, or code/Gambit.rpx in an extracted folder",
    multiple: false,
    filters: [{ name: "Wii U update", extensions: ["wua", "tmd", "app", "xml", "rpx"] }],
  });
  if (!path) return;
  working = true;
  if (status) render(status);
  $("update-sub").textContent = "Copying the update… this can take a minute";
  const s = await call<Status>("set_update_path", { path });
  working = false;
  clearProgress();
  if (s) return render(s);
  // Keep the error on screen: refreshing would clear it.
  const err = $("error").textContent;
  await refresh();
  setError(err);
}

async function pickOnline() {
  const pick = (title: string, ext: string[]) =>
    open({ title, multiple: false, filters: [{ name: title, extensions: ext }] });
  const otp = await pick("Choose otp.bin", ["bin"]);
  if (!otp) return;
  const seeprom = await pick("Choose seeprom.bin", ["bin"]);
  if (!seeprom) return;
  const account = await pick("Choose account.dat", ["dat"]);
  if (!account) return;
  const s = await call<Status>("import_online_files", { otp, seeprom, account });
  if (s) render(s);
}

// ---------- account dialog ----------

type Mode = "signin" | "signup";
let mode: Mode = "signin";

function setMode(m: Mode) {
  mode = m;
  const dlg = $<HTMLDialogElement>("auth");
  dlg.classList.toggle("signin", m === "signin");
  document.querySelectorAll<HTMLButtonElement>(".tab").forEach((t) =>
    t.classList.toggle("active", t.dataset.mode === m),
  );
  $("auth-submit").textContent = m === "signin" ? "Sign in" : "Create account";
  const form = $<HTMLFormElement>("auth-form");
  for (const name of ["email", "miiName", "confirm"]) {
    (form.elements.namedItem(name) as HTMLInputElement).required = m === "signup";
  }
  (form.elements.namedItem("password") as HTMLInputElement).autocomplete =
    m === "signin" ? "current-password" : "new-password";
  setAuthError(null);
}

function setAuthError(msg: string | null) {
  const el = $("auth-error");
  el.hidden = !msg;
  el.textContent = msg ?? "";
}

function openAuth() {
  const form = $<HTMLFormElement>("auth-form");
  form.reset();
  $("auth").classList.toggle("has-guest-account", !!status?.account?.guest);
  setMode("signin");
  $<HTMLDialogElement>("auth").showModal();
  (form.elements.namedItem("username") as HTMLInputElement).focus();
}

async function onAccountButton() {
  if (!status) return;
  if (status.account && !status.account.guest) {
    const s = await call<Status>("sign_out");
    if (s) render(s);
  } else if (status.canSignIn) {
    openAuth();
  } else {
    await pickOnline();
  }
}

async function submitAuth(e: SubmitEvent) {
  e.preventDefault();
  const form = $<HTMLFormElement>("auth-form");
  const v = (n: string) => (form.elements.namedItem(n) as HTMLInputElement).value;
  if (mode === "signup" && v("password") !== v("confirm")) {
    setAuthError("Passwords don't match");
    return;
  }
  const submit = $<HTMLButtonElement>("auth-submit");
  submit.disabled = true;
  submit.textContent = mode === "signin" ? "Signing in…" : "Creating…";
  setAuthError(null);
  try {
    const s =
      mode === "signin"
        ? await invoke<Status>("sign_in", { username: v("username"), password: v("password") })
        : await invoke<Status>("sign_up", {
            username: v("username"),
            email: v("email"),
            miiName: v("miiName"),
            password: v("password"),
            inviteCode: v("inviteCode") || null,
          });
    form.reset();
    $<HTMLDialogElement>("auth").close();
    render(s);
  } catch (err) {
    setAuthError(String(err));
  } finally {
    submit.disabled = false;
    submit.textContent = mode === "signin" ? "Sign in" : "Create account";
  }
}

async function playAsGuest() {
  const btn = $<HTMLButtonElement>("auth-guest");
  btn.disabled = true;
  btn.textContent = "Setting up…";
  setAuthError(null);
  try {
    const s = await invoke<Status>("play_as_guest");
    $<HTMLDialogElement>("auth").close();
    render(s);
  } catch (err) {
    setAuthError(String(err));
  } finally {
    btn.disabled = false;
    btn.textContent = "Play as guest instead";
  }
}

async function play() {
  working = true;
  if (status) render(status);
  await call("play");
  working = false;
  clearProgress();
  await refresh();
}

window.addEventListener("DOMContentLoaded", async () => {
  $("pick-game").addEventListener("click", pickGame);
  $("pick-update").addEventListener("click", pickUpdate);
  $("account-btn").addEventListener("click", onAccountButton);
  $("auth-form").addEventListener("submit", submitAuth);
  $("auth-guest").addEventListener("click", playAsGuest);
  $("auth-cancel").addEventListener("click", () => $<HTMLDialogElement>("auth").close());
  $("import-wiiu").addEventListener("click", async () => {
    $<HTMLDialogElement>("auth").close();
    await pickOnline();
  });
  document.querySelectorAll<HTMLButtonElement>(".tab").forEach((t) =>
    t.addEventListener("click", () => setMode(t.dataset.mode as Mode)),
  );
  $("play").addEventListener("click", play);
  initSettings();
  await listen<{ label: string; done: number; total: number | null }>("progress", (e) =>
    setProgress(e.payload.label, e.payload.done, e.payload.total),
  );
  await listen("game-exited", () => refresh());
  await refresh();
  renderLoadout($("loadout"), setError);
  checkLauncherUpdate();
});

type LauncherUpdate = { version: string; current: string; notes: string | null };

async function checkLauncherUpdate() {
  const u = await invoke<LauncherUpdate | null>("check_launcher_update").catch(() => null);
  if (!u) return;
  $("launcher-update-text").textContent = `Inkwell ${u.version} is available (you have ${u.current}).`;
  $("launcher-update").hidden = false;
  const btn = $<HTMLButtonElement>("launcher-update-btn");
  btn.onclick = async () => {
    btn.disabled = true;
    btn.textContent = "Updating…";
    try {
      await invoke("install_launcher_update"); // restarts the app on success
    } catch (e) {
      setError(String(e));
      btn.disabled = false;
      btn.textContent = "Update and restart";
    }
  };
}
