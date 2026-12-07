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
| `useGraphics()` / `useControls()` | `view`, `settings`, `save.run(settings)` |
| `useLauncherUpdate()` | `available` launcher update, `install` |
| `useBackendEvent(event, fn)` | raw backend events (`progress`, `game-exited`) |

Actions (`signIn`, `chooseGame`, `save`, …) are `{ run, pending, error, clearError }`. `run` never
throws; a failure shows up in `error`, a `SplatoonError` whose message is written for players.

Status is shared: any command that changes it updates every component using it.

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
