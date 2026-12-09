# @inkwell/splatoon

The Inkwell launcher's backend as a typed TypeScript client, with React hooks and a mock for
designing screens in a plain browser. UI code never calls Tauri directly.

```ts
import { getClient } from "@inkwell/splatoon";                 // plain TypeScript
import { useStatus, usePlay } from "@inkwell/splatoon/react";  // React
import { createMockClient } from "@inkwell/splatoon/mock";     // fake backend
```

## React

```tsx
function PlayButton() {
  const { play, canPlay, label, reason } = usePlay();
  return <button disabled={!canPlay} title={reason ?? ""} onClick={play}>{label}</button>;
}
```

| Hook | Gives you |
| --- | --- |
| `useStatus()` | `status` (null until loaded), `refresh`, `refreshing`, `error` |
| `useSetup()` | `steps` (game, update, account, content: title, detail, done, button), `chooseGame`, `chooseUpdate` |
| `usePlay()` | `play`, `canPlay`, `label` ("Play" / "Update & Play" / "Playing"), `reason` it's disabled, `running`, `error` |
| `useProgress()` | current `progress` event, `fraction` (0..1, or null for an indeterminate bar), `active` |
| `useAccount()` | `account`, `signIn`, `signUp`, `playAsGuest`, `signOut`, `importWiiU` |
| `useLoadout()` | `loadout`, `catalog`, `weapon`, `gear(slot)`, `setWeapon`, `setGear`, `setSub`, `update`; changes show at once and save in the background |
| `useArmory()` | pictures from the player's dump: `weapon(id)` (`main`, `sub`, `special`), `gear(slot, id)`, `ability(name)`, `skinTones`, `eyeColors`, `character`, `state` |
| `useGraphics()` / `useControls()` | `view`, `settings`, `save.run(settings)` |
| `useLauncherUpdate()` | `available` launcher update, `install` |
| `useBackendEvent(event, fn)` | raw backend events (`progress`, `game-exited`) |

Actions (`signIn`, `chooseGame`, `save`, …) are `{ run, pending, error, clearError }`. `run` never
throws; a failure shows up in `error`, a `SplatoonError` whose message is written for players.

Status is shared: any command that changes it updates every component using it.

## Armory pictures

Weapon, sub, special, gear and ability pictures come from the player's own game dump; the
launcher never ships any. The first `armory.get()` (`get_armory`) starts reading them in the
background and answers `state: "extracting"`; an `armory` event follows, and after that they
come from a cache in the app's data folder (`armory/<key>/`), rebuilt only when the dump or
update changes. `useArmory()` refetches on that event and when the game or update changes.

```tsx
function WeaponPicture({ id }: { id: number }) {
  const { weapon, state } = useArmory();
  const { main, sub, special } = weapon(id);   // URLs, or null when there's no picture
  return main ? <img src={main} alt="" /> : <Placeholder busy={state === "extracting"} />;
}
```

URLs use the `armory://` scheme (`http://armory.localhost/` on Windows) and load in the app's
webview only. `gear(slot, id)` is keyed by the catalog's gear id, `ability(name)` by the
English name the catalog and `SUB_ABILITIES` use. `skinTones` / `eyeColors` ("#rrggbb", indexed
like the catalog's names) and `character` (3D previews) are null until known: show stand-ins.
`view.missing` lists items the dump has no picture for.

The mock draws its own placeholder shapes with initials (`placeholderPicture`), never game
art. `createMockClient({ armory: "ready" | "extracting" | "unavailable", armoryTakes })`.

## Armory models

3D models (glTF binary, `.glb`) of the character, gear, weapons, subs and specials are converted
from the dump too, on first request, and cached. `armory.character` has the girl and boy models;
`armory.model({ kind, key, gender, onCharacter })` (`get_armory_model`) returns one item's URL,
where `key` is the catalog's `key` (or an id as a string), and `onCharacter: true` poses gear to
fit the character model so both go in the same scene. `useArmoryModels(requests)` loads several
at once and gives null for items without a model (Bubbler, Bomb Rush, Echolocator).

```tsx
const { character } = useArmory();
const { urls } = useArmoryModels(character ? [{ kind: "head", key: "CAP000", gender: 0, onCharacter: true }] : null);
```

The character's materials are named so the look can be recoloured without reconverting:
`Skin` and `SkinEyelid` take the skin tone, `EyeIris` the eye colour (set the material's base
colour to the `skinTones` / `eyeColors` hex). The launcher's viewer is `src/CharacterPreview.tsx`.

The mock has no models. To work on 3D in a browser, convert some from your own dump, serve the
folder locally (laid out like the cache: `character/girl.glb`, `models/on-girl/head_CAP000.glb`,
optional `palette.json`) and pass `createMockClient({ models: "http://127.0.0.1:8799" })`, or
`?models=` in the launcher's dev page.

## Designing without the app

```tsx
import { SplatoonProvider } from "@inkwell/splatoon/react";
import { createMockClient } from "@inkwell/splatoon/mock";

const client = createMockClient({ scenario: "needsUpdate" });
root.render(<SplatoonProvider client={client}><App /></SplatoonProvider>);
```

Scenarios: `fresh`, `needsUpdate`, `ready`, `signedIn`, `offline`. Options: `latency`, `slowness`
(0 = instant downloads), `gameRunsFor`, `failures` (e.g. `{ sign_in: "Wrong password" }`), and
`pickFile` to control what the file pickers return. Play streams progress events and the
pretend game closes after `gameRunsFor` ms, like the real one.

Inside the Tauri app, leave out the provider: the hooks use the real backend.

## Types

`src/generated/` comes from the Rust code. After changing a type the front end sees, run
`cargo test export_bindings` in `launcher/src-tauri` (and add new files to `generated/index.ts`).
Game lists (sub abilities, GamePad and controller inputs) are generated the same way, in
`constants.ts`.

## Without React

```ts
const client = getClient();
client.status.subscribe(() => render(client.status.get()));
await client.refresh();
await client.update.choose();
await client.play();
```
