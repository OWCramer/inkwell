// Loadout: weapon, gear (with sub abilities) and look, saved into the game before each launch.
import { invoke } from "@tauri-apps/api/core";

type GearPick = { id: number; subs: [number, number, number] };
type Loadout = {
  weapon: number;
  head: GearPick;
  clothes: GearPick;
  shoes: GearPick;
  gender: number;
  skin: number;
  eyes: number;
};
type Weapon = { id: number; name: string; sub: string; special: string };
type Gear = { id: number; name: string; brand: string; ability: string };
type Catalog = {
  weapons: Weapon[];
  gear: { head: Gear[]; clothes: Gear[]; shoes: Gear[] };
  skinTones: string[];
  eyeColors: string[];
};
type View = { loadout: Loadout; catalog: Catalog | null; subAbilities: string[] };

const SLOTS = [
  ["head", "Headgear"],
  ["clothes", "Clothing"],
  ["shoes", "Shoes"],
] as const;

let current: Loadout | null = null;

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K,
  props: { className?: string; textContent?: string; value?: string } = {},
): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (props.className) e.className = props.className;
  if (props.textContent !== undefined) e.textContent = props.textContent;
  if (props.value !== undefined) (e as HTMLOptionElement).value = props.value;
  return e;
}

function select(options: [number, string][], value: number, onChange: (v: number) => void, label: string) {
  const s = el("select");
  s.setAttribute("aria-label", label);
  for (const [v, text] of options) s.append(el("option", { value: String(v), textContent: text }));
  // Keep a saved value that the catalog doesn't list (e.g. an item from a newer game update).
  if (!options.some(([v]) => v === value)) s.append(el("option", { value: String(value), textContent: `#${value}` }));
  s.value = String(value);
  s.addEventListener("change", () => onChange(Number(s.value)));
  return s;
}

function field(label: string, ...controls: HTMLElement[]) {
  const row = el("div", { className: "lo-row" });
  row.append(el("span", { className: "lo-label", textContent: label }), ...controls);
  return row;
}

async function save(onError: (msg: string) => void) {
  if (!current) return;
  try {
    await invoke("set_loadout", { loadout: current });
  } catch (e) {
    onError(String(e));
  }
}

export async function renderLoadout(root: HTMLElement, onError: (msg: string) => void) {
  const view = await invoke<View>("get_loadout").catch(() => null);
  root.replaceChildren();
  if (!view) return;
  if (!view.catalog) {
    root.append(el("p", { className: "muted", textContent: "Your loadout options appear once you've connected." }));
    return;
  }
  const { catalog } = view;
  const l = (current = view.loadout);
  const commit = () => save(onError);

  const weapon = catalog.weapons.find((w) => w.id === l.weapon);
  const kit = el("div", { className: "lo-kit", textContent: weapon ? `${weapon.sub} · ${weapon.special}` : "" });
  root.append(
    field(
      "Weapon",
      select(
        catalog.weapons.map((w) => [w.id, w.name]),
        l.weapon,
        (v) => {
          l.weapon = v;
          const w = catalog.weapons.find((x) => x.id === v);
          kit.textContent = w ? `${w.sub} · ${w.special}` : "";
          commit();
        },
        "Weapon",
      ),
      kit,
    ),
  );

  const subs: [number, string][] = view.subAbilities.map((name, i) => [i, name]);
  for (const [slot, label] of SLOTS) {
    const pick = l[slot];
    const items = catalog.gear[slot];
    const main = el("div", { className: "lo-kit" });
    const showMain = () => {
      const g = items.find((x) => x.id === pick.id);
      main.textContent = g ? `${g.ability} · ${g.brand}` : "";
    };
    showMain();
    const subRow = el("div", { className: "lo-subs" });
    pick.subs.forEach((s, i) =>
      subRow.append(
        select(subs, s, (v) => {
          pick.subs[i] = v;
          commit();
        }, `${label} sub ability ${i + 1}`),
      ),
    );
    root.append(
      field(
        label,
        select(items.map((g) => [g.id, g.name]), pick.id, (v) => {
          pick.id = v;
          showMain();
          commit();
        }, label),
        main,
        subRow,
      ),
    );
  }

  const look = el("div", { className: "lo-look" });
  look.append(
    select([[0, "Girl"], [1, "Boy"]], l.gender, (v) => { l.gender = v; commit(); }, "Gender"),
    select(catalog.skinTones.map((n, i) => [i, n]), l.skin, (v) => { l.skin = v; commit(); }, "Skin tone"),
    select(catalog.eyeColors.map((n, i) => [i, `${n} eyes`]), l.eyes, (v) => { l.eyes = v; commit(); }, "Eye color"),
  );
  root.append(field("Look", look));
}
