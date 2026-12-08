# Inkwell server in one container (RunPod)

The compose stack in `server/stack` runs each Pretendo server in its own
container. Hosts that give you a single container and no Docker (RunPod pods)
use this image instead: the same servers under supervisord.

- Image: `ghcr.io/owcramer/inkwell-server:latest`, built by
  `.github/workflows/server.yml` on every push to `server/**`, `tools/bot/**`
  or `tools/pia/**` (the bot service's code).
- No secrets in the image. First boot generates them into `/data/secrets.env`.
  Mount persistent storage at `/data`.
- Databases run on the container disk (`/var/lib/inkwell`): RunPod network
  volumes ignore file permissions, which Postgres refuses. `backup.sh` saves
  MongoDB, the Postgres game databases and object storage to `/data/backup`
  every 10 minutes and on shutdown; a new container restores them at boot.
  A crash can lose up to 10 minutes of changes.

## What runs

| Port | Kind | What |
| --- | --- | --- |
| 8080 | tcp | Game proxy. The emulator sends its web traffic here; only Nintendo/Pretendo hostnames are served, everything else is refused (403). |
| 6000, 6001 | udp | Friends (authentication, secure) |
| 6006, 6007 | udp | Splatoon (authentication, secure) |
| 8790 | http | Launcher updates: `manifest.json`, packs, `launcher/latest.json` |
| 7000-7006 | udp | Bots: the game's peer-to-peer traffic between players and the server's CPU players (see Bots) |

Internal only: account (8090, gRPC 5000), BOSS (8091), MongoDB, Postgres,
Redis, MinIO, Mailpit, nginx (routes Pretendo hostnames), dnsmasq.

## Public address and port mapping

Players must reach the UDP servers at the host's public IP and *mapped* ports.
At boot the entrypoint:

1. takes the public IP from `RUNPOD_PUBLIC_IP` (or `INKWELL_PUBLIC_IP`);
2. on RunPod, asks RunPod's GraphQL API (with the pod-scoped `RUNPOD_API_KEY`
   RunPod injects) for the public UDP ports, and the TCP proxy port from
   `RUNPOD_TCP_PORT_8080`;
3. registers the friends/Splatoon servers with that address in the account
   server, and starts them advertising their public secure port
   (`pod/patches/*-public-secure-port.patch`);
4. rewrites the served `manifest.json` so launchers use this proxy, and makes
   `launcher/latest.json` URLs absolute (`https://<pod id>-8790.proxy.runpod.net/`).

Ports can change when a pod restarts; launchers pick the new ones up from the
manifest on their next start.

The mapping of the bots' ports (7000-7006) goes to `/run/inkwell-bot-ports`
(`private public` per line; 1:1 outside RunPod). `ports-watch.sh` rewrites it
when RunPod's answer changes and the bot service picks that up.

## RunPod

UDP works only in some data centers (RunPod's docs say "not supported"; it
does work in US-KS-2 and US-IL-1 as of 2026-12). Network volumes exist in
US-IL-1, so that's where it runs:

- CPU pod, `cpu3c` with 4 vCPU (8 GB), container disk 20 GB
- ports `8080/tcp, 6000/udp, 6001/udp, 6006/udp, 6007/udp, 8790/http`, and
  for bots `7000/udp, 7001/udp, 7002/udp, 7003/udp, 7004/udp, 7005/udp, 7006/udp`
- network volume `inkwell-server-data` mounted at `/data`

Launchers find the server through `https://<pod id>-8790.proxy.runpod.net/manifest.json`
(baked in at build time via the `INKWELL_MANIFEST_URL` repository variable).

## Bots

CPU players that fill Regular Battle lobbies which stay short of players. They
run on the server (`[program:bots]`, `tools/bot/daemon.py`, one Python process),
sign in with their own accounts and join a player's session like any other
player; the player's game always hosts. Design, limits and what has been tested:
`tools/bot/NOTES-server.md`.

The service watches the Splatoon server's matchmaking tables. A Regular Battle
session hosted by a real player that has waited `INKWELL_BOT_FILL_DELAY` seconds
with the same players gets bots until it holds `INKWELL_BOT_FILL_TO` players.
Bots leave when the host leaves or the session ends. No further bots are sent
once another real player joins a session that already has bots.

Off by default. To use it:

1. Publish `7000/udp` to `7006/udp` on the pod (each bot in a session needs its
   own port; sessions share the seven).
2. Make the stage data from your own copy of the game and put it on the volume
   as `/data/bots/stages.bin` (about 2 MB). It is game data: it is not in the
   image and must not be committed.

   ```sh
   pip install zstandard
   python tools/bot/extract_stages.py --wua Splatoon.wua \
       --update "<launcher titles dir>/0005000e10176900" --out bots-stages.bin
   ```
3. `/opt/inkwell/admin.sh bots on` (creates `/data/bots/enabled`, so it stays on
   across restarts). `admin.sh bots off` stops new bots; bots in a match stay
   until it ends. `admin.sh bots status` shows the switch, what is missing, the
   bots playing and the sessions.

On its first start with the switch on the service signs up its own accounts
(`bot-xxxxxxxx`, one per bot that may play at once) through the account server
and keeps them in `/data/bots/accounts.json`. With invite-only sign-up it makes
itself an invite code (`admin.sh invite`). `admin.sh users bot-` lists them.

| Variable | Default | |
| --- | --- | --- |
| `INKWELL_BOTS` | unset | `1` or `0` overrides the `/data/bots/enabled` switch |
| `INKWELL_BOT_FILL_DELAY` | `20` | seconds a session waits before bots join |
| `INKWELL_BOT_FILL_TO` | `4` | players a session is filled up to (at most 8) |
| `INKWELL_BOT_MAX` | `30` | bots playing at once, all sessions together |
| `INKWELL_BOT_NAMES` | a built-in list | comma separated player names (10 characters at most) |

Without `stages.bin`, without published ports or with the switch off the service
idles and says why in the log (`[bots] ...`) and in `admin.sh bots status`.

## Local test

```sh
cd server
docker buildx build --platform linux/amd64 --build-context tools=../tools \
  -f pod/Dockerfile -t inkwell-server:dev --load .
docker run --rm -e INKWELL_PUBLIC_IP=127.0.0.1 -p 8080:8080 -p 8790:8790 \
  -p 6000-6001:6000-6001/udp -p 6006-6007:6006-6007/udp \
  -p 7000-7006:7000-7006/udp inkwell-server:dev
```
