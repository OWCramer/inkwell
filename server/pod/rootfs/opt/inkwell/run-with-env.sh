#!/bin/sh
# Runs a server with the generated environment (secrets, public address).
set -a
. /run/inkwell.env
set +a
exec "$@"
