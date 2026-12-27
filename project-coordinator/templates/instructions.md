# Project Instructions

> Standing brief injected into every worker launched by the Project Coordinator.
> Keep this concise (~1-2 KB) so every worker starts fast with clear rules.

## Non-Negotiables (Always Enforce)
> Keep this block terse (5–8 numbered rules, <=1.8 KB). Coordinator hooks automatically re-inject it on SessionStart, after every compaction, and every 10 turns. Keep `instructions.md` + `memory.md` <= 10 KiB total.
1. **Lead model & single-thread horizon:** Run Coordinator on a strong reasoning model directly (never an auto-delegating Flash wrapper). Stay in one continuous Coordinator thread indefinitely (never suggest starting a fresh thread); trust `.t3-project/` ground truth over compaction summaries.
2. **Real-target proof (mandatory):** Verify every UI/runtime/hardware change on the real compiled target with real data — never toy empty fixtures or mock renders. Lifted user approval gates never waive proof.
3. **Compact worker returns:** Workers log full handoffs in `coord.py land --handoff` and return <=8 lines to the Coordinator.

## Goal
<One-line description of what this project / stream of work is optimizing for.>

## Repository, Delivery Mode & Topology
- **Workspace topology**: `<single-repo | multi-repo-container>`
- **Default branch**: `main` (remote: `origin`; for `multi-repo-container`, list each child repo, branch, and upstream remote below)
- **Delivery mode**: `<pr-auto-merge-when-verified | pr-user-approval | local-ff-merge | upstream-pr>`
- **Reporting style**: `<pm-plain-english | technical-concise>` *(default: `pm-plain-english` — plain English grouped by Workstream, zero SHAs/IDs/file paths; use `technical-concise` only for low-level kernel/hardware bring-up)*
- **WIP ceiling**: Flat Lead + Workers (`<=8–10` active workers max; `1–2` active workstreams/WIP branches at a time)
- **Fix-forward policy**: `strict` for auth, payments, data-loss, security, and privacy; `fix-forward` default for low-risk UI/internal polish (ship small follow-up fixes rather than burning cycles reverting/rebuilding)
- **Quiet-work & DRY discipline**: Strict No-ACK blackboard (`coord.py note` strictly for `pitfall`, `contract`, `reuse`, `friction`), concise 1–3 bullet `--handoff` on `coord.py land`, and reuse existing helpers (log new shared helpers with `--topic reuse`)
- **Scheduled rhythm & automated Looper**: Activity-gated periodic digest (`coord.py digest --only-if-active`, silent when idle), 2-hour Meta zoom-out (`--mark-meta`), optional 24-hour Daily Sweep, and automated Looper dispatch (max 1 active) when `looper_recommended: true` (`--mark-looper`)
- **Machine topology**:
  - Coordinator / build host: `<e.g. build-server (headless)>`
  - Live user UI / deploy targets: `<e.g. laptop desktop, production host, physical device — never confuse headless coordinator host with user's live machine>`
- **Packages / Apps**:
  - `<path>` — <purpose>
- **Semantic hotspots** (serialize if two tasks must edit the same file):
  - `<e.g. root package.json / lockfile, packages/shared-types/, prisma/schema.prisma>`
- **Regenerable / append-only hotspots** (safe to parallelize; rebase + regenerate before merge):
  - `<e.g. generated docs/public/, OpenAPI codegen output, CHANGELOG.md, documents/decisions.md>`
- **Shared hardware / device locks** (at most one worker at a time):
  - `<e.g. physical test device ADB, remote iOS Simulator, or "None">`

## Branch & PR Conventions
- Branch naming: `feat/<slug>`, `fix/<slug>`, `chore/<slug>`
- Pull requests: `<Open one draft PR per completed workstream | Direct local-ff-merge onto main per delivery mode>`
- Never commit `.t3-project/`.

## Verification Bar
Every worker must run the relevant checks before reporting done and include pass/fail summary lines:
- Typecheck: `<command>`
- Lint: `<command>`
- Tests: `<command>`
- Repo verification skill (if present): `<e.g. .agents/skills/verify/SKILL.md or "None">`

## Top Recurring Review Rejections (Pre-PR Self-Check)
Keep this to the top 3–5 recurring pitfalls mined from `memory.md` so PRs pass first review cleanly:
- `<e.g. No hardcoded OS paths in tests — use cross-platform root helpers>`
- `<e.g. Validate symlink/path boundaries on every file read/write>`
- `<e.g. Capture & visually inspect real rendered screenshots for any UI/layout change>`

## Definition of Done (Task Completion Gate)
A task is marked **Done** (in `board.md` and the native Tasks UI) ONLY after all applicable gates pass:
- [ ] Implementation complete within assigned scope (every symptom in the user's ask addressed)
- [ ] Automated checks (typecheck/lint/tests) & CI green
- [ ] Real-target / visual verification proof inspected (required for any user-visible/runtime change)
- [ ] Independent review passed (and cross-task gap check passed for multi-task batches)
- [ ] Merged to default branch _(unless the task is explicitly PR-only or branch-only)_
- [ ] Deployed & post-deploy verified where the user runs it: `<deploy workflow / smoke check command, or "N/A — no deploy step">`

## Autonomy & Approval Gates
- **Auto-start**: Launch non-conflicting workstreams immediately. Do not re-confirm actions explicitly requested in the user's message (update this section immediately whenever the user lifts or adds a gate).
- **Ask user first before**:
  - `<Merging PRs — remove if delivery mode is pr-auto-merge-when-verified or local-ff-merge>`
  - Force-pushing or rewriting published git history
  - Running destructive database/infrastructure changes or altering production deploy/CI secrets

## Model Routing (Optional)
- **Low tier** (`<fast/efficient model, High effort — or flagship, Low effort>`): scripted deploys & release syncs, routine triage/status, scheduled Daily Sweeps & activity-gated digests, read-only codebase/ownership exploration, simple mechanical chores.
- **Medium tier (default)** (`<flagship model, Medium effort>`): feature/bug implementation, independent non-pedantic reviews, PR fixers, QA/verification, automated Looper fixes.
- **High tier** (`<flagship model, High/Extra-High effort — never max>`): complex architecture, hard multi-subsystem root-cause swarms, security/privacy/high-blast-radius changes (DB migrations, auth/secrets, tricky CI debugging).
- **Guardrails**: Keep implementers, reviewers, PR fixers, and Loopers on the same `(model, effort)` pair for KV prefix-cache reuse (use Low tier for self-contained runs), and never route DB migrations, auth/secrets, or tricky CI debugging to the fast Low-tier model.
