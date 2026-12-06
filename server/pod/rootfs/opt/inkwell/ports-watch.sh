#!/usr/bin/env bash
# RunPod's API can still report the previous run's UDP port mapping right after a
# restart, so the boot-time lookup may advertise dead ports. Re-check every minute;
# on a change, re-register the game servers and restart friends/splatoon with the
# new public ports. Run by supervisord on RunPod only.
set -uo pipefail
log() { echo "[ports] $*"; }
CTL="supervisorctl -c /etc/inkwell/supervisord.conf"
while sleep 60; do
  m=$(node /opt/inkwell/runpod-ports.mjs 2>/dev/null) || continue
  pub() { awk -v k="$1" '$1==k {print $2}' <<<"$m"; }
  f=$(pub 6000) fs=$(pub 6001) s=$(pub 6006) ss=$(pub 6007)
  [[ -n "$f" && -n "$fs" && -n "$s" && -n "$ss" ]] || continue
  [[ "$f" == "$(cat /run/friends-public-port)" && "$s" == "$(cat /run/splatoon-public-port)" ]] \
    && grep -qx "PN_FRIENDS_SECURE_SERVER_PUBLIC_PORT=$fs" /run/inkwell.env \
    && grep -qx "PN_SPLATOON_SECURE_SERVER_PUBLIC_PORT=$ss" /run/inkwell.env && continue
  log "UDP mapping changed: friends $f/$fs, splatoon $s/$ss; re-registering"
  echo "$f" > /run/friends-public-port
  echo "$s" > /run/splatoon-public-port
  sed -i "s/^PN_FRIENDS_SECURE_SERVER_PUBLIC_PORT=.*/PN_FRIENDS_SECURE_SERVER_PUBLIC_PORT=$fs/; s/^PN_SPLATOON_SECURE_SERVER_PUBLIC_PORT=.*/PN_SPLATOON_SECURE_SERVER_PUBLIC_PORT=$ss/" /run/inkwell.env
  $CTL stop friends splatoon
  $CTL start init   # registers the new ports, then starts friends/splatoon again
done
