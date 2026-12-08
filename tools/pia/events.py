"""Player event records (kind 0x30) on the player clone in Splatoon 2.12.1.

Every event record is a 26-byte Pia event header followed by a game payload:

  0     0x30                record kind
  1     length              whole record, header included
  2-3   element id          1 = paint, 2 = bullet spawn, 3 = player event, 4 = damage
  4     0x03                constant in every record seen
  5-6   index               16-bit, +1 per event of this element, starts at 0 (the ack echoes it)
  7-8   batch               index of the first event of this element sent in the same message
  9     station             sender's station index (0 or 1 in the 1v1 capture)
  10-13 0x00000003          constant in every record seen
  14-17 clock               32-bit clone clock when the event was raised
  18-25 0xfffffffffffffff5  constant in every record seen

The receiver acknowledges each event with `30 07 <element:2> 04 <index:2>` on the same clone id.

Payloads (bit-packed least-significant bit first, like the state record; a fixed-point field
stores round((value - base) * 2**frac) in int+frac bits, after clamping):

  element 1, 23 bytes, serializer 0x266f7c0 (wrappers 0x266fcbc, 0x266ff30, 0x26701a0.., 0x26703e0)
  element 2, 19 bytes, serializer 0x267060c (27 wrappers from 0x267097c on, all into the same element)
  element 3, 32 bytes, plain struct (send helper 0x2679c68): float pos[3]; float vec[3];
             u32 value; u8 type; s8 arg; 2 bytes padding. Death (types 0-2), respawn (3, 4), ...
  element 4, 24 bytes, plain struct (0x2679a00): float damage; s8 attacker (player index); u8 flags (bits 4-7 =
             the victim's life counter); s16 target; u16 weapon id; u16 kind; float dir[3].

Elements 3 and 4 are explained in tools/bot/NOTES-damage.md.

See NOTES-events.md for what the fields mean.
"""
import struct

HEADER_LEN = 26
TAIL = bytes.fromhex('fffffffffffffff5')

# (name, bits) or (name, int bits, frac bits, base, offset added after decoding)
ELEMENT1 = [  # 0x266f7c0; source struct offsets in comments
    ('type', 6),                      # +0x00  event type (1, 5, 6, 10 seen)
    ('owner', 3),                     # +0x01  painting player's index (a flag for type 6)
    ('team', 2),                      # +0x02
    ('object', 8),                    # +0x04  paintable object index, 254 = the map itself
    ('face', 3),                      # +0x03  4 = floor, 0-3 = side faces
    ('x', 15, 10, -16383, 0),         # +0x08
    ('y', 15, 10, -16383, 0),         # +0x0c
    ('z', 15, 10, -16383, 0),         # +0x10
    ('radius', 11, 10, 0, 0),         # +0x14
    ('dx', 12, 10, -2047, 0),         # +0x18  2D direction / stretch
    ('dz', 12, 10, -2047, 0),         # +0x1c
    ('scale', 1, 7, 0, 2.0 ** -7),    # +0x20, written as value - 2**-7
    ('angle', 8),                     # +0x24, top byte of a 32-bit angle (256 = full turn)
    ('variant', 3),                   # +0x28  splat shape, 0-7
]
ELEMENT2 = [  # 0x267060c
    ('x', 15, 10, -16383, 0),         # +0x00
    ('y', 15, 10, -16383, 0),         # +0x04
    ('z', 15, 10, -16383, 0),         # +0x08
    ('vx', 9, 10, -255, 0),           # +0x0c
    ('vy', 9, 10, -255, 0),           # +0x10
    ('vz', 9, 10, -255, 0),           # +0x14
    ('player', 4, -1),                # +0x18, written as player index + 1
    ('kind', 7),                      # +0x19  which bullet/object to spawn (0-0x76), 5 seen
    ('serial', 9),                    # +0x1a  16-bit value cut to 9 bits; see spread_serial()
]
LAYOUTS = {1: (ELEMENT1, 23), 2: (ELEMENT2, 19)}
ELEMENT3 = '>6fIBbH'      # pos, vec, value, type, arg, padding (32 bytes)
ELEMENT4 = '>fbBhHH3f'    # damage, attacker, flags | life << 4, target, weapon, kind, direction (24 bytes)


def _unpack(fields, body):
    bits = int.from_bytes(body, 'little')
    o = 0
    out = {}
    for f in fields:
        if len(f) == 2:
            n = f[1]
            out[f[0]] = (bits >> o) & ((1 << n) - 1)
        elif len(f) == 3:
            n = f[1]
            out[f[0]] = ((bits >> o) & ((1 << n) - 1)) + f[2]
        else:
            name, ib, fb, base, add = f
            n = ib + fb
            out[name] = ((bits >> o) & ((1 << n) - 1)) / (1 << fb) + base + add
        o += n
    return out


def _pack(fields, values, size):
    bits = 0
    o = 0
    for f in fields:
        if len(f) == 2:
            n = f[1]
            v = int(values.get(f[0], 0)) & ((1 << n) - 1)
        elif len(f) == 3:
            n = f[1]
            v = (int(values.get(f[0], 0)) - f[2]) & ((1 << n) - 1)
        else:
            name, ib, fb, base, add = f
            n = ib + fb
            v = int((values.get(name, 0) - add - base) * (1 << fb) + 0.5)
            v = max(0, min((1 << n) - 1, v))
        bits |= v << o
        o += n
    return bits.to_bytes(size, 'little')


