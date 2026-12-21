# Host Caches, CoW & Uncapped Worktree Hygiene

## 1. Why Parallel Worktrees Eat Disk

Git worktrees already share `.git/objects`. Disk bloat almost always comes from **duplicated dependency and build folders** recreated in every checkout:
- **Rust:** `target/` (2–20 GB *per worktree*, largely DWARF debug info + per-worktree compiled deps)
- **JS/TS:** `node_modules/` (200 MB–1 GB *per worktree* under `npm`), `.next/`, `.turbo/`, `dist/`
- **Python:** `.venv/` copies without hardlinks/reflinks
- **Tests:** `test-output/`, Playwright traces/videos, coverage dumps

## 2. Global Hardlink / CoW Caches

Configure shared, content-addressed stores so 10 worktrees cost ~1× disk instead of 10×:

### JS / TS
- **`pnpm` (`~/.config/pnpm/rc`):**
  ```ini
  package-import-method=auto
  ```
  `auto` attempts CoW reflinks first, then hardlinks from the global store.
- **`bun` (`~/.bunfig.toml`):**
  ```toml
  [install]
  backend = "hardlink"
  ```
  (On macOS APFS, Bun defaults to `clonefile`; on Linux, `hardlink` deduplicates across worktrees.)

### Python
- **`uv` (`~/.config/uv/uv.toml` + `UV_LINK_MODE`):**
  - On Btrfs/XFS/APFS (CoW supported): `link-mode = "clone"` (safest: modifying a file in one venv cannot mutate the global cache).
  - On ext4 (no reflinks): `link-mode = "hardlink"`.

### Rust (`sccache` — Never Share `CARGO_TARGET_DIR`)
- **Critical pitfall:** Pointing multiple worktrees at a single shared `CARGO_TARGET_DIR` causes silent miscompiles. Cargo checks file mtimes rather than content hashes; an artifact compiled on branch A can look "Fresh" to branch B and link stale code.
- **Safe fix:** Keep per-worktree `target/` dirs and share compilation via content-hashed **`sccache`** (`~/.cargo/config.toml`):
  ```toml
  [build]
  rustc-wrapper = "/path/to/sccache"
  ```
  Set `SCCACHE_CACHE_SIZE` (e.g., `10G`–`20G`) in shell/environment config so the global cache stays bounded.

## 3. Git Repack & GC Limits (Stop `git pack-objects` CPU/RAM Spikes)

Parallel agents in shared worktrees create commits, branches, fetches, and harness checkpoints rapidly inside the shared `.git/objects` directory. Once loose objects cross Git's default `gc.auto` threshold (~6,700), background `git pack-objects` defaults to **`pack.threads = 0` (all CPU cores)** and **unlimited `pack.windowMemory`** — easily spiking to 90%+ CPU and 3–10+ GB RAM right while agents are working.

Cap background repacking in `~/.gitconfig` (this never limits concurrent worktrees, `git status`, `git commit`, or parallel subagents — it only bounds background object compression):

```ini
[pack]
    threads = 2
    windowMemory = 256m
    packSizeLimit = 256m
[gc]
    autoDetach = true
```

- **Tradeoff:** Rare background `git gc` / huge pushes take a few extra seconds on 2 cores (in the background, non-blocking) and packs can be ~5–10% larger on disk.
- **Preventing giant repacks altogether:** Check `git count-objects -vH` when `.git` grows unexpectedly (gigabytes of loose objects usually mean large ignored/build blobs entered dangling commits or harness checkpoints), and optionally enable `git maintenance start` for lightweight incremental upkeep.

## 4. Copy-on-Write (CoW) Clones

On Btrfs, XFS (with reflink), ZFS, or APFS, copying a pre-warmed directory with reflinks takes milliseconds and near-zero extra disk until blocks diverge:
- **Linux:** `cp -a --reflink=auto <src> <dst>` (and `alias cp='cp --reflink=auto'` in interactive shell rc).
- **macOS (APFS):** `cp -c -R <src> <dst>`.

## 5. Uncapped Worktree & Build-Cache Janitor

Prefer letting agents spawn as many concurrent worktrees as needed while automatically reclaiming dead state in the background:

1. **Enable the harness's built-in cleanup first** (auto-delete worktrees on merge, thread delete, or unchanged state).
2. **Optional background janitor** (e.g., systemd user timer / launchd every 6h) for worktrees outside the harness's view (such as `.claude/worktrees`) and multi-GB idle build folders. Enforce these six safety invariants:
   - **Active-process guard:** Scan `/proc/*/cwd` (or `lsof` on macOS) and skip any worktree with a running process inside it.
   - **Recency guard:** Never delete worktrees modified within the last 24h (check directory mtime, `HEAD`, and `logs/HEAD` — **never** `.git/.../index`, because `git status` updates `index` mtime).
   - **Dirty guard:** Never delete a worktree with non-empty `git status --porcelain`.
   - **Unpushed guard:** Never delete a worktree with local-only commits not on the default branch or a remote tracking branch. Only auto-remove dead non-git orphans, merged/unchanged branches, or branches whose upstream is `[gone]`.
   - **No artificial active cap:** Keep active/parked unmerged workflows unlimited; reclaim only purely regenerable build directories (`target`, `desktop/target`, `test-output`, `.next`, `.turbo`, `node_modules/.cache`) inside idle (>12h) worktrees beyond the 2 newest per project.
   - **Prune metadata:** Run `git worktree prune` on each main repo and always verify with `--dry-run` before the first live run.

## 6. RAM Triage Checklist

When a dev machine swaps during multi-agent runs, verify *what* holds RSS before blaming the language or harness:
- **Headless / automated browsers:** Stale Chromium/Playwright renderer processes routinely consume 500 MB–1 GB *each*.
- **Duplicate LSPs & watchers:** Running `tsserver`, `rust-analyzer`, `vite`, or `next dev` inside background worktrees multiplies RAM linearly with worktree count.
- **Unbounded test workers:** Cap Jest/Vitest/Cargo test parallelism (`--maxWorkers`, `-j`) on memory-constrained hosts so parallel agents don't contend for the same cores and RAM.
- **Idle package-manager/version-manager sediment:** Old tool versions in `mise`/`asdf`/`nvm` can silently occupy 10–20 GB on disk.
