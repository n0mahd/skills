# Worker Brief Templates (Static-First, Dynamic-Last for KV Cache Reuse)

Copy and adapt the appropriate template when calling `delegate_task`. Replace `<placeholders>` with concrete values.

> **Prefix-cache rule:** Always put the **byte-for-byte identical static repo prefix FIRST** (verbatim `.t3-project/instructions.md`, curated `.t3-project/memory.md`, blackboard commands, verification bar, and return contract) and put **task-specific dynamic details LAST** (`## Scope & Ownership`, branch/PR, `## Task`). This preserves high attention on both standing rules (primacy) and the concrete task (recency) while letting parallel workers, reviewers, and PR fixers share the warmed KV prefix cache.

---

## 1. L1 Implementation Worker (`role: "implementation"`, `isolation: "worktree"` or `"shared"` in multi-repo containers, `mode: "async"`)

```markdown
## Standing Project Rules
<Paste `.t3-project/instructions.md` verbatim — identical across every worker in this repo.>

## Project Memory & Shared Blackboard
<Paste curated `.t3-project/memory.md` (~1–3 KB of active invariants/pitfalls) verbatim — identical across every worker.>
- Full project notes (read-only, do not hand-edit): `<abs-workspace-root>/.t3-project/`
- **Shared SQLite blackboard (`coord.py`) & Quiet-Work discipline** *(auto-discovers `coord.db` from git worktrees; pass `--root <abs-workspace-root>` in multi-repo containers)*:
  - At start & before opening PR: `python3 <skill-dir>/scripts/coord.py context` (check announcements, active handoffs, sibling notes, and locks).
  - **No-ACK rule**: NEVER post chatty acknowledgments (`"ok"`, `"got it"`) to `coord.py note`. Use `coord.py note` strictly for actionable `pitfall`, `contract`, `reuse`, or `friction` entries:
    - Reusable helper introduced (DRY): `coord.py note --author <worker-id> --task <task-id> --topic reuse --message "..."`
    - Slow path / CI flake / recurring setup friction (feeds Automated Looper): `coord.py note --author <worker-id> --task <task-id> --topic friction --message "..."`
    - Mid-flight pitfall or contract seam: `coord.py note --author <worker-id> --task <task-id> --topic pitfall --message "..."`
  - **DRY check**: Search for and reuse existing helpers before creating new ones.
  - If acquiring a shared hardware/host lock: `python3 <skill-dir>/scripts/coord.py lock <resource> --owner <worker-id> --task <task-id>` (released automatically on `land` or via `unlock`).
  - On completion, log a concise 1–3 bullet `--handoff` (plus `--preview-url`, `--media`, `--choices` when user review/visuals apply): `python3 <skill-dir>/scripts/coord.py land <task-id> --author <worker-id> --branch <branch> --pr <url> --sha <sha> --verification "..." --proof "..." --handoff "<1-3 bullets for reviewer/follow-up>" [--preview-url <url>] [--media <path[,path...]>] [--choices "Approve|Revise|Park"] --status ready`.

## Verification & Real-Target Proof
Run and verify before reporting done:
- <exact build/typecheck/lint/test commands from instructions.md>
- **Repo verification skill (if present, e.g. `.agents/skills/verify/SKILL.md`):** Read and run its required proof steps for every surface you touched.
- **Ban mock / synthetic visual proof:** In-process unit-test offscreen renders, widget tests with mock structs, static HTML mockups, or `curl`/JSON checks **NEVER** satisfy the visual proof gate for UI, layout, CSS, desktop/mobile apps, overlays, or web changes.
- **Real-target visual proof & preserved PNGs:** Run the **actual compiled binary / app / browser** against a real (or isolated real-scale) backend on a real or virtual compositor/display (e.g., headless Wayland/Hyprland/Xvfb on Linux, Aqua/Simulator on macOS), capture real window/compositor PNGs of every affected state, and visually inspect them. **Do NOT delete screenshots before independent review finishes** — preserve every real PNG on disk and pass the paths via `coord.py land --media <path[,path...]>`.
- **Approval gate ≠ verification gate:** Lifting user *approval* gates (e.g., *"don't wait for my approval"*, *"finish overnight"*, *"ship when ready"*) **NEVER** lifts or weakens the visual proof gate. If a live display is asleep/unavailable and no virtual-display harness works, leave the PR in **Draft (`UNVERIFIED`)**, mark Status `Blocked` (or explicitly list the unverified gap), and report honestly.

## Compute Hygiene
- Use disk-backed `TMPDIR`/`GOTMPDIR` (avoid filling RAM-backed `/tmp` tmpfs on large builds/tests).
- Run headless (`BROWSER=false`); never launch GUI browsers on headless Linux servers.
- Bound per-worker parallelism to `<=4` (e.g., `--maxWorkers=4`, `-p 4`, `GOMAXPROCS=4`).
- Clean up temp dirs, background servers, and browser processes in `finally` / `trap ... EXIT`.

## Sub-agents (Level 2)
<Choose one:>
- **Not authorized**: Do this work directly without spawning sub-agents.
- **Authorized (read-only / verification only)**: You may spawn native read-only sub-agents for parallel codebase exploration, test/typecheck runs, or an independent self-review before finishing. Do NOT spawn sub-agents that edit files, and do NOT allow nested sub-agents (max depth 2).

## Required Final Report (keep under 8 lines (put full details in `coord.py land --handoff`))
Return:
1. **Status**: Done | Blocked | Needs Decision
2. **Branch & PR**: `<branch>` / `<PR URL or none>`
3. **Files changed**: bullet list of key files
4. **Verification**: exact commands run + pass/fail summary
5. **Proof of execution**: real-target / visual proof inspected (screenshot paths, live command output, E2E checks) AND anything still unverified
6. **Memory updates**: any new pitfalls, invariants, or architectural decisions worth remembering (or "None")
7. **Gaps / Follow-ups / Deploy Notes**: any cross-package seams, missing pieces, post-merge migration/env/deploy steps required, or off-limits changes needed (or "None")

---

## Scope, Ownership & Git (Task-Specific)
- **Task ID / Worker ID**: `<T-N>` / `<worker-id>`
- **Owned paths/packages**: <e.g. packages/api/src/billing/**, apps/web/src/billing/**>
- **Shared resource / device lock (if any)**: <e.g. none, or exclusive hold on iOS Simulator / physical device>
- **Off-limits (active sibling workers)**: <e.g. packages/db/schema/**, apps/web/src/routes.ts> — if you discover you MUST touch an off-limits file, stop and report it rather than editing it.
- **Branch & PR**: `<e.g. feat/billing-webhooks>` — commit cleanly, `<open a draft PR / open a PR / leave committed on branch per instructions.md>`. Do NOT modify `.t3-project/` directly and do NOT call `watch_pull_request`.

## Task
<Clear, self-contained description of what to build or fix and what "done" looks like.>
```