def decode(rec):
    """Decode one kind-0x30 event record (bytes) into a dict. Unknown elements keep 'payload'."""
    if rec[0] != 0x30 or rec[1] != len(rec) or len(rec) < HEADER_LEN:
        raise ValueError('not an event record')
    out = {
        'element': int.from_bytes(rec[2:4], 'big'),
        'h4': rec[4],
        'index': int.from_bytes(rec[5:7], 'big'),
        'batch': int.from_bytes(rec[7:9], 'big'),
        'station': rec[9],
        'h10': int.from_bytes(rec[10:14], 'big'),
        'clock': int.from_bytes(rec[14:18], 'big'),
        'h18': rec[18:26],
    }
    body = rec[HEADER_LEN:]
    el = out['element']
    if el in LAYOUTS and len(body) == LAYOUTS[el][1]:
        out.update(_unpack(LAYOUTS[el][0], body))
    elif el == 3 and len(body) == 32:
        (out['x'], out['y'], out['z'], out['fx'], out['fy'], out['fz'],
         out['value'], out['type'], out['arg'], out['pad']) = struct.unpack(ELEMENT3, body)
    elif el == 4 and len(body) == 24:
        (out['damage'], out['attacker'], out['flags'], out['target'], out['weapon'], out['kind'],
         out['dx'], out['dy'], out['dz']) = struct.unpack(ELEMENT4, body)
        out['life'] = out['flags'] >> 4
    else:
        out['payload'] = body
    return out


def encode(fields):
    """Build an event record from a dict as returned by decode()."""
    el = fields['element']
    if 'payload' in fields:
        body = bytes(fields['payload'])
    elif el in LAYOUTS:
        body = _pack(LAYOUTS[el][0], fields, LAYOUTS[el][1])
    elif el == 3:
        body = struct.pack(ELEMENT3, fields['x'], fields['y'], fields['z'],
                           fields.get('fx', 0.0), fields.get('fy', 0.0), fields.get('fz', 0.0),
                           fields.get('value', 0), fields['type'], fields.get('arg', 0), fields.get('pad', 0))
    elif el == 4:
        body = struct.pack(ELEMENT4, fields['damage'], fields.get('attacker', 0), fields.get('flags', 3),
                           fields['target'], fields.get('weapon', 102), fields.get('kind', 3),
                           fields.get('dx', 0.0), fields.get('dy', 0.0), fields.get('dz', 0.0))
    else:
        raise ValueError('no layout for element %d' % el)
    head = (bytes([0x30, HEADER_LEN + len(body)]) + el.to_bytes(2, 'big')
            + bytes([fields.get('h4', 3)])
            + fields['index'].to_bytes(2, 'big')
            + fields.get('batch', fields['index']).to_bytes(2, 'big')
            + bytes([fields.get('station', 0)])
            + fields.get('h10', 3).to_bytes(4, 'big')
            + fields['clock'].to_bytes(4, 'big')
            + bytes(fields.get('h18', TAIL)))
    return head + body


# Row n of the table at 0x100ead58 (read by 0x2698848): the order in which a weapon with an
# n-step pattern walks through it.
SPREAD_ORDER = {7: [0, 3, 6, 1, 4, 2, 5]}


def spread_serial(shot_number, steps=7):
    """'serial' of the n-th shot of a shooter: (pattern step << 4) | pattern length."""
    return (SPREAD_ORDER[steps][shot_number % steps] << 4) | steps


def decode_ack(rec):
    """`30 07 <element:2> 04 <index:2>`"""
    if len(rec) != 7 or rec[0] != 0x30 or rec[4] != 4:
        raise ValueError('not an event ack')
    return {'element': int.from_bytes(rec[2:4], 'big'), 'index': int.from_bytes(rec[5:7], 'big')}


def encode_ack(element, index):
    return bytes([0x30, 7]) + element.to_bytes(2, 'big') + b'\x04' + index.to_bytes(2, 'big')


def clone_records(path):
    """Yield (time, direction, clone header, record) for every Clone record in a capture log."""
    import zlib
    from parse import packets, messages
    for t, d, peer, b in packets(path):
        if ':2676' in peer:
            continue
        for m in messages(b)[1]:
            if m['ptype'] != 0x2400:
                continue
            p = m['payload']
            i = p.find(b'\x78\x01')
            j = p.rfind(b'\x00\x00\xff\xff')
            if i < 0 or j < 0:
                continue
            try:
                z = zlib.decompressobj().decompress(p[i:j + 4])
            except Exception:
                continue
            o = 0
            while o + 2 <= len(z) and z[o + 1] >= 2:
                yield t, d, p[:i], z[o:o + z[o + 1]]
                o += z[o + 1]


if __name__ == '__main__':
    import sys, gzip, collections, tempfile, os
    total = bad = 0
    count = collections.Counter()
    for path in sys.argv[1:]:
        if path.endswith('.gz'):
            tmp = tempfile.NamedTemporaryFile(delete=False)
            tmp.write(gzip.open(path).read()); tmp.close(); src = tmp.name
        else:
            src = path
        for t, d, h, r in clone_records(src):
            if r[0] != 0x30 or len(r) < HEADER_LEN or int.from_bytes(r[2:4], 'big') not in (1, 2, 3, 4):
                continue
            if not 0xd1 <= h[-1] <= 0xd8:
                continue
            f = decode(r)
            total += 1
            count[(d, f['element'], len(r))] += 1
            if encode(f) != r:
                bad += 1
        if src != path:
            os.unlink(src)
    print('records', total, 'mismatches', bad)
    for k in sorted(count):
        print(' ', k, count[k])
