import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { isTauri, setDefaultClient } from "@inkwell/splatoon";
import { App } from "./App";
import "./styles.css";

async function start() {
  // In a plain browser (vite dev without Tauri) run against the pretend backend, so the
  // screens can be worked on anywhere. ?scenario=fresh|needsUpdate|ready|signedIn|offline
  // ?models=<url> loads 3D models you converted from your own dump and serve locally (see
  // MockOptions.models); without it the character preview shows its placeholder.
  if (!isTauri()) {
    const { createMockClient } = await import("@inkwell/splatoon/mock");
    const params = new URLSearchParams(location.search);
    const scenario = params.get("scenario") ?? "ready";
    setDefaultClient(createMockClient({ scenario: scenario as never, models: params.get("models") ?? undefined }));
  }
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

void start();
