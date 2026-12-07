# Parse a udplog capture of Pia packets (Wii U, header "up to 5.6", messages "up to 5.4").
import sys, struct, collections
def packets(path, peerfilter=None):
    for line in open(path):
        p = line.split()
        if len(p) < 6: continue
        t, d, lp, peer, n, hx = p[:6]
        b = bytes.fromhex(hx)
        if b[:4] != b"\x32\xab\x98\x64": continue
        if peerfilter and peerfilter not in peer: continue
        yield float(t), d, peer, b
def messages(b, footer=16):
    enc, cid, pid, st, dt = struct.unpack_from(">BBHHH", b, 4)
    body = b[12:len(b)-footer]
    o = 0; out = []
    while o + 0x14 <= len(body):
        fl, src, size, dst, srcid, ptype, port, res = struct.unpack_from(">BBHIIHHI", body, o)
        pl = body[o+0x14:o+0x14+size]
        out.append(dict(flags=fl, src=src, size=size, dst=dst, srcid=srcid, ptype=ptype, port=port, payload=pl))
        o += 0x14 + ((size + 3) & ~3)
    return dict(enc=enc, cid=cid, pid=pid, st=st, dt=dt, rest=len(body)-o), out
if __name__ == "__main__":
    c = collections.Counter(); sizes = collections.defaultdict(collections.Counter); leftover = collections.Counter()
    for t, d, peer, b in packets(sys.argv[1], "127.0.0.1:6"):
        if d != "S": continue
        h, ms = messages(b)
        leftover[h["rest"]] += 1
        for m in ms:
            c[(m["ptype"], m["port"])] += 1; sizes[(m["ptype"], m["port"])][m["size"]] += 1
    print("leftover bytes after messages:", leftover.most_common(5))
    for k, v in c.most_common(40):
        print(f"type {k[0]:#06x} port {k[1]:#06x}: {v:6d}  sizes {sizes[k].most_common(4)}")
