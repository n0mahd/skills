# VCS, Agent Forges & Isolation Alternatives

Evaluate VCS and sandbox changes against **what problem they actually solve**. Switching a Git host or VCS never deduplicates `target/` or `node_modules/`.

## 1. Version Control Alternatives

| Tool | What It Solves | What It Does *Not* Solve | Verdict for Typical Multi-Agent Repos |
| :--- | :--- | :--- | :--- |
| **Git + worktrees** | Universal harness/CI/PR compatibility; shares `.git/objects` | Build/dependency dir duplication | **Default.** Fix disk/RAM via CoW caches + janitor + lean toolchains rather than fighting harness integration. |
| **Jujutsu (`jj`)** | Instant conflict-tolerant context switching, stacked anonymous changes, immutable operation log (`jj undo`) | Build-artifact disk bloat (`jj workspace` still checks out files); most agent harnesses orchestrate `git worktree`, not `jj workspace` | **Optional human ergonomics upgrade** via colocated mode (`jj git init --colocate`). Reduces how many manual worktrees *humans* need, not a disk/RAM fix for parallel agents. |
| **Sapling + EdenFS** | Virtual filesystem (FUSE) materializing only touched source files in 100 GB+ monorepos | Build-artifact duplication; breaks Git-worktree harnesses; adds FUSE/VFS operational complexity | **Overkill** for repos under ~1–2 GB of tracked source. Only justify for true mega-monorepos. |

## 2. AI-Native Git Forges (e.g., Entire vs. GitHub)

AI-native Git forges (like **Entire**) target **code-review bottlenecks and lost agent context**, not local compute or storage:
- **What they solve:** Commit-linked agent session checkpoints/rewind, eval-driven automated review gates replacing manual line-by-line PRs, repo-indexed cross-agent memory, and distributed high-concurrency Git hosting.
- **What they do not solve:** Local worktree disk usage or local agent RAM (they remain Git-compatible and run alongside local agents and worktrees).

## 3. Filesystem & Compute Isolation Escape Hatches

When 10+ parallel agents genuinely outgrow a single machine's RAM even after toolchain optimization:
- **CoW Reflinks / OverlayFS:** Near-instant, near-zero-disk workspace clones on Btrfs/XFS/APFS or layered Linux containers.
- **Database-backed CoW Agent FS (e.g., Turso `AgentFS`):** Wraps CLI coding agents in an isolated SQLite-backed CoW filesystem layer for instant snapshots and rollbacks without duplicating host trees.
- **Worktree Orchestrators (e.g., `Worktrunk` / `wt`):** Streamlines lifecycle hooks and cleanup for manual CLI multi-agent workflows when not already managed by a harness.
- **Dedicated Headless Box or Persistent MicroVMs:** Offload parallel execution over SSH/VPN to a high-RAM Linux dev box, or run persistent CoW microVMs (**Fly.io Sprites** with Firecracker + MCP, **BoxLite** QCOW2 embeddable sandboxes, **Microsandbox** self-hosted Rust microVMs) that sleep when idle and take compute/RAM completely off your laptop.
