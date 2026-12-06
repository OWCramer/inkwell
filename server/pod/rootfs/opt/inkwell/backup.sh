#!/usr/bin/env bash
# Saves MongoDB, the Postgres game databases and object storage to /data/backup
# (the persistent volume). `backup.sh loop` runs every 10 minutes and once more
# when stopped. Each file is written to a temp name first, so a backup cut off
# mid-way never replaces the last good one.
set -uo pipefail
set -a; . /data/secrets.env; . /run/inkwell.env; set +a
export PGPASSWORD="$POSTGRES_PASSWORD"
OUT=/data/backup
mkdir -p $OUT

save() { # save <file> <command...>
  local file=$1; shift
  if "$@" > "$OUT/.$file.tmp" 2>/tmp/backup.err; then
    mv -f "$OUT/.$file.tmp" "$OUT/$file"
  else
    echo "[backup] $file failed: $(tail -c 300 /tmp/backup.err)"; rm -f "$OUT/.$file.tmp"
  fi
}

backup() {
  save mongo.archive.gz mongodump --quiet --archive --gzip
  for db in friends splatoon; do
    save $db.pgdump pg_dump -h 127.0.0.1 -U postgres_pretendo -Fc "$db"
  done
  save minio.tar.gz tar -czf - -C /var/lib/inkwell/minio .
  date -u +%FT%TZ > $OUT/last-backup
  echo "[backup] saved $(du -sh $OUT | cut -f1)"
}

if [[ "${1:-}" == loop ]]; then
  trap 'backup; exit 0' TERM INT
  while true; do
    sleep 600 & wait $!
    backup
  done
else
  backup
fi
