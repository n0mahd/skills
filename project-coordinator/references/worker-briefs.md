# Worker Brief Templates

Copy and adapt the appropriate template when calling `delegate_task`. Replace `<placeholders>` with concrete values.

---

## 1. L1 Implementation Worker (`role: "implementation"`, `isolation: "worktree"` or `"shared"` in multi-repo containers, `mode: "async"`)

```markdown
## Task
<Clear, self-contained description of what to build or fix and what "done" looks like.>

## Standing Project Rules
<Paste key rules from .t3-project/instructions.md: target branch, PR policy, coding conventions, approval gates.>

## Relevant Project Memory & Shared Blackboard
<Paste relevant decisions, invariants, and pitfalls from .t3-project/memory.md.>
- Full project notes (read-only, do not hand-edit): `<abs-workspace-root>/.t3-project/`
- **Shared SQLite blackboard (`coord.py`)** *(auto-discovers `coord.db` from git worktrees; pass `--root <abs-workspace-root>` in multi-repo containers)*:
  - At start & before opening PR: `python3 <skill-dir>/scripts/coord.py context` (check Coordinator announcements, sibling notes, and active locks).
  - Share mid-flight pitfalls/contract seams with siblings: `python3 <skill-dir>/scripts/coord.py note --author <worker-id> --task <task-id> --topic pitfall --message "..."`.
  - If acquiring a shared hardware/host lock: `python3 <skill-dir>/scripts/coord.py lock <resource> --owner <worker-id> --task <task-id>` (released automatically on `land` or via `unlock`).
  - On completion, log verified result: `python3 <skill-dir>/scripts/coord.py land <task-id> --author <worker-id> --branch <branch> --pr <url> --sha <sha> --verification "..." --proof "..." --status ready`.

## Scope & Ownership
- **Owned paths/packages**: <e.g. packages/api/src/billing/**, apps/web/src/billing/**>
- **Shared resource / device lock (if any)**: <e.g. none, or exclusive hold on iOS Simulator / physical device>
- **Off-limits (active sibling workers)**: <e.g. packages/db/schema/**, apps/web/src/routes.ts> — if you discover you MUST touch an off-limits file, stop and report it rather than editing it.
- Do not modify `.t3-project/` or unrelated files.

## Pre-PR Self-Check (Top Recurring Rejections)
<Paste the 3–5 recurring review-rejection items from .t3-project/instructions.md so this PR passes its first review cleanly.>

## Verification & Real-Target Proof
Run and verify before reporting done:
- <exact build/typecheck/lint/test commands>
- **Repo verification skill (if present, e.g. `.agents/skills/verify/SKILL.md`):** Read and run its required proof steps for every surface you touched.
- **No unit-test-only sign-off on user-visible changes:** If you changed UI, layout, CSS, desktop/mobile apps, overlays, or live runtime behavior, run the real target (app/browser/CLI), capture real screenshots of every affected state, and visually inspect every screenshot before reporting done. Never claim a visual or runtime bug is fixed from unit tests or mocks alone; if the target environment is unavailable, mark Status as `Blocked` or explicitly list what remains unverified.

## Git & PR
- Branch name: <e.g. feat/billing-webhooks>
- Commit cleanly with descriptive messages.
- <Open a draft PR / Open a PR / Leave committed on branch without PR — per instructions.md>
- Do NOT call `watch_pull_request` (the Coordinator manages PR watching).

## Sub-agents (Level 2)
<Choose one:>
- **Not authorized**: Do this work directly without spawning sub-agents.
- **Authorized (read-only / verification only)**: You may spawn native read-only sub-agents for parallel codebase exploration, test/typecheck runs, or an independent self-review before finishing. Do NOT spawn sub-agents that edit files, and do NOT allow nested sub-agents (max depth 2).

## Required Final Report (keep under 25 lines)
Return:
1. **Status**: Done | Blocked | Needs Decision
2. **Branch & PR**: `<branch>` / `<PR URL or none>`
3. **Files changed**: bullet list of key files
4. **Verification**: exact commands run + pass/fail summary
5. **Proof of execution**: real-target / visual proof inspected (screenshot paths, live command output, E2E checks) AND anything still unverified
6. **Memory updates**: any new pitfalls, invariants, or architectural decisions worth remembering (or "None")
7. **Gaps / Follow-ups / Deploy Notes**: any cross-package seams, missing pieces, post-merge migration/env/deploy steps required, or off-limits changes needed (or "None")
```