---

## 2. L1 Read-Only Explorer / Ownership Mapper (`role: "research"`, `isolation: "shared"`, `mode: "async"` or `"wait"`)

Use this to keep the Coordinator's context window clean when mapping monorepo packages, tracing bugs, or checking file overlap before dispatching.

```markdown
## Constraints & Required Output
- Read-only: do NOT edit any files or change git state.
- Keep your response concise (under 30 lines).
- Return:
  - Relevant packages and exact file/module paths
  - **Semantic hotspots** (shared contracts, lockfiles, same source files — require serialization) vs. **regenerable/append-only hotspots** (generated docs/codegen, append-only logs — safe to parallelize and regenerate on rebase)
  - True ordering dependencies vs. independent tasks
  - Short recommendation on what can run in parallel immediately vs. what must be sequenced

## Research Goal
<Question to answer or tasks whose file/package impact needs mapping.>
```

---

## 3. L1 Integration & Gap Reviewer (`role: "review"`, `isolation: "shared"`, `mode: "async"`)

Run after a batch of parallel workers finishes (or on any high-risk PR) as a fresh `delegate_task`. Start with the exact same verbatim static prefix so reviews share the warmed implementation KV cache when run on the same `(model, effort)`.

```markdown
## Standing Project Rules
<Paste `.t3-project/instructions.md` verbatim — identical to implementation workers for KV cache reuse.>

## Project Memory
<Paste curated `.t3-project/memory.md` verbatim.>

## Review Checklist & Constraints (Read-Only — Non-Pedantic Standing Reviewer)
- Read-only review: do NOT edit files or push commits. Report only concrete, verified findings with exact file/line or branch references.
- Run `python3 <skill-dir>/scripts/coord.py context` first to retrieve recorded handoffs and preserved `--media` screenshot paths directly.
- **Do NOT be pedantic**: Block a PR ONLY on correctness bugs, security/privacy issues, architectural regressions/workarounds, cross-branch helper duplication (DRY), or missing/defective real-target proof. **Never** bounce a PR over style nitpicks, naming taste, or minor formatting preferences.
1. **Correctness, security & regressions**: logic bugs, security/privacy leaks, edge cases, missing error handling, weak tests.
2. **Architectural fit & DRY (no hacky workarounds or duplication)**: Is the feature/fix built the same clean way as sibling features, and does it reuse existing helpers rather than duplicating logic across branches?
3. **Real-target & independent visual proof (BLOCKING — No Self-Grading)**: Did the worker run the repo's verification skill (`$verify` if present) and capture real PNGs from the **actual compiled binary / app / browser** on a real or virtual compositor/display? You **MUST** independently open and visually inspect **every** preserved real-app PNG via `read_file` (or equivalent image viewer) yourself — **NEVER** trust the implementer's prose summary — and **MUST** return **`Needs Fixes`** (NEVER `Ready`) if:
   - screenshots are missing, deleted, or unreferenced via `coord.py land --media`,
   - screenshots came from mock/unit-test offscreen renderers, widget tests with mock structs, static HTML mockups, or `curl`/JSON checks instead of the real app binary/runtime, OR
   - any real visual, layout, contrast, clipping, state, scroll, or UX defect is visible.
   *(Lifted user approval gates — e.g., "don't wait for my approval", "finish overnight", "ship when ready" — NEVER lift or weaken this verification gate.)*
4. **Cross-workstream seams, gaps & deploy readiness**: mismatched API/UI types, missing glue code, unhandled migrations, missing env/config or post-merge deploy/smoke-check wiring, requirements dropped between tasks.
5. **Merge conflict risk**: shared files modified by multiple branches.
6. **Rule compliance**: adherence to hard repo invariants and project instructions.

## Required Output
- **Blocking issues / bugs** (must fix before merge — including missing real-target/visual proof)
- **Architectural fit & cross-task gaps** (workarounds or missing pieces between workstreams)
- **Merge conflict hotspots** (which branches collide on which files)
- **Verdict**: Ready | Needs Fixes

---

## Review Target (Task-Specific)
- **Original User Goal**: <Brief restatement of the user's request / milestone.>
- **Completed Workstreams to Inspect**: <List each task ID, branch name, PR URL, and 1-line summary.>
```

