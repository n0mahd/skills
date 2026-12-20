# Toolchains, Languages & Migration Playbook for Parallel-Agent Density

## 1. In-Place Toolchain Upgrades (Keep Your Language, Cut RAM & Disk)

### TypeScript / JavaScript
Legacy Node-based dev loops (`tsc`, `eslint`, `prettier`, `jest`, `npm`) spawn single-threaded V8 heaps per worktree (1–3 GB RAM each). Modern Rust/Go/Zig replacements cut memory by ~60–75% and speed up checks 4–12×:
- **Type checking:**
  - **`tsrs`** (Oxc/Cloudflare Rust port of TypeScript 7): drop-in `tsrs --noEmit` (with optional `--fast` / `TSRS_FAST=1`), ~70% less RAM and 4–12× faster than legacy Node `tsc`.
  - **TypeScript 7 (`tsc` native Go compiler, formerly `tsgo`):** 8–12× faster than JS `tsc`.
- **Linting, formatting & bundling (VoidZero / Oxc stack):**
  - **`oxlint`** (supports `--type-aware --type-check` backed by `tsrs`) + **`oxfmt`** replacing ESLint + Prettier.
  - **Vite 8 (`Rolldown`)** unifying dev and prod bundling in Rust.
- **Runtime, installs & tests:**
  - **`Bun`** (hardlinked installs + native test runner + `bun:sqlite` + fast TS execution) or **`pnpm`** (hardlinked/CoW installs).

**Production rollout parity checklist for `tsrs`:**
1. Keep `typescript` in `devDependencies` if ESLint/`typescript-eslint` or editor plugins require it as a peer dependency.
2. Run `tsc --noEmit` and `tsrs --noEmit` side-by-side on **every** `tsconfig*.json`. Fix real TS 7 diagnostic changes cleanly without weakening strictness.
3. Run a quick negative test (introduce a deliberate type error) to confirm `tsrs` catches it.
4. Confirm native `tsrs` binaries exist and run cleanly on **every** dev, CI, and production deploy CPU architecture (e.g., Linux x86_64, Linux ARM64, macOS ARM64) before wiring into deploy scripts.
5. Measure before/after wall-time and peak RSS (`\time -v` / `/usr/bin/time -v`).

