// Points the served update files at this server:
//  - manifest.json: the game proxy players' emulators use
//  - launcher/latest.json: absolute download URLs (Tauri requires them)
import fs from "node:fs";
import path from "node:path";

const [dir, proxy, base] = process.argv.slice(2);
const manifestFile = path.join(dir, "manifest.json");
const m = JSON.parse(fs.readFileSync(manifestFile, "utf8"));
m.network.proxyServer = proxy;
fs.writeFileSync(manifestFile, JSON.stringify(m, null, 2));

const feedFile = path.join(dir, "launcher", "latest.json");
if (fs.existsSync(feedFile) && base) {
  const feed = JSON.parse(fs.readFileSync(feedFile, "utf8"));
  for (const p of Object.values(feed.platforms)) p.url = new URL(p.url, new URL("launcher/", base)).href;
  fs.writeFileSync(feedFile, JSON.stringify(feed, null, 2));
}