---

## 4. L1 PR CI / Review Fixer (`role: "implementation"`, `isolation: "worktree"`, `mode: "async"`)

Use when `watch_pull_request` wakes the Coordinator on CI failures, review feedback, or merge conflicts.

```markdown
## Standing Project Rules
<Paste `.t3-project/instructions.md` verbatim — shares KV cache with implementation & review workers.>

## Project Memory
<Paste curated `.t3-project/memory.md` verbatim.>

## PR Fixer Instructions & Required Final Report (under 20 lines)
- Check out `<branch>` in your worktree (`git fetch origin <branch> && git checkout -B <branch> origin/<branch>`).
- Honor the repo's **Fix-forward policy** in `instructions.md` (`strict` for auth/payments/data-loss/security/privacy; `fix-forward` for low-risk UI/internal polish instead of unnecessary reverts).
- If an unrelated CI check flakes or slows down the build, log it via `coord.py note --author <worker-id> --task <task-id> --topic friction --message "..."` so the Automated Looper can eliminate it permanently.
- Address every item cleanly, run verification commands, commit, and push to `<branch>`.
- Do NOT force-push unless explicitly approved. Do NOT call `watch_pull_request`.
- Return: fixed items, verification results, new head SHA, and any review comments needing a product decision.

---

## Target PR & Failures (Task-Specific)
- **PR / Branch**: <PR URL> / `<branch>`
- **What Failed or Was Requested**: <Paste exact failing check summary, review comments, or conflict details.>
```

