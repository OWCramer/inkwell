#!/bin/sh
# Server admin (accounts, bans, invites). Run with no arguments for the commands.
exec /opt/inkwell/run-with-env.sh node /opt/inkwell/admin.mjs "$@"
