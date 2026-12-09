// The character preview in the Look row: the player's character in 3D, wearing the chosen
// gear, with the chosen skin tone and eye colour. The models are converted from the player's
// own dump (see `armory.character` and `armory.model`); until they exist, or if WebGL isn't
// available, it shows a placeholder. Drag to turn the character.
import { useEffect, useMemo, useRef, useState } from "react";
import type { ArmoryModelRequest } from "@inkwell/splatoon";
import { useArmoryModels, type UseArmory } from "@inkwell/splatoon/react";
import { Splat, cx } from "./inkwell/react";
import type { CharacterScene } from "./characterScene";

export interface CharacterPreviewProps {
  armory: UseArmory;
  /** 0 girl, 1 boy. */
  gender: number;
  /** "#rrggbb", or null when unknown. */
  skin: string | null;
  eyes: string | null;
  /** The worn gear: catalog keys (or ids as strings). */
  gear: { head: string; clothes: string; shoes: string };
  className?: string;
}

export function CharacterPreview({ armory, gender, skin, eyes, gear, className }: CharacterPreviewProps) {
  const character = armory.character ? (gender === 1 ? armory.character.boy : armory.character.girl) : null;
  const requests = useMemo<ArmoryModelRequest[] | null>(
    () =>
      character
        ? (["head", "clothes", "shoes"] as const).map((kind) => ({ kind, key: gear[kind], gender, onCharacter: true }))
        : null,
    [character, gear.head, gear.clothes, gear.shoes, gender],
  );
  const models = useArmoryModels(requests);

  const host = useRef<HTMLDivElement>(null);
  const [scene, setScene] = useState<CharacterScene | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);

  // Create the scene once there's a character to show (three.js downloads only then).
  const hasCharacter = !!character;
  useEffect(() => {
    if (!hasCharacter || !host.current) return;
    let live = true;
    let made: CharacterScene | null = null;
    void import("./characterScene")
      .then(({ CharacterScene }) => {
        if (!live || !host.current) return;
        made = new CharacterScene(host.current);
        made.onState = (busy, error) => {
          setLoading(busy);
          setFailed(error !== null);
          if (error) console.warn("character preview:", error);
        };
        setFailed(false);
        setScene(made);
      })
      .catch((e) => {
        console.warn("character preview unavailable:", e);
        if (live) setFailed(true);
      });
    return () => {
      live = false;
      made?.dispose();
      setScene(null);
    };
  }, [hasCharacter]);

  // Wait for the gear lookups so the character doesn't appear undressed for a moment.
  const urls = useMemo(
    () => (character && !models.loading ? [character, ...models.urls.filter((u): u is string => !!u)] : null),
    [character, models.loading, models.urls],
  );
  useEffect(() => {
    if (scene && urls) void scene.set({ urls, skin, eyes });
  }, [scene, urls, skin, eyes]);

  const show3d = !!scene && !failed;
  return (
    <div
      data-slot="character-preview"
      className={cx("relative overflow-hidden rounded-md bg-surface-sunken text-center text-[11px] text-ink-muted", className)}
    >
      <div ref={host} className={cx("absolute inset-0 cursor-grab active:cursor-grabbing", !show3d && "invisible")}
        role="img" aria-label={`Your character${gender === 1 ? " (boy)" : " (girl)"}`} />
      {!show3d ? (
        <div className="absolute inset-0 grid place-items-center">
          <div className="grid justify-items-center gap-1 p-2">
            <Splat size={40} seed={gender === 1 ? 11 : 5} tone="violet" className={cx(character && !failed && "animate-pulse")} />
            <span>{gender === 1 ? "Boy" : "Girl"}</span>
          </div>
        </div>
      ) : loading || models.loading ? (
        <span className="absolute bottom-1.5 left-0 right-0">Dressing…</span>
      ) : null}
    </div>
  );
}
