#!/usr/bin/env bash
# One-shot setup after the databases start (every boot; idempotent), then
# starts the game servers. Run by supervisord.
set -euo pipefail
set -a; . /data/secrets.env; . /run/inkwell.env; set +a
log() { echo "[init] $*"; }
wait_for() { local what=$1; shift; for _ in $(seq 1 120); do "$@" >/dev/null 2>&1 && return 0; sleep 1; done; log "$what did not come up"; exit 1; }

wait_for mongod mongosh --quiet --eval "db.adminCommand('ping')"
mongosh --quiet --eval '
try { if (rs.status().myState == 1) quit(0); } catch (e) {}
rs.initiate({ _id: "rs", members: [{ _id: 0, host: "mongodb:27017" }] });'
wait_for "mongo primary" mongosh --quiet --eval 'if (!db.hello().isWritablePrimary) quit(1)'

export PGPASSWORD="$POSTGRES_PASSWORD"
wait_for postgres psql -h 127.0.0.1 -U postgres_pretendo -d postgres -c 'select 1'
for db in friends splatoon; do
  if [[ -z "$(psql -h 127.0.0.1 -U postgres_pretendo -d postgres -Atc "select 1 from pg_database where datname='$db'")" ]]; then
    log "creating database $db"; psql -h 127.0.0.1 -U postgres_pretendo -d postgres -c "create database $db"
  fi
done

# Restore the last backup once per container (live data is on the container disk).
if [[ ! -e /var/lib/inkwell/.restored-db ]]; then
  if [[ -s /data/backup/mongo.archive.gz ]]; then
    log "restoring MongoDB from backup"
    mongorestore --quiet --archive=/data/backup/mongo.archive.gz --gzip --drop
  fi
  for db in friends splatoon; do
    if [[ -s /data/backup/$db.pgdump ]]; then
      log "restoring Postgres database $db from backup"
      dropdb -h 127.0.0.1 -U postgres_pretendo --if-exists "$db"
      createdb -h 127.0.0.1 -U postgres_pretendo "$db"
      pg_restore -h 127.0.0.1 -U postgres_pretendo -d "$db" --no-owner /data/backup/$db.pgdump
    fi
  done
  touch /var/lib/inkwell/.restored-db
fi

wait_for minio mc alias set local http://127.0.0.1:9000 minio_pretendo "$MINIO_ROOT_PASSWORD"
for b in pn-cdn pn-boss; do
  mc ls "local/$b" >/dev/null 2>&1 || { mc mb "local/$b"; mc anonymous set download "local/$b"; }
done

log "registering game servers at $PUBLIC_IP (friends :$(cat /run/friends-public-port), splatoon :$(cat /run/splatoon-public-port))"
cd /opt/inkwell/account
zero=$(printf '0%.0s' $(seq 1 64))
SERVER_IP="$PUBLIC_IP" FRIENDS_PORT="$(cat /run/friends-public-port)" FRIENDS_AES_KEY="$PN_FRIENDS_CONFIG_AES_KEY" \
SPLATOON_PORT="$(cat /run/splatoon-public-port)" MIIVERSE_AES_KEY="$zero" \
WIIU_CHAT_PORT=1 SMM_PORT=1 MINECRAFT_PORT=1 PIKMIN3_PORT=1 \
  node -e "$(cat /opt/inkwell/scripts/update-account-servers-database.js)"

supervisorctl -c /etc/inkwell/supervisord.conf start account boss friends splatoon proxy backup bots
log "ready"
