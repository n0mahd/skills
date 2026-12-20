# Skills

Agent skills shared by every agent harness (Claude Code, Codex, OpenCode, Pi). Each folder is
one skill with a `SKILL.md`.

- `codebase-cleanup`: map a repo's strategy and architecture, then simplify it and remove dead weight (dead code, empty folders, stale references) without changing behaviour.
- `frontend-design`: distinctive, intentional visual design for new or reshaped UI.
- `hexagonal-architecture`: design, assess or migrate a codebase to ports and adapters with DDD, dependency injection and fakes over mocks.
- `parallel-agent-stack`: audit and optimize a machine, toolchain, VCS, or language stack for high parallel-agent density — cutting worktree disk bloat, build/LSP RAM pressure, and slow check loops without capping concurrent agents.
- `privacy-check`: privacy and security gate for apps that hold user data, before merging or deploying.
- `project-coordinator`: permanently configure a T3 Code thread as an autonomous project coordinator that prevents cross-thread conflicts, dispatches isolated worktree workers, maintains `.t3-project/` state, tracks PRs, and checks cross-task gaps.
- `security-audit`: inspect software for malicious behaviour, telemetry and supply-chain risk before installing it.
- `strategic-coding`: approach every coding task strategically: the real need or root cause, related code, fit with the codebase's direction, and leaving it easier to change.

This repo is public. Keep anything personal (hostnames, addresses, usernames, private projects)
out of it.

## Install

```bash
git clone https://github.com/n0mahd/skills.git ~/Skills
```

Then link each folder into your harness's skills directory (for example
`ln -s ~/Skills/privacy-check ~/.claude/skills/`).
