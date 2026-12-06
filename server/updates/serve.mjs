#!/usr/bin/env node
// Minimal static server for dist/ (development, and inside the server pod).
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = process.env.UPDATES_ROOT ?? path.join(path.dirname(fileURLToPath(import.meta.url)), "dist");
const host = process.env.HOST ?? "127.0.0.1";
const port = Number(process.env.PORT ?? 8790);
const types = { ".json": "application/json", ".zip": "application/zip" };

http
  .createServer((req, res) => {
    const rel = decodeURIComponent(new URL(req.url, "http://x").pathname);
    const file = path.normalize(path.join(root, rel));
    if (!file.startsWith(root + path.sep) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) {
      res.writeHead(404).end("not found");
      return;
    }
    res.writeHead(200, {
      "content-type": types[path.extname(file)] ?? "application/octet-stream",
      "content-length": fs.statSync(file).size,
      "cache-control": "no-store",
    });
    fs.createReadStream(file).pipe(res);
    console.log(`${req.method} ${rel}`);
  })
  .listen(port, host, () => console.log(`serving ${root} at http://${host}:${port}/manifest.json`));
