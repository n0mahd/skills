# Worker Brief Templates

Copy and adapt the appropriate template when calling `delegate_task`. Replace `<placeholders>` with concrete values.

---

## 1. L1 Implementation Worker (`role: "implementation"`, `isolation: "worktree"`, `mode: "async"`)

```markdown
## Task
<Clear, self-contained description of what to build or fix and what "done" looks like.>

## Standing Project Rules
<Paste key rules from .t3-project/instructions.md: target branch, PR policy, coding conventions, approval gates.>

## Relevant Project Memory
<Paste relevant decisions, invariants, and pitfalls from .t3-project/memory.md.>
- Full project notes (read-only, do not edit): <abs-path-to-repo>/.t3-project/

## Scope & Ownership
- **Owned paths/packages**: <e.g. packages/api/src/billing/**, apps/web/src/billing/**>
- **Off-limits (active sibling workers)**: <e.g. packages/db/schema/**, apps/web/src/routes.ts> — if you discover you MUST touch an off-limits file, stop and report it rather than editing it.
- Do not modify `.t3-project/` or unrelated files.

## Verification
Run and verify before reporting done:
- <exact build/typecheck/lint/test commands>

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
5. **Memory updates**: any new pitfalls, invariants, or architectural decisions worth remembering (or "None")
6. **Gaps / Follow-ups**: any cross-package seams, missing pieces, or off-limits changes needed (or "None")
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
2. **Cross-workstream seams & gaps**: mismatched API/UI types, missing glue code, unhandled migrations, missing env/config wiring, requirements dropped between tasks.
3. **Merge conflict risk**: shared files modified by multiple branches.
4. **Rule compliance**: adherence to repo conventions and project instructions.

## Constraints
- Read-only review: do NOT edit files or push commits.
- Report only concrete, verified findings with exact file/line or branch references.

## Required Output
- **Blocking issues / bugs** (must fix before merge)
- **Cross-task gaps** (missing pieces between workstreams)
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
