#!/usr/bin/env bash
# Starts the Inkwell server inside one container.
#
#   /data/secrets.env   generated once (keys, passwords); keep /data persistent
#   /data/backup/       database backups (backup.sh), restored at boot
#   /data/bots/         the bot service: enabled (switch), accounts.json, stages.bin
#   /var/lib/inkwell/   live databases on the container disk. Network volumes
#                       (RunPod) lack the POSIX permissions/locking databases need.
#
# Public address: players reach the game servers at the host's public IP and
# *mapped* ports. On RunPod the mapping comes from RUNPOD_PUBLIC_IP,
# RUNPOD_TCP_PORT_<n> and, for UDP, the pod's own API record. Elsewhere set
# INKWELL_PUBLIC_IP and leave ports as-is (mapped 1:1).
set -euo pipefail
log() { echo "[inkwell] $*"; }

DATA=/data
LIVE=/var/lib/inkwell
mkdir -p $DATA/backup $DATA/bots $LIVE/{mongo,postgres,redis,minio,mitmproxy,mail,log}

# --- secrets (first boot) -------------------------------------------------------
if [[ ! -s $DATA/secrets.env ]]; then
  log "first boot: generating secrets"
  hex() { openssl rand -hex "$1"; }
  pw() { openssl rand -base64 48 | tr -dc 'A-Za-z0-9' | head -c 32; }
  umask 077
  cat > $DATA/secrets.env <<EOF
ACCOUNT_AES_KEY=$(hex 32)
DATASTORE_SECRET=$(hex 16)
ACCOUNT_GRPC_KEY=$(pw)
MINIO_PASSWORD=$(pw)
POSTGRES_PASSWORD=$(pw)
FRIENDS_AUTH_PASSWORD=$(pw)
FRIENDS_SECURE_PASSWORD=$(pw)
FRIENDS_GRPC_KEY=$(pw)
FRIENDS_AES_KEY=$(hex 32)
SPLATOON_KERBEROS_PASSWORD=$(pw)
MIIVERSE_AES_KEY=$(hex 32)
BOSS_GRPC_KEY=$(pw)
EOF
fi
set -a; source $DATA/secrets.env; set +a

