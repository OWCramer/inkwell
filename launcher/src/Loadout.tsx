// Loadout: weapon, gear (with sub abilities) and look, saved into the game before each launch.
// Every change saves at once in the background.
import type { ReactNode } from "react";
import type { UseLoadout } from "@inkwell/splatoon/react";
import { GEAR_SLOTS, type GearSlot } from "@inkwell/splatoon";
import { Select } from "./inkwell/react";

const SLOT_LABELS: Record<GearSlot, string> = { head: "Headgear", clothes: "Clothing", shoes: "Shoes" };

/** A select over [value, text] pairs. A saved value the list lacks (say, from a newer game
 *  update) is kept and shown as #id. */
function Pick({ options, value, onChange, label }: {
  options: [number, string][]; value: number; onChange: (v: number) => void; label: string;
}) {
  const known = options.some(([v]) => v === value);
  return (
    <Select aria-label={label} value={String(value)} onChange={(e) => onChange(Number(e.target.value))} className="min-w-0">
      {options.map(([v, text]) => <option key={v} value={v}>{text}</option>)}
      {known ? null : <option value={value}>#{value}</option>}
    </Select>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[90px_1fr] gap-x-3">
      <span className="pt-2.5 font-semibold">{label}</span>
      <div className="grid min-w-0 gap-1.5">{children}</div>
    </div>
  );
}

const Kit = ({ children }: { children: ReactNode }) => <div className="text-xs text-ink-muted">{children}</div>;

export function Loadout({ state }: { state: UseLoadout }) {
  const { view, loadout, catalog, subAbilities, weapon, gear, setWeapon, setGear, setSub, update } = state;
  if (!view || !loadout) return <p className="mb-2 text-ink-muted">Loading…</p>;
  if (!catalog) return <p className="mb-2 text-ink-muted">Your loadout options appear once you've connected.</p>;

  const subs: [number, string][] = subAbilities.map((name, i) => [i, name]);
  return (
    <div className="grid gap-3">
      <Row label="Weapon">
        <Pick label="Weapon" options={catalog.weapons.map((w) => [w.id, w.name])} value={loadout.weapon} onChange={setWeapon} />
        <Kit>{weapon ? `${weapon.sub} · ${weapon.special}` : ""}</Kit>
      </Row>

      {GEAR_SLOTS.map((slot) => {
        const pick = loadout[slot];
        const g = gear(slot);
        const label = SLOT_LABELS[slot];
        return (
          <Row key={slot} label={label}>
            <Pick label={label} options={catalog.gear[slot].map((x) => [x.id, x.name])} value={pick.id} onChange={(id) => setGear(slot, { id })} />
            <Kit>{g ? `${g.ability} · ${g.brand}` : ""}</Kit>
            <div className="grid grid-cols-3 gap-1.5">
              {pick.subs.map((s, i) => (
                <Pick key={i} label={`${label} sub ability ${i + 1}`} options={subs} value={s}
                  onChange={(v) => setSub(slot, i as 0 | 1 | 2, v)} />
              ))}
            </div>
          </Row>
        );
      })}

      <Row label="Look">
        <div className="grid grid-cols-3 gap-1.5">
          <Pick label="Gender" options={[[0, "Girl"], [1, "Boy"]]} value={loadout.gender} onChange={(gender) => update({ gender })} />
          <Pick label="Skin tone" options={catalog.skinTones.map((n, i) => [i, n])} value={loadout.skin} onChange={(skin) => update({ skin })} />
          <Pick label="Eye color" options={catalog.eyeColors.map((n, i) => [i, `${n} eyes`])} value={loadout.eyes} onChange={(eyes) => update({ eyes })} />
        </div>
      </Row>
    </div>
  );
}
