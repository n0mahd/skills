# Project Instructions

> Standing brief injected into every worker launched by the Project Coordinator.
> Keep this concise (~1-2 KB) so every worker starts fast with clear rules.

## Goal
<One-line description of what this project / stream of work is optimizing for.>

## Repository & Monorepo Layout
- **Default branch**: `main` (remote: `origin`)
- **Packages / Apps**:
  - `<path>` — <purpose>
- **Semantic hotspots** (serialize if two tasks must edit the same file):
  - `<e.g. root package.json / lockfile, packages/shared-types/, prisma/schema.prisma>`
- **Regenerable / append-only hotspots** (safe to parallelize; rebase + regenerate before merge):
  - `<e.g. generated docs/public/, OpenAPI codegen output, CHANGELOG.md, documents/decisions.md>`

## Branch & PR Conventions
- Branch naming: `feat/<slug>`, `fix/<slug>`, `chore/<slug>`
- Pull requests: Open one draft PR per completed workstream (unless the task says branch-only).
- Never commit `.t3-project/`.

## Verification Bar
Every worker must run the relevant checks before reporting done and include pass/fail summary lines:
- Typecheck: `<command>`
- Lint: `<command>`
- Tests: `<command>`

## Autonomy & Approval Gates
- **Auto-start**: Launch non-conflicting workstreams immediately.
- **Ask user first before**:
  - Merging PRs (unless explicitly requested)
  - Force-pushing or rewriting published git history
  - Running destructive database/infrastructure changes or altering production deploy/CI secrets

## Model Routing (Optional)
- Implementation: inherit default
- Research: inherit default
- Review / Gap check: inherit default