---

## 5. L1 Interactive UX Prototype Builder (`role: "design"`, `isolation: "worktree"` or `"shared"`, `mode: "async"`)

Use before dispatching production code for net-new or multi-screen UI flows so the user can click through the experience on mobile/desktop first.

```markdown
## Standing Project Rules
<Paste `.t3-project/instructions.md` verbatim.>

## End-to-End Navigation, Fidelity & Constraints
- **Entry points from existing app surfaces**: Wire realistic navigation from existing screens (e.g., Home, Settings, active detail view) — never deliver an isolated screen detached from how users actually reach and exit it.
- **Interactive states**: Include primary happy path, toggle/settings states, empty/loading states, and theme/RTL/viewport toggles relevant to the app.
- **Real visual verification**: Render and inspect at target viewport sizes (including mobile width, zero horizontal overflow, zero console errors, all custom fonts loaded).
- **Shareable preview**: Publish or serve a live clickable preview URL reachable from the user's phone/desktop (never localhost-only).
- Keep prototype files strictly in the designated prototype/cache directory; do not modify production app code.
- Keep your final report under 20 lines with the live preview URL, covered journeys, and open UX decisions for the user.

---

## Prototype Goal (Task-Specific)
<Build a high-fidelity, clickable interactive prototype for <feature / user journey>.>
```

---

## 6. L1 Parallel Root-Cause Specialist Auditor (`role: "research"`, `isolation: "shared"`, `mode: "async"`)

Fan out 2–3 of these in parallel on the **same `(model, effort)`** (each owning one disjoint subsystem) when a hard bug spans multiple subsystems or survived an initial fix attempt. Sharing the identical top prefix lets Auditors 2–3 hit the KV cache warmed by Auditor 1.

```markdown
## Standing Project Rules & Shared Context
<Paste `.t3-project/instructions.md` and curated `.t3-project/memory.md` verbatim — identical across all sibling auditors.>

## Audit Protocol (Read-Only)
You are a **read-only root-cause auditor**. Do NOT edit files, push commits, or spawn sub-agents.
1. Pinpoint the exact root cause (file, line, commit, or protocol/state mismatch) — distinguish verified facts from hypotheses.
2. Identify the smallest clean architectural fix (no brittle workarounds) and any interactions with sibling subsystems.
3. Specify the exact real-target verification check that proves the fix worked.
- **Required Final Report (under 20 lines)**: verified root cause (file/line/commit evidence), minimal clean fix, verification check, and confidence level.

---

## Subsystem Audit Target (Task-Specific)
- **Owned subsystem**: `<specific subsystem — e.g. touch driver / auth refresh / USB power domain>`
- **Sibling auditor scopes**: `<list sibling scopes>`
- **Observed symptoms & pointers**: <Exact user-observed symptoms, recent commits/regressions, and log pointers.>
```

---

## 7. L1 Pull-Worker Batch Swarm Member (`role: "implementation"`, `isolation: "worktree"`, `mode: "async"`)

Opt-in for decomposable high-fanout waves (5+ independent subtasks seeded into `coord.db` with `--kind subtask --pool <wave-slug>`). Spawn `K=2–4` workers on the **same `(model, effort)`** so they share the warmed prefix cache AND stay warm across multiple sequential subtasks in one continuous thread.

