import zlib
from parse import packets, messages
def records(z):
    o=0; out=[]
    while o+2<=len(z):
        k,l=z[o],z[o+1]
        if l<2: break
        out.append((k,z[o:o+l])); o+=l
    return out
def clone_msgs(path, direction='S'):
    for t,d,peer,b in packets(path,'127.0.0.1:6'):
        if d!=direction: continue
        h,ms=messages(b)
        for m in ms:
            if m['ptype']!=0x2400: continue
            p=m['payload']; i=p.find(b'\x78\x01')
            if i<0: continue
            j=p.rfind(b'\x00\x00\xff\xff')
            try: z=zlib.decompressobj().decompress(p[i:j+4])
            except Exception: continue
            yield t, p[:i], z, p[j+4:]
