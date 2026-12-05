# Inkwell

A Slippi-style way to play Splatoon (Wii U) online on a private network.
Players install one app, point it at their own game dump, and press Play.
The emulator is bundled, configured and updated by the launcher; they
never see or set up Cemu themselves.

`Inkwell` is a working codename. Rename it in `server/updates/config.json`
(network name) and `launcher/src-tauri/tauri.conf.json` (app name).

## Layout

| Path | What it is |
|---|---|
| `launcher/` | The desktop app (Tauri: Rust core + TypeScript UI). |
| `launcher/src-tauri/src/` | Core: `manifest` (update format), `runtime` (bundled emulator install/update), `injector` (points the emulator at our network), `packs` (mods/game updates), `setup` (game dump + online files), `launch`. |
| `server/updates/` | The update server content: `config.json` + `packs/` are built into `dist/manifest.json` + pack zips. |
| `server/stack/` | Git submodule: [pretendo-docker](https://github.com/MatthewL246/pretendo-docker), Pretendo's open-source servers in Docker. |
| `server/compose.inkwell.yml`, `server/setup.sh` | Our changes to the stack: only Splatoon's services, version pins, fixes. |

## How it works

1. **Manifest.** On Play, the launcher fetches `manifest.json` from the update
   server. It lists the network's service URLs, the emulator build per
   platform (with SHA-256), and the mod packs. Publishing a new manifest
   updates every player. If the server is unreachable, the last good copy is used.
2. **Hidden runtime.** The emulator is downloaded into the launcher's own data
   folder and runs in portable mode (`runtime/portable/`), so it never touches
   a Cemu the player installed themselves. Runtime updates replace the
   binaries but keep saves and settings.
3. **Injector.** Before each launch the launcher writes Cemu's
   `network_services.xml` (our server URLs) and edits only its own entries in
   `settings.xml`: the account uses the Custom network service, and our packs
   are enabled.
4. **Packs (game updates).** Mods ship as Cemu graphic packs: `rules.txt` plus
   code patches and `content/` file replacements. They're installed into
   `graphicPacks/_managed/<id>/`, and anything the manifest drops is removed.
   This is the channel for custom weapons, game modes, maps and balance changes.
5. **Launch.** Cemu starts straight into the game, fullscreen, with the
   player's account. The launcher hides while the game runs and comes back
   when it closes.

## Game server (self-hosted)

The network runs Pretendo's open-source servers. We use only the services
Splatoon needs: account, website, friends, BOSS (SpotPass content such as
Splatfests and rotations) and the Splatoon game server, plus MongoDB,
Postgres, Redis, MinIO, nginx, CoreDNS and mitmproxy.

```bash
git submodule update --init           # first clone only
./server/setup.sh                     # first run builds everything (~10 GB disk)
(cd server/stack && docker compose up -d)
```

`server/setup.sh` runs the stack's own setup steps with our overrides from
`server/compose.inkwell.yml`:
- Services we don't use (Miiverse, Mario Maker, Minecraft, Pikmin, chat) are
  moved to an `extra` profile so they aren't built or run.
- `postgres` is pinned to 17 (18 changed its data layout).
- `minio` uses the community fork `pgsty/minio`, pinned to a release, because
  MinIO no longer publishes official images.
- The Go debugger patches are undone for friends/splatoon (they no longer build).
- mitmproxy listens on **localhost only**. Docker Desktop makes every client
  look like a public IP, which defeats mitmproxy's own open-proxy protection.

How the game reaches it: the manifest's `network.proxyServer`
(`http://127.0.0.1:8080`) is written into Cemu's settings, and mitmproxy
sends Pretendo's hostnames to our containers. Players on other machines
can't use this yet. That needs the servers on a real domain with the
manifest URLs pointing straight at it (no proxy).

Useful local pages: mitmproxy requests at http://127.0.0.1:8081, test mail
at http://127.0.0.1:8084, database UIs at :8082 (Mongo) and :8085 (Postgres).

### Accounts without a Wii U

> **Known gap:** stock Cemu also refuses online mode unless the Wii U system
> certificate title (`mlc01/sys/title/0005001b/10054000/content/ccerts` and
> `scerts`) is present, and that only comes from a real Wii U dump. Accounts
> below are created and accepted by the server, but going online without a
> Wii U needs our Cemu fork to skip that check for our network. The launcher
> shows this on the Account step.

The stack patches the account server to skip console verification, so
accounts work without dumping anything from a Wii U:

1. Create an account: `POST https://api.pretendo.cc/v1/register` (through the
   proxy) with `email`, `username`, `mii_name`, `password`, `password_confirm`.
   Passwords are at most 16 characters. There's no captcha unless one is configured.
2. Generate its online files:
   `./scripts/create-cemu-online-files.sh --fake-dumps <username>` in
   `server/stack`. This makes `account.dat` plus stand-in `otp.bin` and `seeprom.bin`.
3. Import them in the launcher (Online files → Import).

A local dev account was made this way: credentials in
`server/dev-account.local.json`, files in `server/dev-online-files/` (both
git-ignored).

### Launcher sign-in (Slippi-style)

The launcher does all of this itself. A player clicks **Sign in**, then either
signs in or creates an account (username, email, in-game name, password).
The launcher then:

1. calls `v1/login` or `v1/register` on the manifest's `network.accountApi`
   (through `network.proxyServer` if set),
2. reads the profile from `v1/user`,
3. builds `account.dat` locally (same format as the stack's generator,
   including the console's password cache) and writes it, plus blank
   stand-in `otp.bin` / `seeprom.bin`, into the hidden emulator profile.

The password is used once and never stored, and neither are tokens.
Real Wii U dumps can still be imported instead ("Have a Wii U?" in the
sign-in dialog). Signing out removes `account.dat`.

**Guest play.** Pressing Play while signed out (or "Play as guest instead"
in the dialog) creates a hidden guest account on the network: a random
`guestXXXXXXXXXX` username, a random password, an undeliverable
`@guests.invalid` email, and the in-game name "Guest". It's a real account
the player never sees, kept only on that computer. Signing in or creating an
account replaces it. Guest progress can't be moved to a real account yet.
Before going public, the server needs rate limits on account creation and a
cleanup job for unused guest accounts.

Code: `launcher/src-tauri/src/account.rs`. Tests against a running stack:
`INKWELL_E2E_MANIFEST=http://127.0.0.1:8790/manifest.json cargo test sign_ -- --ignored`.

## Development

```bash
# 1. Build and serve the dev update server (http://127.0.0.1:8790/manifest.json)
cd server/updates
node build.mjs --platforms macos-x64   # omit --platforms to hash all builds
node serve.mjs

# 2. Run the launcher
cd launcher
npm install
npm run tauri dev

# Tests
cd launcher/src-tauri
cargo test
INKWELL_E2E_MANIFEST=http://127.0.0.1:8790/manifest.json cargo test e2e -- --ignored --nocapture
```

Point a build at a different update server with `INKWELL_MANIFEST_URL`
(at build time to bake it in, or at run time to override).

The dev network config points at Pretendo's public servers until our own
server is up; swap the URLs in `server/updates/config.json`.

## What players need

- Their own Splatoon dump (`.wua`, `.wud`, `.wux`, or a `code/content/meta`
  folder) with the v288 update. The launcher never ships game files.
- For online play: `otp.bin`, `seeprom.bin` and `account.dat`. On our own
  network these can be generated (see "Accounts without a Wii U"), so no Wii U is needed.

## Roadmap

- [x] Self-hosted server stack (Pretendo-based), dev manifest pointed at it
- [x] Slippi-style accounts: sign in/up in the launcher; account + online files created automatically
- [x] Guest play (automatic hidden account)
- [ ] Turn a guest into a full account, keeping progress
- [ ] Server: rate-limit sign-ups, clean up unused guest accounts
- [ ] Friend codes / display names shown in the launcher
- [ ] Public deployment: servers on a domain with TLS, manifest URLs direct (no proxy)
- [ ] Fork Cemu for the runtime: our name/icon on the game window, no Cemu
      menus or dialogs, network locked to ours
- [ ] Custom events: our own Splatfest / rotation data served by the network
- [ ] Launcher self-update (Tauri updater) and signed builds
- [ ] Optional second backend: the SplatPC native port (Windows/Linux)
