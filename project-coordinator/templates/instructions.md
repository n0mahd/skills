# Project Instructions

> Standing brief injected into every worker launched by the Project Coordinator.
> Keep this concise (~1-2 KB) so every worker starts fast with clear rules.

## Goal
<One-line description of what this project / stream of work is optimizing for.>

## Repository, Delivery Mode & Topology
- **Default branch**: `main` (remote: `origin`)
- **Delivery mode**: `<pr-auto-merge-when-verified | pr-user-approval | local-ff-merge>`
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
- **Auto-start**: Launch non-conflicting workstreams immediately.
- **Ask user first before**:
  - `<Merging PRs — remove if delivery mode is pr-auto-merge-when-verified or local-ff-merge>`
  - Force-pushing or rewriting published git history
  - Running destructive database/infrastructure changes or altering production deploy/CI secrets

## Model Routing (Optional)
- Implementation: inherit default
- Research: inherit default
- Review / Gap check: inherit default
