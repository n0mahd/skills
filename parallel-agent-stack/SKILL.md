---
name: parallel-agent-stack
description: Audit and optimize a machine, toolchain, or project stack for high parallel-agent density — cutting worktree disk bloat, build/LSP RAM pressure, and slow check loops without capping concurrent agents. Use when parallel worktrees fill disk, coding agents exhaust RAM, choosing or migrating a language/VCS/toolchain for multi-agent workflows, or planning a stack modernization roadmap.
---

# Parallel Agent Stack

Maximize parallel-agent **density** — how many concurrent agents and worktrees run smoothly on one machine — by making caches, toolchains, and runtime footprints lean rather than throttling concurrency.

**Core rules:**
- Measure disk, RAM, and timings before recommending or changing anything.
- Fix the actual multiplier (duplicated build directories, heavy JS/LLVM dev loops, leaking browser/LSP processes) instead of artificially capping active worktrees.
- Challenge every tradeoff of a proposed setup before accepting it — check whether the ecosystem already solved it.
- Verify **parity** (diagnostics, tests, cross-arch CI/deploy targets, runtime RSS) before cutting over any toolchain or stack.

---

## Step 1: Baseline Audit (Always First)

Start by running the strictly read-only host scorecard bundled with this skill:

```bash
bash scripts/audit-host.sh
```

It reports `/tmp` filesystem type (`tmpfs` vs. disk) and top space offenders, host RAM/swap/zram and Linux `/proc/pressure/{memory,cpu}` PSI stalls, GUI vs. headless browser RSS, `~/.gitconfig` `[pack]` limits, the headless `BROWSER=false` guardrail, `sccache`/`pnpm`/`bun`/`uv` cache health, stale worktrees (`~/.t3/worktrees` and `<repo>/.claude/worktrees`), and oversized `.t3-project/{instructions,memory}.md` coordinator briefs.

Then complete the target-repo baseline before proposing changes:

1. **Filesystem & CoW support:** Check filesystem type (`df -Th`) and test whether Copy-on-Write reflinks work (`cp --reflink=always` on Linux Btrfs/XFS, `cp -c` on macOS APFS).
2. **Worktree & Git object disk breakdown:** Measure total worktree storage (both harness-managed worktrees and `<repo>/.claude/worktrees`), inspect *what inside* the largest worktrees consumes space (`target/`, `node_modules/`, `.venv/`, `test-output/`, `.next/`, `build/`), and run `git count-objects -vH` on active repos to catch runaway loose-object/checkpoint bloat inside `.git/objects`.
3. **RAM, `/tmp` `tmpfs` & swap attribution:** Combine `audit-host.sh` with top RSS processes (`ps -eo pid,rss,comm,args --sort=-rss`). Separate agent harnesses from background RAM hogs (RAM-backed `/tmp` build caches, leaked GUI/headless browser renderers, duplicate LSPs, unthrottled test workers, dev servers).
4. **Repo & toolchain inventory:** Check manifests (`Cargo.toml`, `package.json`, lockfiles, `pyproject.toml`, `go.mod`), repo source size (excluding build dirs), active CI/deploy CPU architectures, and installed package managers (`pnpm`, `bun`, `uv`, `sccache`, `mold`/`wild`).

**Completion criterion:** You have `scripts/audit-host.sh` output plus concrete baseline numbers for disk, CoW capability, RAM breakdown, repo source size, and current toolchain before taking action.

---

## Step 2: Execute the Matching Branch(es)

Choose every branch that fits the user's request and load its reference file before acting:

### Branch A — Host Caches, CoW & Uncapped Worktree Hygiene
*When worktrees are eating disk, `/tmp` `tmpfs` is eating RAM, or agents re-download/recompile dependencies per checkout.*
Read [references/host-and-worktrees.md](references/host-and-worktrees.md) and apply:
1. Configure global hardlink/CoW caches (`pnpm`, `bun`, `uv`, `sccache`) with bounded cache sizes. Never share a mutable `CARGO_TARGET_DIR` across concurrent worktrees (causes stale-mtime miscompiles); use content-hashed `sccache`.
2. Move build/test caches off RAM-backed `/tmp` `tmpfs` (`GOTMPDIR`, `NODE_COMPILE_CACHE`, `JEST_CACHE_DIR`, and disk-backed `O=` build dirs), cap `~/.gitconfig` `[pack]` limits, and set `BROWSER=false` on headless Linux hosts to prevent CLI OAuth GUI browser leaks.
3. Enable CoW cloning (`cp --reflink=auto` on Linux CoW filesystems / `cp -c` on APFS).
4. Enable the harness's built-in worktree cleanup if available, audit `<repo>/.claude/worktrees` alongside harness-managed worktrees, and optionally deploy an **uncapped** dead-worktree + idle build-cache janitor (strictly protecting active process CWDs, recent checkouts, dirty trees, and unpushed commits). Always dry-run first.

**Completion criterion:** Every cache tool is installed and verified, `/tmp` `tmpfs` and headless browser guardrails are in place where applicable, CoW works (if supported by FS), dry-run was reviewed before live cleanup, and zero active/dirty/unpushed worktrees were touched.