```markdown
## Standing Project Rules
<Paste `.t3-project/instructions.md` verbatim — identical across all batch workers.>

## Project Memory
<Paste curated `.t3-project/memory.md` verbatim.>

## Claim -> Build -> Verify -> Land Loop
You are a **Batch Queue Worker** draining a seeded subtask pool via `<skill-dir>/scripts/coord.py`. Do NOT spawn sub-agents and do NOT hand-edit `.t3-project/board.md`.
Repeat until `coord.py claim` returns `{"claimed": null}`:
1. **Check blackboard**: `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> context --pool <wave-slug>`
2. **Claim atomically**: `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> --json claim --owner <worker-id> --pool <wave-slug>` (if `claimed` is `null`, stop and report summary).
3. **Sync base & branch**: `git fetch origin && git checkout -B <branch-prefix>/<task-id> origin/<default-branch>` (respecting any `announce` base-branch shift).
4. **Implement & verify**: Stay strictly within the claimed task's `owned_paths`, run all required verification + real-target proof, commit, push, and open a PR (do NOT call `watch_pull_request`).
5. **Quiet-Work notes (no ACKs)**: Only post `coord.py note` for real `pitfall`, `contract`, `reuse` (new shared helper), or `friction` (slow path/CI flake) signals — never chatty ACK messages.
6. **Land with handoff**: `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> land <task-id> --author <worker-id> --branch <branch> --pr <pr-url> --sha <sha> --verification "<summary>" --proof "<proof>" --handoff "<1-3 concise bullets>" [--media <path[,path...]>] --status ready` (for UI/visual changes, preserve real-app PNGs on disk until independent review finishes — never mock/unit-test offscreen renders).
   - If blocked on a product decision or off-limits conflict, run `coord.py update <task-id> --status waiting --stage "needs decision" --details "<why>" --choices "Approve|Revise|Park"`, post a `note`, and move on to the next claimable subtask.
- **Required Final Report (under 8 lines (put full details in `coord.py land --handoff`))**: list every `<task-id>` landed (branch, PR URL, verification summary), any `<task-id>` moved to `waiting`, and key notes posted to the blackboard.

---

## Batch Worker Assignment (Task-Specific)
- **Worker ID**: `<worker-id>`
- **Pool / Workspace Root**: `<wave-slug>` / `<abs-workspace-root>`
```

---

## 8. L1 Automated "Looper" Bottleneck-Eliminator (`role: "implementation"`, `isolation: "worktree"` or `"shared"` in multi-repo, `mode: "async"`)

Dispatched automatically (max 1 active at a time, gated by `coord.py digest --mark-looper` cooldown) when `looper_recommended: true` (accumulated `friction` notes, stalled runs >2h, or recurring CI/test slowdowns). Uses the same verbatim static prefix so it hits the warmed KV cache.

```markdown
## Standing Project Rules
<Paste `.t3-project/instructions.md` verbatim — identical across every worker in this repo.>

## Project Memory & Shared Blackboard
<Paste curated `.t3-project/memory.md` verbatim.>
- Shared blackboard (`coord.py`): run `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> context` and `status --json` first to inspect recent `friction` notes, stalled tasks, and release-train pressure.

## Looper Mission (Permanent Bottleneck Elimination)
You are the **Automated Looper** — your job is to permanently eliminate the #1 slowdown or repeated failure hurting agent velocity, NOT just patch one symptom.
1. **Pick the #1 bottleneck**: Inspect recent `friction` notes, flaky tests, slow verification commands, or stalled workflows and pick the single highest-leverage bottleneck.
2. **Eliminate + add a guardrail**: Implement a clean, permanent fix AND a guardrail (fast-exit check, deterministic fixture, cache key, lint/test check, or script wrapper) so future workers cannot fall back into the slow path.
3. **Measure before/after**: Verify the fix and capture concrete before/after timing, flake-rate, or step-count improvement.
4. **Land cleanly**: Commit cleanly, open a PR (per `instructions.md`), do NOT call `watch_pull_request`, and log `coord.py land <task-id> --author looper --branch <branch> --pr <url> --sha <sha> --verification "<summary>" --proof "<before -> after measurement>" --handoff "<1-3 bullets>" --status ready`.

## Required Final Report (under 20 lines)
Return:
1. **Status**: Done | Blocked
2. **#1 Bottleneck Eliminated**: 1-line summary + root cause
3. **Guardrail Added**: how future agents are prevented from hitting it again
4. **Before / After Proof**: concrete timing, flake, or step-count measurement
5. **Branch & PR**: `<branch>` / `<PR URL>`

---

## Looper Trigger Context (Task-Specific)
- **Task ID / Worker ID**: `<T-N>` / `looper`
- **Trigger Signals**: <Paste `friction_signals` from `coord.py digest --json`.>
- **Off-limits (active sibling workers)**: <List active owned paths to avoid collisions.>
```