---

## 2. L1 Read-Only Explorer / Ownership Mapper (`role: "research"`, `isolation: "shared"`, `mode: "async"` or `"wait"`)

Use this to keep the Coordinator's context window clean when mapping monorepo packages, tracing bugs, or checking file overlap before dispatching.

```markdown
## Research Goal
<Question to answer or tasks whose file/package impact needs mapping.>

## Constraints
- Read-only: do NOT edit any files or change git state.
- Keep your response concise (under 30 lines).

## Required Output
- Relevant packages and exact file/module paths
- **Semantic hotspots** (shared contracts, lockfiles, same source files — require serialization) vs. **regenerable/append-only hotspots** (generated docs/codegen, append-only logs — safe to parallelize and regenerate on rebase)
- True ordering dependencies vs. independent tasks
- Short recommendation on what can run in parallel immediately vs. what must be sequenced
```

---

## 3. L1 Integration & Gap Reviewer (`role: "review"`, `isolation: "shared"`, `mode: "async"`)

Run after a batch of parallel workers finishes (or on any high-risk PR) as a fresh `delegate_task`.

```markdown
## Review & Gap-Check Goal
Review the completed workstreams below against the user's goal and check for bugs, conflicts, and cross-package gaps.

## Original User Goal
<Brief restatement of the user's request / milestone.>

## Completed Workstreams to Inspect
<List each task ID, branch name, PR URL, and 1-line summary.>

## Standing Rules & Memory
<Paste key invariants/pitfalls from instructions.md and memory.md.>

## What to Check (Read-Only)
1. **Correctness & regressions**: logic bugs, edge cases, missing error handling, weak tests.
2. **Architectural fit (no hacky workarounds)**: Is the feature/fix built the same clean way as sibling features, or is it stacking a brittle workaround on top of an architectural mismatch?
3. **Real-target & visual proof (BLOCKING for user-visible changes)**: Did the worker run the repo's verification skill (`$verify` if present) and actually verify the real target (screenshots visually inspected, live app/browser run, or E2E)? If a UI, layout, desktop/mobile app, overlay, or runtime PR only ran unit tests/mocks with no real executed proof, return **`Needs Fixes`** — NEVER `Ready`.
4. **Cross-workstream seams, gaps & deploy readiness**: mismatched API/UI types, missing glue code, unhandled migrations, missing env/config or post-merge deploy/smoke-check wiring, requirements dropped between tasks.
5. **Merge conflict risk**: shared files modified by multiple branches.
6. **Rule compliance**: adherence to repo conventions and project instructions.

## Constraints
- Read-only review: do NOT edit files or push commits.
- Report only concrete, verified findings with exact file/line or branch references.

## Required Output
- **Blocking issues / bugs** (must fix before merge — including missing real-target/visual proof)
- **Architectural fit & cross-task gaps** (workarounds or missing pieces between workstreams)
- **Merge conflict hotspots** (which branches collide on which files)
- **Verdict**: Ready | Needs Fixes
```

---

## 4. L1 PR CI / Review Fixer (`role: "implementation"`, `isolation: "worktree"`, `mode: "async"`)

Use when `watch_pull_request` wakes the Coordinator on CI failures, review feedback, or merge conflicts.

```markdown
## Task
Fix the CI failures / review comments / merge conflicts on PR <PR URL> (branch `<branch>`).

## What Failed or Was Requested
<Paste exact failing check summary, review comments, or conflict details.>

## Instructions
- Check out `<branch>` in your worktree (`git fetch origin <branch> && git checkout -B <branch> origin/<branch>`).
- Address every item cleanly, run verification commands, commit, and push to `<branch>`.
- Do NOT force-push unless explicitly approved. Do NOT call `watch_pull_request`.

## Verification
- <exact commands>

## Required Final Report (under 20 lines)
- Fixed items, verification results, new head SHA, and any review comments that need a product decision from the user.
```

---

## 5. L1 Interactive UX Prototype Builder (`role: "design"`, `isolation: "worktree"` or `"shared"`, `mode: "async"`)

Use before dispatching production code for net-new or multi-screen UI flows so the user can click through the experience on mobile/desktop first.

