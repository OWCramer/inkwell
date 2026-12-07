"""Build the loadout catalog (weapon and gear IDs and English names) from a Splatoon dump.

    python3 tools/gamedata/catalog.py Splatoon.wua > server/updates/catalog.json
    python3 tools/gamedata/catalog.py GAME_FOLDER UPDATE_FOLDER > server/updates/catalog.json

Takes a .wua, or extracted folders (code/content/meta); with several, later ones win.

Reads only tables and names (Mush/*.byaml, CommonMsg_USen); nothing else from the
game is copied. If the archive holds the update (v288), its files win over the base game.
Needs: pip install zstandard
"""
import json, re, sys, os
sys.path.insert(0, os.path.dirname(__file__))
from wua import Wua
from sarc import sarc
from byml import byml
from msbt import msbt

# The game only has Japanese names for these; ours, in index order.
# The game has 7 skin tones, lightest to darkest (its text only names 6 leftovers from development).
SKIN = ["Tone 1 (lightest)", "Tone 2", "Tone 3", "Tone 4", "Tone 5", "Tone 6", "Tone 7 (darkest)"]
EYES = ["Brown", "Pink", "Blue", "Orange", "Green", "Black", "Yellow"]  # 茶 ピンク 青 橙 緑 黒 黄

def latest(files, suffix):
    best = None
    for p in files:
        m = re.match(r"([0-9a-fA-F]{16})_v(\d+)/" + re.escape(suffix) + "$", p)
        if m and (best is None or int(m.group(2)) > best[0]):
            best = (int(m.group(2)), p)
    if not best:
        sys.exit(f"{suffix} not found in the dump")
    return best[1], best[0]

def folder_version(root):
    xml = open(os.path.join(root, "code", "app.xml"), encoding="utf-8").read()
    return int(re.search(r"<title_version[^>]*>([0-9A-Fa-f]+)<", xml).group(1), 16)

def opener(path):
    """A function: path suffix (e.g. content/Pack/Static.pack) -> (bytes, title version) or None."""
    if os.path.isdir(path):
        version = folder_version(path)
        def load(suffix):
            f = os.path.join(path, *suffix.split("/"))
            return (open(f, "rb").read(), version) if os.path.isfile(f) else None
        return load
    w = Wua(path); files = w.files()
    def load(suffix):
        if not any(p.endswith("/" + suffix) for p in files):
            return None
        p, v = latest(files, suffix); o, s = files[p]; return w.read(o, s), v
    return load

def main(*paths):
    sources = [opener(p) for p in paths]
    def load(suffix):
        for src in reversed(sources):
            got = src(suffix)
            if got:
                return got
        sys.exit(f"{suffix} not found in the dump")
    static, version = load("content/Pack/Static.pack")
    mush = sarc(static)
    msg = sarc(load("content/Message/CommonMsg_USen.szs")[0])
    names = lambda f: msbt(msg[f])
    skills = names("Gear/GearSkillName.msbt"); brands = names("Gear/GearBrandName.msbt")
    set_names = names("Weapon/WeaponName_Set.msbt")
    sub_names, sp_names = names("Weapon/WeaponName_Sub.msbt"), names("Weapon/WeaponName_Special.msbt")
    weapons = []
    for x in sorted(byml(mush["Mush/WeaponSet.byaml"]), key=lambda x: x["CatalogueOrder"]):
        weapons.append({"id": x["Id"], "key": x["Name"], "name": set_names.get(x["Name"], x["Name"]),
                        "main": x["Main"], "sub": sub_names.get(x["Sub"], x["Sub"]),
                        "special": sp_names.get(x["Special"], x["Special"])})
    gear = {}
    for kind, short in (("Head", "head"), ("Clothes", "clothes"), ("Shoes", "shoes")):
        gn = names(f"Gear/GearName_{kind}.msbt"); out = []
        for x in sorted(byml(mush[f"Mush/GearInfo_{kind}.byaml"]), key=lambda x: x["CatalogueOrder"]):
            if x.get("HowToGet") == "cImpossible":
                continue
            out.append({"id": x["Id"], "key": x["Name"], "name": gn.get(x["Name"], x["Name"]),
                        "brand": brands.get(x["Brand"], x["Brand"]),
                        "ability": skills.get(x["Skill0"], x["Skill0"]), "rarity": x.get("Rarity", 0)})
        gear[short] = out
    json.dump({"gameVersion": version, "weapons": weapons, "gear": gear,
               "skinTones": SKIN, "eyeColors": EYES}, sys.stdout, indent=1, ensure_ascii=False)
    print()

if __name__ == "__main__":
    main(*sys.argv[1:])
