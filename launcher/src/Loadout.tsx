// Loadout: weapon, gear (with sub abilities) and look, saved into the game before each launch.
// Every change saves at once in the background. Pictures come from the player's own dump
// (useArmory); until they're read, each picture shows a splat.
import type { ReactNode } from "react";
import { useArmory, type UseArmory, type UseLoadout } from "@inkwell/splatoon/react";
import { GEAR_SLOTS, type GearSlot } from "@inkwell/splatoon";
import { Select, Splat, cx } from "./inkwell/react";
import { CharacterPreview } from "./CharacterPreview";

const SLOT_LABELS: Record<GearSlot, string> = { head: "Headgear", clothes: "Clothing", shoes: "Shoes" };

/** A select over [value, text] pairs. A saved value the list lacks (say, from a newer game
 *  update) is kept and shown as #id. */
function Pick({ options, value, onChange, label, className }: {
  options: [number, string][]; value: number; onChange: (v: number) => void; label: string; className?: string;
}) {
  const known = options.some(([v]) => v === value);
  return (
    <Select aria-label={label} value={String(value)} onChange={(e) => onChange(Number(e.target.value))} className={cx("min-w-0", className)}>
      {options.map(([v, text]) => <option key={v} value={v}>{text}</option>)}
      {known ? null : <option value={value}>#{value}</option>}
    </Select>
  );
}

/** One picture from the armory, in a sunken tile. Without one: a splat (pulsing while the
 *  pictures are being read). Decorative: the text next to it says what it is. */
function Pic({ src, size, seed, armory, className }: {
  src: string | null; size: number; seed: number; armory: UseArmory; className?: string;
}) {
  return (
    <span
      className={cx("grid shrink-0 place-items-center overflow-hidden rounded-md bg-surface-sunken", className)}
      style={{ width: size, height: size }}
    >
      {src ? (
        <img src={src} alt="" width={size} height={size} draggable={false} className="size-full object-contain" />
      ) : (
        <Splat size={Math.round(size * 0.6)} seed={seed} tone="ink"
          className={cx("opacity-15", armory.state === "extracting" && "animate-pulse")} />
      )}
    </span>
  );
}

/** A small inline icon next to a name; nothing when there's no picture. */
const Icon = ({ src, size = 18 }: { src: string | null; size?: number }) =>
  src ? <img src={src} alt="" width={size} height={size} draggable={false} className="inline-block shrink-0 object-contain" /> : null;

function Row({ label, picture, children }: { label: string; picture: ReactNode; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[48px_1fr] items-start gap-x-3">
      {picture}
      <div className="grid min-w-0 gap-1.5">
        <span className="text-xs font-semibold text-ink-muted">{label}</span>
        {children}
      </div>
    </div>
  );
}

const Kit = ({ children }: { children: ReactNode }) => (
  <div className="flex min-w-0 flex-wrap items-center gap-x-1.5 gap-y-0.5 text-xs text-ink-muted">{children}</div>
);

// Neutral stand-ins until the dump's own colours are known: a light-to-dark ramp for skin
// (the catalog lists tones lightest first) and the plain colour each eye name says.
const SKIN_RAMP = ["#ece9f2", "#d6d1e0", "#bdb6cb", "#a199b3", "#857c99", "#675f7c", "#4a435d"];
const cssColor = (name: string) =>
  typeof CSS !== "undefined" && CSS.supports("color", name.toLowerCase()) ? name.toLowerCase() : "#8a8499";

/** A row of colour swatches; one is chosen. */
function Swatches({ label, names, colors, value, onChange }: {
  label: string; names: string[]; colors: string[]; value: number; onChange: (i: number) => void;
}) {
  return (
    <div role="radiogroup" aria-label={label} className="flex flex-wrap gap-1.5">
      {names.map((name, i) => (
        <button
          key={i}
          type="button"
          role="radio"
          aria-checked={i === value}
          aria-label={name}
          title={name}
          onClick={() => onChange(i)}
          className={cx(
            "size-6 cursor-pointer rounded-full border-2 border-outline outline-offset-2 transition-transform",
            i === value ? "scale-110 outline-2 outline-lime" : "hover:scale-110",
          )}
          style={{ background: colors[i] ?? "#8a8499" }}
        />
      ))}
    </div>
  );
}

/** Two (or a few) mutually exclusive choices as a segmented control. */
function Choice({ label, options, value, onChange }: {
  label: string; options: [number, string][]; value: number; onChange: (v: number) => void;
}) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex w-fit rounded-sm border-2 border-line bg-surface-sunken p-0.5">
      {options.map(([v, text]) => (
        <button
          key={v}
          type="button"
          role="radio"
          aria-checked={v === value}
          onClick={() => onChange(v)}
          className={cx(
            "h-7 cursor-pointer rounded-[4px] px-3 text-[13px] font-semibold",
            v === value ? "bg-violet text-on-violet" : "text-ink-muted hover:text-ink",
          )}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

export function Loadout({ state }: { state: UseLoadout }) {
  const armory = useArmory();
  const { view, loadout, catalog, subAbilities, weapon, gear, setWeapon, setGear, setSub, update } = state;
  if (!view || !loadout) return <p className="mb-2 text-ink-muted">Loading…</p>;
  if (!catalog) return <p className="mb-2 text-ink-muted">Your loadout options appear once you've connected.</p>;

  const subs: [number, string][] = subAbilities.map((name, i) => [i, name]);
  const kit = armory.weapon(loadout.weapon);
  const skinColors = armory.skinTones ?? SKIN_RAMP;
  const eyeColors = armory.eyeColors ?? catalog.eyeColors.map(cssColor);
  return (
    <div className="grid gap-3.5">
      {armory.state === "extracting" ? (
        <p className="text-xs text-ink-muted">Reading pictures from your game files…</p>
      ) : armory.state === "unavailable" && armory.view?.message ? (
        <p className="text-xs text-ink-muted">{armory.view.message}</p>
      ) : null}

      <Row label="Weapon" picture={<Pic src={kit.main} size={48} seed={loadout.weapon} armory={armory} />}>
        <Pick label="Weapon" options={catalog.weapons.map((w) => [w.id, w.name])} value={loadout.weapon} onChange={setWeapon} />
        {weapon ? (
          <Kit>
            <Icon src={kit.sub} size={22} /><span>{weapon.sub}</span>
            <span aria-hidden="true">·</span>
            <Icon src={kit.special} size={22} /><span>{weapon.special}</span>
          </Kit>
        ) : null}
      </Row>

      {GEAR_SLOTS.map((slot) => {
        const pick = loadout[slot];
        const g = gear(slot);
        const label = SLOT_LABELS[slot];
        return (
          <Row key={slot} label={label} picture={<Pic src={armory.gear(slot, pick.id)} size={48} seed={pick.id} armory={armory} />}>
            <Pick label={label} options={catalog.gear[slot].map((x) => [x.id, x.name])} value={pick.id} onChange={(id) => setGear(slot, { id })} />
            {g ? (
              <Kit>
                <Icon src={armory.ability(g.ability)} /><span>{g.ability}</span>
                <span aria-hidden="true">·</span><span>{g.brand}</span>
              </Kit>
            ) : null}
            <div className="grid grid-cols-3 gap-1.5">
              {pick.subs.map((s, i) => (
                <div key={i} className="flex min-w-0 items-center gap-1">
                  <Pic src={armory.ability(subAbilities[s] ?? "")} size={22} seed={s + 1} armory={armory} className="rounded-full" />
                  <Pick label={`${label} sub ability ${i + 1}`} options={subs} value={s} className="flex-1"
                    onChange={(v) => setSub(slot, i as 0 | 1 | 2, v)} />
                </div>
              ))}
            </div>
          </Row>
        );
      })}

      <div className="grid grid-cols-[148px_1fr] gap-x-3">
        <CharacterPreview armory={armory} gender={loadout.gender} className="min-h-[196px]"
          skin={armory.skinTones?.[loadout.skin] ?? null} eyes={armory.eyeColors?.[loadout.eyes] ?? null}
          gear={{
            head: gear("head")?.key ?? String(loadout.head.id),
            clothes: gear("clothes")?.key ?? String(loadout.clothes.id),
            shoes: gear("shoes")?.key ?? String(loadout.shoes.id),
          }} />
        <div className="grid min-w-0 content-start gap-2">
          <span className="text-xs font-semibold text-ink-muted">Look</span>
          <Choice label="Gender" options={[[0, "Girl"], [1, "Boy"]]} value={loadout.gender} onChange={(gender) => update({ gender })} />
          <div className="grid gap-1">
            <span className="text-xs text-ink-muted">Skin tone · {catalog.skinTones[loadout.skin] ?? `#${loadout.skin}`}</span>
            <Swatches label="Skin tone" names={catalog.skinTones} colors={skinColors} value={loadout.skin} onChange={(skin) => update({ skin })} />
          </div>
          <div className="grid gap-1">
            <span className="text-xs text-ink-muted">Eye color · {catalog.eyeColors[loadout.eyes] ?? `#${loadout.eyes}`}</span>
            <Swatches label="Eye color" names={catalog.eyeColors.map((n) => `${n} eyes`)} colors={eyeColors} value={loadout.eyes} onChange={(eyes) => update({ eyes })} />
          </div>
        </div>
      </div>
    </div>
  );
}
