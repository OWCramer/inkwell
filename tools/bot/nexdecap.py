#!/usr/bin/env python3
"""nexdecap.py: list the NEX calls in a tools/pia udplog capture (PRUDP v1, as Splatoon uses).

    NEX_PASSWORD=... python3 nexdecap.py capture.log.gz <auth port>

Without NEX_PASSWORD only the authentication server stream is decoded (it uses the fixed
RC4 key "CD&ML"). With the captured account's NEX password (nex_password in the account
server's nex_token response) the secure server stream on <auth port>+1 is decoded too:
that is how to read the exact AutoMatchmakeParam a console sends.

The authentication half is tested against captures/2026-12-07-1v1-p*.log.gz; the secure
half is written from the protocol but has not been run against a real password yet.
"""
import gzip
import os
import struct
import sys

from Crypto.Cipher import ARC4
from nintendo.nex import kerberos, settings


def streams(path, port):
    out = {"S": {}, "R": {}}
    for line in gzip.open(path, "rt"):
        p = line.split()
        if len(p) < 6 or not p[3].endswith(":%d" % port):
            continue
        d = bytes.fromhex(p[5])
        if d[:2] != b"\xea\xd0":
            continue
        optlen = d[3]
        size, = struct.unpack_from("<H", d, 4)
        tf, = struct.unpack_from("<H", d, 8)
        typ, flags = tf & 0xF, tf >> 4
        seq, = struct.unpack_from("<H", d, 12)
        opts = d[30:30 + optlen]
        body = d[30 + optlen:30 + optlen + size]
        if typ != 2 or flags & 1 or flags & 0x200:      # data packets only, no acks
            continue
        frag, i = 0, 0
        while i < len(opts):
            if opts[i] == 2:
                frag = opts[i + 2]
            i += 2 + opts[i + 1]
        out[p[1]].setdefault(seq, (frag, body))          # first copy wins: skips resends
    return out


def messages(st, key):
    rc, buf = ARC4.new(key), b""
    for seq in sorted(st):
        frag, body = st[seq]
        buf += rc.decrypt(body) if body else b""
        if frag == 0:
            if buf:
                yield buf
            buf = b""


def show(direction, m):
    proto = m[4]
    if proto & 0x80:
        call, method = struct.unpack_from("<II", m, 5)
        print("%s request  proto %3d method %3d call %d: %s" % (direction, proto & 0x7F, method, call, m[13:].hex()))
    else:
        ok = m[5]
        call, = struct.unpack_from("<I", m, 6)
        method = struct.unpack_from("<I", m, 10)[0] & 0x7FFF if ok else 0
        print("%s response proto %3d method %3d call %d %s: %s" % (direction, proto, method, call, "ok" if ok else "ERROR", m[14 if ok else 6:].hex()))


def main():
    path, port = sys.argv[1], int(sys.argv[2])
    auth = streams(path, port)
    sent = list(messages(auth["S"], b"CD&ML"))
    recv = list(messages(auth["R"], b"CD&ML"))
    for m in sent:
        show("S", m)
    for m in recv:
        show("R", m)
    password = os.environ.get("NEX_PASSWORD")
    if not password:
        return
    # RequestTicket (10/3) request: source pid, target pid. Response: result, ticket buffer.
    req = next(m for m in sent if m[4] == 0x8A and struct.unpack_from("<I", m, 9)[0] == 3)
    res = next(m for m in recv if m[4] == 0x0A and m[5] and struct.unpack_from("<I", m, 10)[0] & 0x7FFF == 3)
    pid, = struct.unpack_from("<I", req, 13)
    size, = struct.unpack_from("<I", res, 18)
    s = settings.default()
    key = kerberos.KeyDerivationOld(65000, 1024).derive_key(password.encode(), pid)
    ticket = kerberos.ClientTicket.decrypt(res[22:22 + size], key, s)
    print("pid %d, secure session key %s" % (pid, ticket.session_key.hex()))
    sec = streams(path, port + 1)
    for d in "SR":
        for m in messages(sec[d], ticket.session_key):
            show(d, m)


if __name__ == "__main__":
    main()
