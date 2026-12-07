#!/bin/bash
# run-logged.sh <runtime dir> <log file>: start the Inkwell runtime with every UDP packet logged.
# Build the logger first: clang -arch x86_64 -dynamiclib -O2 -o udplog.dylib udplog.c
HERE="$(cd "$(dirname "$0")" && pwd)"
cd "$1" || exit 1
export DYLD_INSERT_LIBRARIES="$HERE/udplog.dylib"   # no nohup/env wrappers: SIP strips DYLD_* through them
export INKWELL_UDPLOG="$2"
export INKWELL_UDP_LOOPBACK100=1   # runtime reports 192.168.0.100 as the LAN address on macOS (see README)
exec "$1/Cemu.app/Contents/MacOS/Cemu" --game "${GAME:-$HOME/Developer/Splatoon/Splatoon.wua}" --account 80000001
