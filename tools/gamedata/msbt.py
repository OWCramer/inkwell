"""MSBT reader: label -> text (UTF-16BE, control tags stripped)."""
import struct
def msbt(d):
    assert d[:8] == b'MsgStdBn'; n = struct.unpack('>H', d[0x0e:0x10])[0]; p = 0x20
    sec = {}
    for _ in range(n):
        magic = d[p:p+4]; size = struct.unpack('>I', d[p+4:p+8])[0]
        sec[magic] = d[p+16:p+16+size]; p = (p + 16 + size + 15) & ~15
    lbl, txt = sec[b'LBL1'], sec[b'TXT2']
    labels = {}
    groups = struct.unpack('>I', lbl[:4])[0]
    for g in range(groups):
        cnt, off = struct.unpack('>II', lbl[4+8*g:12+8*g])
        q = off
        for _ in range(cnt):
            ln = lbl[q]; name = lbl[q+1:q+1+ln].decode(); idx = struct.unpack('>I', lbl[q+1+ln:q+5+ln])[0]
            labels[idx] = name; q += 5 + ln
    tn = struct.unpack('>I', txt[:4])[0]; offs = struct.unpack('>%dI' % tn, txt[4:4+4*tn]) + (len(txt),)
    out = {}
    for i in range(tn):
        raw = txt[offs[i]:offs[i+1]]; s = []; j = 0
        while j + 1 < len(raw):
            c = struct.unpack('>H', raw[j:j+2])[0]
            if c == 0x0e:  # control tag: group, type, size, params
                size = struct.unpack('>H', raw[j+6:j+8])[0]; j += 8 + size; continue
            if c == 0: break
            s.append(chr(c)); j += 2
        out[labels.get(i, str(i))] = ''.join(s)
    return out