# --- public address -------------------------------------------------------------
PUBLIC_IP="${INKWELL_PUBLIC_IP:-${RUNPOD_PUBLIC_IP:-}}"
[[ -n "$PUBLIC_IP" ]] || PUBLIC_IP=$(curl -fsS --max-time 5 https://api.ipify.org || echo 127.0.0.1)

# Internal ports are fixed; public ones may differ (NAT / RunPod port mapping).
declare -A PUB=([6000]=6000 [6001]=6001 [6006]=6006 [6007]=6007)
PROXY_PUBLIC_PORT="${RUNPOD_TCP_PORT_8080:-${INKWELL_PROXY_PUBLIC_PORT:-8080}}"
if [[ -n "${RUNPOD_POD_ID:-}" && -n "${RUNPOD_API_KEY:-}" ]]; then
  for _ in $(seq 1 30); do
    if mapping=$(node /opt/inkwell/runpod-ports.mjs 2>/dev/null) && [[ -n "$mapping" ]]; then
      while read -r priv pub; do PUB[$priv]=$pub; done <<<"$mapping"
      break
    fi
    log "waiting for RunPod port mappings..."; sleep 5
  done
fi
for p in "${!PUB[@]}"; do log "udp $p -> $PUBLIC_IP:${PUB[$p]}"; done

# Bots (bots/bot/daemon.py) play on UDP 7000-7006 and tell players the public port of each:
# "private public" lines. On RunPod only the ports the pod publishes; elsewhere 1:1.
if [[ -n "${RUNPOD_POD_ID:-}" && -n "${RUNPOD_API_KEY:-}" ]]; then
  awk '$1 >= 7000 && $1 <= 7006' <<<"${mapping:-}" > /run/inkwell-bot-ports
else
  for p in $(seq 7000 7006); do echo "$p $p"; done > /run/inkwell-bot-ports
fi
bot_ports=$(tr '\n' ' ' < /run/inkwell-bot-ports)
log "bot udp ports (private public): ${bot_ports:-none published}"
log "game proxy -> $PUBLIC_IP:$PROXY_PUBLIC_PORT"

# --- service environment --------------------------------------------------------
PG_URI() { echo "postgres://postgres_pretendo:$POSTGRES_PASSWORD@127.0.0.1/$1?sslmode=disable"; }
cat > /run/inkwell.env <<EOF
PUBLIC_IP=$PUBLIC_IP
PN_ACT_PREFER_ENV_CONFIG=true
PN_ACT_CONFIG_HTTP_PORT=8090
PN_ACT_CONFIG_GRPC_PORT=5000
PN_ACT_CONFIG_MONGO_CONNECTION_STRING=mongodb://mongodb:27017/pretendo_account?replicaSet=rs
PN_ACT_CONFIG_MONGOOSE_OPTION_useNewUrlParser=true
PN_ACT_CONFIG_MONGOOSE_OPTION_useUnifiedTopology=true
PN_ACT_CONFIG_WEBSITE_BASE=https://pretendo.network
PN_ACT_CONFIG_REDIS_URL=redis://127.0.0.1:6379
PN_ACT_CONFIG_S3_ENDPOINT=http://minio.pretendo.cc
PN_ACT_CONFIG_S3_ACCESS_KEY=minio_pretendo
PN_ACT_CONFIG_S3_ACCESS_SECRET=$MINIO_PASSWORD
PN_ACT_CONFIG_CDN_BASE_URL=http://cdn.pretendo.cc
PN_ACT_CONFIG_CDN_SUBDOMAIN=cdn
PN_ACT_CONFIG_EMAIL_HOST=127.0.0.1
PN_ACT_CONFIG_EMAIL_PORT=1025
PN_ACT_CONFIG_EMAIL_SECURE=false
PN_ACT_CONFIG_EMAIL_USERNAME=pretendo_mail
PN_ACT_CONFIG_EMAIL_PASSWORD=unused
PN_ACT_CONFIG_EMAIL_FROM="Inkwell <noreply@inkwell.invalid>"
PN_ACT_CONFIG_SERVER_ENVIRONMENT=prod
PN_ACT_CONFIG_AES_KEY=$ACCOUNT_AES_KEY
PN_ACT_CONFIG_DATASTORE_SIGNATURE_SECRET=$DATASTORE_SECRET
PN_ACT_CONFIG_GRPC_MASTER_API_KEY_ACCOUNT=$ACCOUNT_GRPC_KEY
PN_ACT_CONFIG_GRPC_MASTER_API_KEY_API=$ACCOUNT_GRPC_KEY
PN_BOSS_CONFIG_HTTP_PORT=8091
PN_BOSS_CONFIG_MONGOOSE_CONNECT_OPTIONS_PATH=/opt/inkwell/boss/mongoose-connect-options.json
PN_BOSS_CONFIG_GRPC_BOSS_SERVER_ADDRESS=127.0.0.1
PN_BOSS_CONFIG_GRPC_BOSS_SERVER_PORT=5002
PN_BOSS_CONFIG_GRPC_ACCOUNT_SERVER_ADDRESS=127.0.0.1
PN_BOSS_CONFIG_GRPC_ACCOUNT_SERVER_PORT=5000
PN_BOSS_CONFIG_GRPC_ACCOUNT_SERVER_API_KEY=$ACCOUNT_GRPC_KEY
PN_BOSS_CONFIG_MONGO_CONNECTION_STRING=mongodb://mongodb:27017/pretendo_boss?replicaSet=rs
PN_BOSS_CONFIG_CDN_DOWNLOAD_URL=https://npdi.cdn.pretendo.cc
PN_BOSS_CONFIG_S3_ENDPOINT=http://minio.pretendo.cc
PN_BOSS_CONFIG_S3_REGION=us-east-1
PN_BOSS_CONFIG_S3_BUCKET=pn-boss
PN_BOSS_CONFIG_S3_ACCESS_KEY=minio_pretendo
PN_BOSS_CONFIG_S3_ACCESS_SECRET=$MINIO_PASSWORD
PN_BOSS_CONFIG_GRPC_FRIENDS_SERVER_ADDRESS=127.0.0.1
PN_BOSS_CONFIG_GRPC_FRIENDS_SERVER_PORT=5001
PN_BOSS_CONFIG_GRPC_FRIENDS_SERVER_API_KEY=$FRIENDS_GRPC_KEY
PN_BOSS_CONFIG_GRPC_BOSS_SERVER_API_KEY=$BOSS_GRPC_KEY
PN_FRIENDS_ACCOUNT_GRPC_HOST=127.0.0.1
PN_FRIENDS_ACCOUNT_GRPC_PORT=5000
PN_FRIENDS_ACCOUNT_GRPC_API_KEY=$ACCOUNT_GRPC_KEY
PN_FRIENDS_GRPC_SERVER_PORT=5001
PN_FRIENDS_AUTHENTICATION_SERVER_PORT=6000
PN_FRIENDS_SECURE_SERVER_PORT=6001
PN_FRIENDS_SECURE_SERVER_PUBLIC_PORT=${PUB[6001]}
PN_FRIENDS_SECURE_SERVER_HOST=$PUBLIC_IP
PN_FRIENDS_CONFIG_DATABASE_URI=$(PG_URI friends)
PN_FRIENDS_CONFIG_AUTHENTICATION_PASSWORD=$FRIENDS_AUTH_PASSWORD
PN_FRIENDS_CONFIG_SECURE_PASSWORD=$FRIENDS_SECURE_PASSWORD
PN_FRIENDS_CONFIG_GRPC_API_KEY=$FRIENDS_GRPC_KEY
PN_FRIENDS_CONFIG_AES_KEY=$FRIENDS_AES_KEY
PN_SPLATOON_AUTHENTICATION_SERVER_PORT=6006
PN_SPLATOON_SECURE_SERVER_PORT=6007
PN_SPLATOON_SECURE_SERVER_PUBLIC_PORT=${PUB[6007]}
PN_SPLATOON_SECURE_SERVER_HOST=$PUBLIC_IP
PN_SPLATOON_ACCOUNT_GRPC_HOST=127.0.0.1
PN_SPLATOON_ACCOUNT_GRPC_PORT=5000
PN_SPLATOON_ACCOUNT_GRPC_API_KEY=$ACCOUNT_GRPC_KEY
PN_SPLATOON_POSTGRES_URI=$(PG_URI splatoon)
PN_SPLATOON_KERBEROS_PASSWORD=$SPLATOON_KERBEROS_PASSWORD
MINIO_ROOT_USER=minio_pretendo
MINIO_ROOT_PASSWORD=$MINIO_PASSWORD
MINIO_DOMAIN=minio.pretendo.cc
MINIO_BROWSER=off
EOF
chmod 600 /run/inkwell.env

# --- DNS: service names and Nintendo/Pretendo domains resolve to this box --------
upstream_dns=$(awk '/^nameserver/ {print $2; exit}' /etc/resolv.conf)
[[ "$upstream_dns" == 127.0.0.1 ]] && upstream_dns=1.1.1.1
sed "s/@UPSTREAM@/${upstream_dns:-1.1.1.1}/" /etc/inkwell/dnsmasq.conf.in > /run/dnsmasq.conf
echo "nameserver 127.0.0.1" > /etc/resolv.conf || log "warning: could not set resolv.conf"

# --- launcher manifest: point it at this server ---------------------------------
mkdir -p /run/updates
cp -r /opt/inkwell/updates/. /run/updates/
# Public HTTPS base of this update server (RunPod's proxy for port 8790).
UPDATES_URL="${INKWELL_UPDATES_URL:-}"
[[ -z "$UPDATES_URL" && -n "${RUNPOD_POD_ID:-}" ]] && UPDATES_URL="https://$RUNPOD_POD_ID-8790.${RUNPOD_PROXY_BASE:-proxy.runpod.net}/"
node /opt/inkwell/rewrite-manifest.mjs /run/updates "http://$PUBLIC_IP:$PROXY_PUBLIC_PORT" "$UPDATES_URL"
log "updates -> ${UPDATES_URL:-(not public)}manifest.json"
printf '%s\n' "${PUB[6000]}" > /run/friends-public-port
printf '%s\n' "${PUB[6006]}" > /run/splatoon-public-port

# --- databases (owned by their service users) ------------------------------------
chown -R mongodb:mongodb $LIVE/mongo
chown -R postgres:postgres $LIVE/postgres
mkdir -p /run/postgresql && chown postgres:postgres /run/postgresql
chmod 700 $LIVE/postgres
chown -R redis:redis $LIVE/redis
if [[ ! -s $LIVE/postgres/PG_VERSION ]]; then
  log "initializing postgres"
  pwfile=$(mktemp); echo "$POSTGRES_PASSWORD" > "$pwfile"; chown postgres "$pwfile"
  su postgres -s /bin/sh -c "/usr/lib/postgresql/16/bin/initdb -D $LIVE/postgres -U postgres_pretendo --pwfile=$pwfile --auth=scram-sha-256 --auth-local=trust" >/dev/null
  rm -f "$pwfile"
fi
# Object storage (BOSS/CDN files) is plain files: restore them before MinIO starts.
if [[ ! -e $LIVE/.restored-minio && -s $DATA/backup/minio.tar.gz ]]; then
  log "restoring object storage from backup"
  tar -xzf $DATA/backup/minio.tar.gz -C $LIVE/minio
fi
touch $LIVE/.restored-minio

exec /usr/bin/supervisord -n -c /etc/inkwell/supervisord.conf