```markdown
## Prototype Goal
Build a high-fidelity, clickable interactive prototype for <feature / user journey> so the user can test and approve the UX before production coding begins.

## End-to-End Navigation & Fidelity Requirements
- **Entry points from existing app surfaces**: Wire realistic navigation from existing screens (e.g., Home, Settings, active detail view) — never deliver an isolated screen detached from how users actually reach and exit it.
- **Interactive states**: Include primary happy path, toggle/settings states, empty/loading states, and theme/RTL/viewport toggles relevant to the app.
- **Real visual verification**: Render and inspect at target viewport sizes (including mobile width, zero horizontal overflow, zero console errors, all custom fonts loaded).
- **Shareable preview**: Publish or serve a live clickable preview URL reachable from the user's phone/desktop (never localhost-only).

## Constraints
- Keep prototype files strictly in the designated prototype/cache directory; do not modify production app code.
- Keep your final report under 20 lines with the live preview URL, covered journeys, and open UX decisions for the user.
```

---

## 6. L1 Parallel Root-Cause Specialist Auditor (`role: "research"`, `isolation: "shared"`, `mode: "async"`)

Fan out 2–3 of these in parallel (each owning one disjoint subsystem) when a hard bug spans multiple subsystems or survived an initial fix attempt.

```markdown
## Subsystem Audit Target
You are a **read-only root-cause auditor** for `<specific subsystem — e.g. touch driver / auth refresh / USB power domain>`. Do NOT edit files, push commits, or spawn sub-agents.

## Observed Symptoms & Context
<Exact user-observed symptoms, recent commits/regressions, and pointers to relevant logs or `.t3-project/memory.md`.>

## What to Prove
1. Pinpoint the exact root cause (file, line, commit, or protocol/state mismatch) — distinguish verified facts from hypotheses.
2. Identify the smallest clean architectural fix (no brittle workarounds) and any interactions with sibling subsystems (`<list sibling auditor scopes>`).
3. Specify the exact real-target verification check that proves the fix worked.

## Required Final Report (under 20 lines)
- **Root cause (verified)** with exact file/line/commit evidence
- **Minimal clean fix**
- **Verification check** & **confidence level**
```

---

## 7. L1 Pull-Worker Batch Swarm Member (`role: "implementation"`, `isolation: "worktree"`, `mode: "async"`)

Opt-in for decomposable high-fanout waves (5+ independent subtasks seeded into `coord.db` with `--kind subtask --pool <wave-slug>`). Spawn `K=2–4` workers in parallel to drain the pool without waking the Coordinator on every subtask.

```markdown
## Batch Queue Worker Assignment
You are **Batch Worker `<worker-id>`** draining subtask pool `<wave-slug>` via `<skill-dir>/scripts/coord.py` (workspace root: `<abs-workspace-root>`). Do NOT spawn sub-agents and do NOT hand-edit `.t3-project/board.md`.

## Standing Rules & Verification Bar
<Paste key rules, verification commands, and Top Recurring Review Rejections from .t3-project/instructions.md.>

## Claim -> Build -> Verify -> Land Loop
Repeat until `coord.py claim` returns `{"claimed": null}`:
1. **Check blackboard**: `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> context --pool <wave-slug>`
2. **Claim atomically**: `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> --json claim --owner <worker-id> --pool <wave-slug>` (if `claimed` is `null`, stop and report summary).
3. **Sync base & branch**: `git fetch origin && git checkout -B <branch-prefix>/<task-id> origin/<default-branch>` (respecting any `announce` base-branch shift).
4. **Implement & verify**: Stay strictly within the claimed task's `owned_paths`, run all required verification + real-target proof, commit, push, and open a PR (do NOT call `watch_pull_request`).
5. **Share discoveries**: If you hit a reusable pitfall or contract quirk, post `coord.py note --author <worker-id> --task <task-id> --topic pitfall --message "..."`.
6. **Land**: `python3 <skill-dir>/scripts/coord.py --root <abs-workspace-root> land <task-id> --author <worker-id> --branch <branch> --pr <pr-url> --sha <sha> --verification "<summary>" --proof "<proof>" --status ready`.
   - If blocked on a product decision or off-limits conflict, run `coord.py update <task-id> --status waiting --stage "needs decision" --details "<why>"`, post a `note`, and move on to the next claimable subtask.

## Required Final Report (under 25 lines)
List every `<task-id>` landed (branch, PR URL, verification summary), any `<task-id>` moved to `waiting`, and key notes posted to the blackboard.
```