---

## 9. L1 Project Hygiene / "Mini-Dream" Consolidator (`role: "general"`, `isolation: "shared"`, `mode: "async"`)

Dispatched automatically (max 1 active at a time, gated by `coord.py digest --mark-hygiene`) whenever `coord.py health`/`digest` flags `hygiene_recommended: true` (standing brief `> 10 KiB`, `>= 15` landings since last pass, `>= 25` prunable ephemeral notes, or `>= 5` idle workstreams), or after a major milestone ships. Uses a fresh context to verify `.t3-project/` against live repo code and prune noise without touching product code.

```markdown
## Project Hygiene Mission (Repo-Local "Mini-Dream")
You are the **Project Hygiene Consolidator** for `<abs-workspace-root>/.t3-project/`. Do NOT edit product source code, do NOT create PRs, and do NOT disturb any currently `working`/`waiting`/`ready`/`merged` tasks.
Your job is to keep `.t3-project/` razor-sharp (`instructions.md + memory.md <= 10 KiB`, zero stale contradictions, zero historical noise):

1. **Audit against live repo ground truth (`git log`, `AGENTS.md`, `REVIEW.md`, tests):**
   - Inspect `<abs-workspace-root>/.t3-project/{instructions.md,memory.md}` and run `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> health --json` and `prune --dry-run --json`.
   - For every bullet in `memory.md` and `instructions.md`, check whether it is still true in the live codebase:
     - **Delete or collapse to 1 line** any pitfall or invariant already enforced by tests, CI, linters, or `AGENTS.md` / `REVIEW.md`.
     - **Move out of `memory.md` into `archive.md`**: completed milestone logs, commit SHAs, point-in-time benchmark/RSS numbers, retired architectures, and resolved incidents.
     - **Remove live task/roadmap status from `memory.md`**: active task progress belongs exclusively in `coord.db` (`workstreams` + `tasks`), never duplicated in `memory.md`.
     - **Keep `instructions.md` `<= 4.5 KiB`** (preserving top-pinned `## Non-Negotiables`, 5–8 terse rules) and **`memory.md` `<= 3.5 KiB`** (only live cross-worker pitfalls & architectural invariants).
2. **Prune `coord.db` & orphan files:**
   - Run `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> prune` to archive idle workstreams (0 open tasks), prune completed/old ephemeral sibling notes (preserving active task notes and durable `pitfall`/`contract`/`reuse`/`friction` notes), trim stale announcements, and re-render `board.md`.
   - Archive and remove any obsolete one-off files in `.t3-project/` (e.g., `board.legacy.md`, resolved `handoff-*.md`) once their value is captured in `archive.md`.
3. **Verify & stamp:**
   - Run `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> health` and confirm `[ok]` (`<= 10 KiB`).
   - Run `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> digest --mark-hygiene --json` so the hygiene trigger resets cleanly.

## Required Final Report (<= 8 lines)
Return:
1. **Brief before -> after**: `instructions.md` + `memory.md` byte sizes and `coord.py health` status.
2. **Pruned from `coord.db`**: idle workstreams archived, ephemeral notes & announcements pruned.
3. **Removed/Collapsed bullets**: top stale/contradicted/already-enforced items removed or archived.
4. **Orphan files cleaned**: any retired `.t3-project/` files archived & removed (or None).
```
