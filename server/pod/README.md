# Inkwell server in one container (RunPod)

The compose stack in `server/stack` runs each Pretendo server in its own
container. Hosts that give you a single container and no Docker (RunPod pods)
use this image instead: the same servers under supervisord.

- Image: `ghcr.io/owcramer/inkwell-server:latest`, built by
  `.github/workflows/server.yml` on every push to `server/**`.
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

## RunPod

UDP works only in some data centers (RunPod's docs say "not supported"; it
does work in US-KS-2 and US-IL-1 as of 2026-12). Network volumes exist in
US-IL-1, so that's where it runs:

- CPU pod, `cpu3c` with 4 vCPU (8 GB), container disk 20 GB
- ports `8080/tcp, 6000/udp, 6001/udp, 6006/udp, 6007/udp, 8790/http`
- network volume `inkwell-server-data` mounted at `/data`

Launchers find the server through `https://<pod id>-8790.proxy.runpod.net/manifest.json`
(baked in at build time via the `INKWELL_MANIFEST_URL` repository variable).

## Local test

```sh
cd server
docker buildx build --platform linux/amd64 -f pod/Dockerfile -t inkwell-server:dev --load .
docker run --rm -e INKWELL_PUBLIC_IP=127.0.0.1 -p 8080:8080 -p 8790:8790 \
  -p 6000-6001:6000-6001/udp -p 6006-6007:6006-6007/udp inkwell-server:dev
```