### Branch B — In-Place Toolchain Modernization (Keep the Language)
*When an existing repo's type-checker, linter, bundler, or linker burns too much RAM or time per agent.*
Read [references/toolchains-and-stacks.md](references/toolchains-and-stacks.md) (Section 1) and apply:
1. Select drop-in native replacements (`tsrs` / TS 7 native `tsc`, `oxlint`/`oxfmt`, `Rolldown`/Vite 8, `Bun`/`pnpm`, `uv`/`ruff`/`ty`/`Pyrefly`, Rust `debug = "line-tables-only"` + `mold`/`wild` + optional `cranelift`).
2. Run old and new tools side-by-side to verify diagnostic **parity** across every config file (`tsconfig*.json`, lint configs, Cargo profiles) and confirm intentional errors still fail.
3. Verify native binary availability on **every** dev, CI, and production deploy architecture before merging.

**Completion criterion:** Diagnostic parity verified, full build/lint/test suite passes, cross-arch CI/deploy compatibility confirmed, and before/after wall-time + peak RSS measured.

### Branch C — Stack Architecture, Migration Roadmap & VCS Evaluation
*When starting a new project, evaluating a language/VCS switch, or migrating an existing codebase for higher parallel-agent density.*
Read [references/toolchains-and-stacks.md](references/toolchains-and-stacks.md) (Sections 2–3) and [references/vcs-and-sandboxes.md](references/vcs-and-sandboxes.md), then:
1. Score candidate stacks on the four agent-era mechanics (10-way parallel compile/test cost, compile-time guardrails, stdlib stability, cross-compilation/deployment).
2. Ground VCS/forge recommendations in actual repo source size and harness compatibility (never recommend VFS monorepo tools for small repos or claim a Git forge fixes local RAM/disk).
3. For live-project migrations, produce a staged strangler-fig plan with explicit runtime RSS budgets (daemon + desktop/UI), wire/security compatibility contracts, existing test suites kept intact as compatibility oracles, and a rollback-safe cutover.

**Completion criterion:** Every project component has a concrete stack choice with tradeoffs explained, VCS/sandbox verdict grounded in repo size, and (for migrations) a phased verification-first plan.

---

## Step 3: Challenge Every Tradeoff (Check If Someone Already Solved It)

Before finalizing any proposed stack, toolchain, or host setup, actively try to eliminate its own downsides:

1. **Name the top 1–3 concrete tradeoffs** of the proposed setup (e.g., Go's nil pointers & missing sum types, Rust's LLVM/linker compile tax, TypeScript's Node `tsc` RAM footprint, desktop WebView background RAM, or missing stdlib/crypto primitives).
2. **Search current ecosystem solutions** (live web search or package registry checks) for production-ready static analyzers, compiler flags, libraries, or architectural patterns that neutralize each tradeoff (for example: Uber `NilAway` + `go-sumtype`/`exhaustive` + Go 1.24+ `os.Root` for Go; `mold`/`wild` + `debug = "line-tables-only"` + `sccache` for Rust; destroying hidden WebViews on tray-close for desktop apps).
3. **Classify every candidate fix honestly:**
   - **Adopt now** — production-ready, low friction, directly neutralizes the tradeoff → fold into the proposal.
   - **Skip / watchlist** — adds more friction than it saves (e.g., transpilers that obscure line numbers for agents, or pre-production research compilers) → explain why and park it.
   - **True residual tradeoff** — genuinely unsolved today → state clearly and pair with a concrete test or operational guard.

**Completion criterion:** Every major tradeoff of the proposed setup has been actively checked against current ecosystem solutions, winning mitigations are folded into the final setup, and any residual tradeoffs are stated explicitly.

---

## Step 4: Verify Outcomes, Report Delta & Share Visual Chart

Before finishing:
1. Re-measure disk usage, worktree counts, build/check wall-time, and per-agent RSS for every change you applied.
2. Compute the **effective parallel-agent capacity** before and after from real measurements (transparently showing the formula: `min(disk_budget / disk_per_worktree, ram_budget / active_ram_per_agent)`, both for actual measured changes and projected next-phase stack upgrades when applicable).
3. Generate and share a **self-contained HTML visual report** (inline SVG/CSS, zero external CDN dependencies) comparing **Before vs. After** across both:
   - **Gains by component / replacement** — side-by-side Before vs. After bar charts + breakdown table for every swapped step or runtime component (e.g., Install, Format, Typecheck/Vet, Lint, Static Analysis, Build, Unit Tests, Per-Worktree Disk, Daemon RSS, Desktop Background RSS) showing both **wall-time** and **peak RAM / disk** deltas with the exact old → new tool named on each row.
   - **Parallel agent / worktree capacity ceiling** — how many concurrent agents fit cleanly in the machine's RAM and disk budget before vs. after.
   Show it directly using the harness's HTML preview/render tool if available, or publish/provide the standalone `.html` file so the user can inspect every gain visually.
4. Report a concise **Before → After** table plus any parked future phases so the user can adopt them incrementally.
5. Flag any unrelated RAM/disk hogs spotted during Step 1 (e.g., idle browser renderers or old toolchain versions) without killing active user processes unasked.

**Completion criterion:** Measured deltas are verified, the Before → After parallel-agent capacity HTML chart is rendered/shared, and every projected vs. measured figure is explicitly labeled.
