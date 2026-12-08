#!/usr/bin/env python3
"""extract_stages.py: write the bots' stage data file from your own copy of the game.

    python extract_stages.py --wua Splatoon.wua --update "<titles dir>/0005000e10176900" \
        --out bots-stages.bin

Reads every battle stage (Map/Fld_*_Vss in the update's Pack/Static.pack, collision from
Model/Fld_*.szs) and keeps only what the bots use: collision triangles with their flags and the
respawn points (stagefile.py describes the layout). The result is game data: copy it to the
server's /data/bots/stages.bin, never into the repository or the server image.

Needs zstandard (reading the .wua).
"""
import argparse, os, sys, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stagefile


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--wua', required=True, help='the game (.wua)')
    ap.add_argument('--update', help='the game update directory (holds content/Pack/Static.pack)')
    ap.add_argument('--out', required=True)
    ap.add_argument('--stage', action='append', help='only this stage (repeatable), e.g. Fld_Pivot00')
    a = ap.parse_args()
    import stage as stagelib
    from formats import sarc
    game = stagelib.GameFiles(a.wua, a.update)
    static = sarc.sarc(stagelib._unyaz(game.read('content/Pack/Static.pack')))
    names = sorted(n[4:-8] for n in static.keys() if n.startswith('Map/Fld_') and n.endswith('_Vss.szs'))
    if a.stage: names = [n for n in names if n in a.stage]
    out = {}; failed = []
    for name in names:
        t = time.time()
        try:
            st = stagelib.Stage(game, name)
        except Exception as e:
            failed.append(name); print('%-18s FAILED: %r' % (name, e)); continue
        out[name] = (st.triangles, st.respawns)
        print('%-18s %6d triangles, %d respawn points (%.1f s)' % (name, len(st.triangles), len(st.respawns), time.time() - t))
    if not out: sys.exit('no stage could be read')
    stagefile.write(a.out, out)
    print('wrote %s: %d stages, %d bytes%s' % (a.out, len(out), os.path.getsize(a.out), '; FAILED: ' + ', '.join(failed) if failed else ''))
    sys.exit(1 if failed else 0)


if __name__ == '__main__':
    main()