### Rust
Rust produces tiny, fast production binaries, but its **compile/link loop** is the heaviest per worktree. Before rewriting away from Rust, apply the dev-build diet:
- **`sccache`** (global content-hashed compilation cache across worktrees).
- **`debug = "line-tables-only"`** (or `debug = 0`) under `[profile.dev]` — preserves clean panic file/line backtraces while shrinking `target/` by **50–70%** and cutting linker RAM.
- **Parallel linkers (`mold` or Rust Foundation's `wild`):** Replaces slow single-threaded GNU `ld`, cutting link time from seconds to milliseconds with lower peak RAM.
- **Cranelift dev backend (optional nightly):** `-Z codegen-backend=cranelift` swaps out heavy LLVM during local `cargo test`/dev loops while keeping LLVM for release builds.

### Python
- **`uv`** (Btrfs/APFS reflink or hardlink global cache — near-zero disk per `.venv`).
- **`ruff`** (Rust linter + formatter).
- **`ty`** (Astral) or **`Pyrefly`** (Meta) — Rust-based type checkers/LSPs (10–100× faster and far leaner than `mypy`/Pyright).

---

## 2. Language Selection for High Parallel-Agent Density (Popularity Aside)

When popularity does not matter, score languages on four mechanical properties:
1. **10-way parallel compile + test footprint** (shared cache, disk per worktree, peak RAM)
2. **Compiler guardrails** (catching agent mistakes before runtime)
3. **Standard-library completeness & stability** (agents ship faster when not fighting stdlib churn or writing FFI glue)
4. **Build & cross-compilation simplicity** (single artifacts across Linux/macOS/ARM)

| Language | 10-Agent Disk / RAM | Compiler Guardrails | Best Fit | Key Tradeoff & Ecosystem Mitigation |
| :--- | :--- | :--- | :--- | :--- |
| **Go** | **Best** (shared `GOCACHE`/`GOMODCACHE`, ~0 extra disk, low RAM) | **Strong when paired with analyzers** | Backends, APIs, daemons, CLIs, MCP servers, sync hubs | *Tradeoff:* nil pointers & no native sum types. *Mitigation (adopt now):* Uber **`NilAway`** (`go.uber.org/nilaway`) + **`go-sumtype`/`exhaustive`** in `golangci-lint` + Go 1.24+ **`os.Root`** for FS containment. *(Skip transpilers like `Dingo`/`GALA` unless their line-mapping overhead is worth it.)* |
| **Gleam (BEAM / JS)** | **Excellent** (fast Rust compiler, tiny disk) | **Best** (zero `null`, no exceptions, exhaustive ADTs, tiny spec = low LLM hallucination) | Real-time/WebSocket servers, game rooms, state-machine backends | *Tradeoff:* smaller native library ecosystem & no single static CLI binary. *Mitigation:* bridge gaps via Erlang/Elixir FFI on BEAM; use Go/Zig for standalone CLIs. |
| **TypeScript + native tools** | **Very good** (hardlinked deps, no binary `target/`) | **Strong** (strict TS + schema validation) | Web, mobile (Expo/RN), full-stack apps sharing UI + API types | *Tradeoff:* legacy Node `tsc`/ESLint/npm burn RAM & disk. *Mitigation (adopt now):* **`tsrs` + `oxlint`/`oxfmt` + `Bun`/`pnpm` + Vite 8**. |
| **Rust (tuned)** | **Medium** (still 3–6 GB/worktree even tuned) | **Strongest memory safety** (`#![forbid(unsafe_code)]`, borrow checker) | Security-critical/crypto cores, performance-critical native engines | *Tradeoff:* 10–20 GB `target/` & heavy LLVM/link RAM. *Mitigation (adopt now):* **`sccache` + `debug = "line-tables-only"` + `mold`/`wild` + optional `cranelift`**. |
| **OCaml 5** | **Very good** (very fast native incremental compiler) | **Best** (ML ADTs, exhaustive pattern matching) | Compilers, analyzers, high-correctness native backends | *Tradeoff:* smaller ecosystem for modern cloud/auth SDKs. |
| **Zig** | **Excellent** (tiny binaries, shared cache, `zig cc`) | **Explicit optionals/errors, manual memory** | OS/hardware/embedded tools, C replacement | *Tradeoff:* manual memory safety & minor-release stdlib churn. *Mitigation:* strict allocator leak tests (`std.testing.allocator`) + fuzzing/sanitizers in CI. |
| **MoonBit** | **Excellent** (sub-second incremental builds) | **Strong** (ADTs, pattern matching) | Wasm / edge / plugin sandboxes | *Tradeoff:* youngest ecosystem for general OS/network apps. |
| **Blood** *(watchlist)* | **Potentially best** (content-addressed SQLite definition store) | **Zero `unsafe`, no GC, algebraic effects, refinement types** | Future AI-native systems work | *Tradeoff:* experimental self-hosting research compiler — monitor, don't bet production on it yet. |

**Quick rule of thumb:**
- **Backends, CLIs, daemons, MCP servers, sync services:** Default to **Go + `NilAway` + `go-sumtype`** (or **Gleam** for real-time state machines/rooms).
- **Web / mobile / full-stack UIs:** Stay **TypeScript** with **`tsrs` + `oxlint`/`oxfmt` + `Bun`/`pnpm` + Vite 8**.
- **Native mobile OS integrations (Passkeys, CarPlay, TVOS, extensions):** Keep **Swift / Kotlin** (or Expo/RN for cross-platform mobile).
- **Desktop shells:** Avoid Electron/Chromium or a second heavy Rust `target/` when low background RAM matters — prefer **Wails** (embedding the Go core directly) or a thin native tray process that destroys/unloads the WebView when hidden.

---

## 3. Staged Migration Playbook (Zero-Breakage Strangler Fig)

Never rewrite a live multi-module system in one big-bang PR. Drive migrations in five gated stages:

1. **Phase 0 — Baseline & Compatibility Contract:**
   - Measure baseline runtime RSS (idle & active for daemon/server and desktop/UI), worktree disk size, and full check runtime.
   - Inventory every wire, auth, crypto, CLI, storage, and client contract that must stay byte-compatible.
   - Write an ADR and staged task board.
2. **Phase 1 — Toolchain & Safety Gates:**
   - Pin the new toolchain (e.g., via `mise`) and enforce linters/analyzers (`NilAway`, `go-sumtype`, `exhaustive`, `-race`, or `tsrs`/`oxlint`) in the single repo check script and pre-commit hook before porting business logic.
3. **Phase 2 — Incremental Port Behind Existing Oracles:**
   - Treat existing E2E, HTTP/API, crypto/signature, scanner, and golden test suites as **non-negotiable compatibility oracles** — never weaken or delete behavioral tests to make a port pass.
   - Verify cross-compilation for every target OS/arch early.
4. **Phase 3 — Runtime RAM & Resource Verification:**
   - Set explicit RSS targets for background daemons and desktop apps (e.g., unload WebViews when minimized/closed to tray; profile with `pprof`/RSS checks for leaks).
5. **Phase 4 — Privacy/Security Audit & Rollback-Safe Cutover:**
   - Run security/privacy checks on auth, crypto, and user-data paths.
   - Keep rollback binaries/path available until real live traffic and every client (CLI, daemon, desktop, mobile) pass end-to-end verification; only then retire the legacy stack.
