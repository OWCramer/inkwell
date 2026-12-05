#!/usr/bin/env bash
# Sets up the Inkwell server stack: Pretendo's servers in Docker, trimmed to
# what Splatoon needs (account, website, friends, BOSS, splatoon + databases).
#
#   ./server/setup.sh [server-ip]
#
# server-ip must be reachable by players. Defaults to this machine's LAN IP.
# Re-run with a new IP if it changes. Safe to re-run; data volumes are kept.
set -euo pipefail
# their scripts use tput, which fails on an unset or "dumb" terminal
[[ -z "${TERM:-}" || "$TERM" == "dumb" ]] && export TERM=xterm-256color

here="$(cd "$(dirname "$0")" && pwd)"
stack="$here/stack"
cd "$stack"
# Our overrides apply to every docker compose call, including the stack's own scripts.
export COMPOSE_FILE="$stack/compose.yml:$here/compose.inkwell.yml"
# Tells the stack's scripts that databases aren't initialized yet (as its own setup.sh does).
export PRETENDO_SETUP_IN_PROGRESS=true

server_ip="${1:-}"
if [[ -z "$server_ip" ]]; then
  server_ip="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || hostname -I 2>/dev/null | awk '{print $1}')"
fi
[[ -n "$server_ip" ]] || { echo "Could not detect a LAN IP; pass one: ./server/setup.sh 192.168.x.y" >&2; exit 1; }
echo "==> Server IP: $server_ip"

echo "==> Checking out Pretendo server sources and applying patches"
git config --local submodule.recurse true
./scripts/setup-submodule-patches.sh
# Undo the debugger patches for the Go servers we build: they install
# dlv@latest, which no longer supports the Go version in those images.
for repo in friends splatoon; do
  git -C "repos/$repo" apply -R "$stack/patches/$repo/dockerfile-enable-debugging.patch"
done

echo "==> Writing environment files"
./scripts/setup-environment.sh --server-ip "$server_ip" --force

# Wire in our compose overrides (stack/.env is regenerated above).
grep -v '^COMPOSE_FILE=' .env > .env.tmp || true
mv .env.tmp .env
echo "COMPOSE_FILE=$COMPOSE_FILE" >> .env

echo "==> Pulling and building images (first run takes a while)"
docker compose pull --ignore-buildable
docker compose build

echo "==> First-run database setup"
./scripts/internal/firstrun-mongodb-container.sh
./scripts/internal/firstrun-minio-container.sh
./scripts/internal/firstrun-postgres-container.sh
./scripts/internal/update-account-servers-database.sh
./scripts/internal/update-postgres-password.sh
./scripts/internal/migrations.sh
docker compose down

echo
echo "Done. Start the server with:  (cd server/stack && docker compose up -d)"
