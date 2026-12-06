#!/usr/bin/env node
// Builds dist/manifest.json and dist/packs/*.zip from config.json and packs/.
//
//   node build.mjs                       all platforms
//   node build.mjs --platforms macos-x64 only hash some runtime builds (faster)
//
// Runtime builds are referenced at their original URL; the script downloads
// each once into .cache/ only to compute its sha256.
//
// Launcher self-updates: put a CI build's bundles (*.app.tar.gz, *-setup.exe,
// *.AppImage and their .sig files) in launcher/ with launcher/release.json
// ({"version": "0.2.0", "notes": "..."}); they go to dist/launcher/ with a
// Tauri latest.json. Its URLs are relative; the server makes them absolute.
import { createHash } from "node:crypto";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const dist = path.join(here, "dist");
const cache = path.join(here, ".cache");
const args = process.argv.slice(2);
const only = args.includes("--platforms") ? args[args.indexOf("--platforms") + 1].split(",") : null;

const sha256 = (file) => createHash("sha256").update(fs.readFileSync(file)).digest("hex");

async function hashRemote(url) {
  fs.mkdirSync(cache, { recursive: true });
  const file = path.join(cache, createHash("sha1").update(url).digest("hex"));
  if (!fs.existsSync(file)) {
    process.stdout.write(`downloading ${url} … `);
    const res = await fetch(url);
    if (!res.ok) throw new Error(`${url}: HTTP ${res.status}`);
    fs.writeFileSync(file + ".part", Buffer.from(await res.arrayBuffer()));
    fs.renameSync(file + ".part", file);
    console.log("done");
  }
  return sha256(file);
}

const config = JSON.parse(fs.readFileSync(path.join(here, "config.json"), "utf8"));
fs.rmSync(dist, { recursive: true, force: true });
fs.mkdirSync(path.join(dist, "packs"), { recursive: true });

const platforms = {};
for (const [key, build] of Object.entries(config.runtime.platforms)) {
  if (only && !only.includes(key)) continue;
  platforms[key] = { ...build, sha256: await hashRemote(build.url) };
}

const packs = [];
const packsDir = path.join(here, "packs");
for (const id of fs.readdirSync(packsDir).sort()) {
  const dir = path.join(packsDir, id);
  if (!fs.statSync(dir).isDirectory()) continue;
  if (!fs.existsSync(path.join(dir, "rules.txt"))) throw new Error(`pack ${id} has no rules.txt`);
  const meta = JSON.parse(fs.readFileSync(path.join(dir, "pack.json"), "utf8"));
  const zipName = `${id}-${meta.version}.zip`;
  const zipPath = path.join(dist, "packs", zipName);
  // -X: no extra file attributes; exclude pack.json (launcher metadata, not part of the pack)
  execFileSync("zip", ["-q", "-r", "-X", zipPath, ".", "-x", "pack.json", "-x", ".*"], { cwd: dir });
  packs.push({ id, name: meta.name, version: meta.version, description: meta.description ?? "", url: `packs/${zipName}`, sha256: sha256(zipPath) });
}

// --- launcher self-update feed ---
const launcherDir = path.join(here, "launcher");
const release = path.join(launcherDir, "release.json");
if (fs.existsSync(release)) {
  const rel = JSON.parse(fs.readFileSync(release, "utf8"));
  const out = path.join(dist, "launcher");
  fs.mkdirSync(out, { recursive: true });
  const files = fs.readdirSync(launcherDir);
  const pick = (re) => files.find((f) => re.test(f) && files.includes(f + ".sig"));
  const targets = {
    "darwin-aarch64": pick(/\.app\.tar\.gz$/),
    "darwin-x86_64": pick(/\.app\.tar\.gz$/),
    "windows-x86_64": pick(/-setup\.exe$/),
    "linux-x86_64": pick(/\.AppImage$/),
  };
  const feed = { version: rel.version, notes: rel.notes ?? "", pub_date: new Date().toISOString(), platforms: {} };
  for (const [target, file] of Object.entries(targets)) {
    if (!file) continue;
    fs.copyFileSync(path.join(launcherDir, file), path.join(out, file));
    feed.platforms[target] = {
      url: encodeURIComponent(file),
      signature: fs.readFileSync(path.join(launcherDir, file + ".sig"), "utf8").trim(),
    };
  }
  fs.writeFileSync(path.join(out, "latest.json"), JSON.stringify(feed, null, 2));
  console.log(`wrote dist/launcher/latest.json (${rel.version}: ${Object.keys(feed.platforms).join(", ")})`);
}

const manifest = {
  schema: 1,
  network: config.network,
  runtime: { ...config.runtime, platforms },
  game: config.game,
  packs,
  news: config.news ?? [],
};
fs.writeFileSync(path.join(dist, "manifest.json"), JSON.stringify(manifest, null, 2));
console.log(`wrote dist/manifest.json (${Object.keys(platforms).length} runtime builds, ${packs.length} packs)`);

// Loadout catalog (weapon/gear IDs and names), made by tools/gamedata/catalog.py from a dump.
if (fs.existsSync(path.join(here, "catalog.json"))) {
  fs.copyFileSync(path.join(here, "catalog.json"), path.join(dist, "catalog.json"));
  console.log("copied catalog.json");
}
