// Placeholder armory for the mock: simple shapes with initials, drawn here. The real app
// reads the game's own pictures from the player's dump; none of them are bundled.
import type { ArmoryView, Catalog } from "../generated";
import { SUB_ABILITIES } from "../generated";

const PALETTE = ["#c6f432", "#6d4cff", "#ff7a59", "#2ec4b6", "#f7b32b", "#e84a8a", "#4ea8de", "#9b5de5"];

function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
}

/** "Splattershot Jr." -> "SJ". */
export function initials(name: string): string {
  const words = name.replace(/[^A-Za-z0-9 ]/g, " ").split(/\s+/).filter(Boolean);
  const letters = words.length > 1 ? words.slice(0, 2).map((w) => w[0]) : [...(words[0] ?? "?").slice(0, 2)];
  return letters.join("").toUpperCase();
}

type Shape = "weapon" | "sub" | "special" | "head" | "clothes" | "shoes" | "ability";

const SHAPES: Record<Shape, string> = {
  weapon: '<rect x="8" y="22" width="40" height="20" rx="6"/><rect x="44" y="27" width="14" height="10" rx="3"/><rect x="16" y="38" width="10" height="16" rx="3"/>',
  sub: '<circle cx="32" cy="34" r="20"/><rect x="28" y="8" width="8" height="10" rx="2"/>',
  special: '<path d="M32 6l7 17 18 1-14 11 5 18-16-10-16 10 5-18L7 24l18-1z"/>',
  head: '<path d="M10 40a22 22 0 0 1 44 0z"/><rect x="6" y="40" width="52" height="7" rx="3"/>',
  clothes: '<path d="M22 10l-14 8 6 12 6-3v27h24V27l6 3 6-12-14-8c-2 5-6 7-10 7s-8-2-10-7z"/>',
  shoes: '<path d="M8 44V26c6 0 10 2 12 6l10 4c10 2 24 2 26 8v6H8z"/>',
  ability: '<path d="M32 6l22 13v26L32 58 10 45V19z"/>',
};

/** An original placeholder picture: a shape for the kind of item, coloured per name, with initials. */
export function placeholderPicture(kind: Shape, name: string): string {
  const fill = PALETTE[hash(name) % PALETTE.length];
  const text = initials(name);
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">` +
    `<g fill="${fill}" stroke="#0a0910" stroke-width="2.5" stroke-linejoin="round">${SHAPES[kind]}</g>` +
    `<text x="32" y="${kind === "head" ? 37 : 38}" text-anchor="middle" font-family="system-ui,sans-serif" font-size="15" font-weight="700" fill="#0a0910">${text}</text>` +
    `</svg>`;
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
}

/** A ready armory covering every item in `catalog`, with placeholder pictures. */
export function mockArmory(catalog: Catalog): ArmoryView {
  const weapons: ArmoryView["weapons"] = {};
  for (const w of catalog.weapons) {
    weapons[w.id] = {
      main: placeholderPicture("weapon", w.name),
      sub: placeholderPicture("sub", w.sub),
      special: placeholderPicture("special", w.special),
    };
  }
  const slot = (kind: "head" | "clothes" | "shoes") =>
    Object.fromEntries(catalog.gear[kind].map((g) => [g.id, placeholderPicture(kind, g.name)]));
  const abilityNames = new Set<string>([...SUB_ABILITIES, ...Object.values(catalog.gear).flat().map((g) => g.ability)]);
  return {
    state: "ready",
    message: null,
    weapons,
    gear: { head: slot("head"), clothes: slot("clothes"), shoes: slot("shoes") },
    abilities: Object.fromEntries([...abilityNames].map((n) => [n, placeholderPicture("ability", n)])),
    missing: [],
    // The real colours come from the dump; the UI shows neutral swatches without them.
    skinTones: null,
    eyeColors: null,
    character: null,
  };
}

/** The armory before (or without) a readable dump. */
export function emptyArmory(state: ArmoryView["state"], message: string | null = null): ArmoryView {
  return {
    state, message, weapons: {}, gear: { head: {}, clothes: {}, shoes: {} }, abilities: {}, missing: [],
    skinTones: null, eyeColors: null, character: null,
  };
}
