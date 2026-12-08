import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { isTauri, setDefaultClient } from "@inkwell/splatoon";
import { App } from "./App";
import "./styles.css";

async function start() {
  // In a plain browser (vite dev without Tauri) run against the pretend backend, so the
  // screens can be worked on anywhere. ?scenario=fresh|needsUpdate|ready|signedIn|offline
  if (!isTauri()) {
    const { createMockClient } = await import("@inkwell/splatoon/mock");
    const scenario = new URLSearchParams(location.search).get("scenario") ?? "ready";
    setDefaultClient(createMockClient({ scenario: scenario as never }));
  }
  createRoot(document.getElementById("root")!).render(
    <StrictMode>
      <App />
    </StrictMode>,
  );
}

void start();
