# Inkwell launcher

Tauri app (Rust core in `src-tauri/`, TypeScript UI in `src/`). See the
project README one level up for how it works.

```bash
npm install
npm run tauri dev       # run
npm run tauri build     # build for this OS (CI builds all three: .github/workflows/build.yml)
cd src-tauri && cargo test
```
