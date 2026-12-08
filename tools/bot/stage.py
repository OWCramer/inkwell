"""Stage data for bots, read from the player's own game files (never shipped).

    python3 stage.py <game.wua> <update dir> Fld_Pivot00    # prints spawns and floor stats

The base game's Model/Fld_<stage>.szs holds the collision (.kcl); the update's
Pack/Static.pack holds Map/Fld_<stage>_Vss.szs, the Versus layout (respawn points, objects).
Files in the update override the base game.
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from formats import wua, sarc, byml
import kcl

def _unyaz(d): return sarc.yaz0(d) if d[:4] == b'Yaz0' else d

class GameFiles:
    def __init__(self, wua_path, update_dir=None):
        self.w = wua.Wua(wua_path); self.files = self.w.files(); self.update = update_dir
    def read(self, rel):  # rel like 'content/Model/Fld_Pivot00.szs'
        if self.update:
            p = os.path.join(self.update, rel)
            if os.path.exists(p): return open(p, 'rb').read()
        for name, (o, s) in self.files.items():
            if name.endswith('_v0/' + rel): return self.w.read(o, s)
        raise FileNotFoundError(rel)

class Stage:
    def __init__(self, game, name):
        model = sarc.sarc(_unyaz(game.read(f'content/Model/{name}.szs')))
        self.triangles = kcl.load(model[f'{name}.kcl'])
        self.ground = kcl.Ground(self.triangles)
        static = sarc.sarc(_unyaz(game.read('content/Pack/Static.pack')))
        layout = sarc.sarc(_unyaz(static[f'Map/{name}_Vss.szs']))
        self.layout = byml.byml(layout[f'{name}_Vss.byaml'])
        self.respawns = [
            {'team': o.get('Team'), 'pos': tuple(o['Translate'][k] for k in 'XYZ'), 'rot_y': o['Rotate']['Y']}
            for o in self.layout['Objs'] if o.get('UnitConfigName') == 'RespawnPos'
        ]

if __name__ == '__main__':
    st = Stage(GameFiles(sys.argv[1], sys.argv[2]), sys.argv[3])
    print(len(st.triangles), 'triangles')
    for r in st.respawns:
        x, y, z = r['pos']; f = st.ground.floor_below(x, y + 5, z)
        print('respawn team', r['team'], tuple(round(v, 1) for v in r['pos']), 'floor', f and round(f[0], 1))
