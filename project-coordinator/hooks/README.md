# Optional Companion Hooks for `project-coordinator`

Agent harnesses (Claude Code, Codex, Antigravity) intentionally do **not** auto-register executable hooks from inside a skill folder. These companion scripts ship alongside the skill so anyone can opt in and enable mechanical guardrails in under a minute.

Every hook is fronted by `fast-wrapper.sh` (~2–7 ms POSIX `sh` fast-exit): Antigravity inner `PreInvocation` calls (`invocationNum != 0`), non-Coordinator repos, and git worktrees (`/.t3/worktrees/*`) exit immediately without starting Python.

## Included Guards
| Script | Event Name (`MIXTAPE_HOOK_EVENT` / arg) | Lifecycle Event | What It Enforces |
| :--- | :--- | :--- | :--- |
| `stay-clean.py` | `pre-tool-use` / `PreToolUse` | `PreToolUse` | Blocks direct product edits, hand-editing auto-rendered `board.md` when `coord.db` is active, >25 KB direct source reads, inline builds/tests/SSH CI-debug loops; enforces plain-English Tasks UI & `Merged != Done` before execution; validates `delegate_task` briefs & clean root base; checks active tasks/locks on settle. |
| `task-sync.py` | `stop` / `Stop` | `Stop` | Scoped strictly to verified Coordinator sessions (never nags child/batch workers). Verifies native Tasks UI synced after `coord.py` / `board.md` mutations, sweeps unblocked queued tasks in SQLite, and fires idle+busy Context-Health nudges without duplicate replies. |
| `drift-guard.py` | `session-start` / `SessionStart` | `SessionStart` | Injects live `.t3-project/coord.db` (or `board.md`) snapshot — including merged release trains and friction signal counts — plus Coordinator invariants on startup/resume. |
| `cadence-refresh.py` | `user-prompt` / `UserPromptSubmit` / `PreInvocation` | `UserPromptSubmit` / `PreInvocation` | Injects a concise 20-turn alignment refresh (North Star, Reporting Style, Quiet-Work handoffs, Release-Train rollup, and 2h Meta / Looper reminders) **and** handles the on-demand `"update digest"` (or `"digest update"`, case-insensitive) trigger across Antigravity (`PreInvocation` `invocationNum == 0` via `lastUserInput`), Claude Code (`UserPromptSubmit` via `prompt`), and Codex (`BeforeAgent` via `prompt`) — stripping injected boilerplate/citations so only real user prompts trigger the 3-block digest (`Moved` / `#1 Slowdown & Fix` / `Needs Your Tap`). Inner Antigravity `PreInvocation` calls (`invocationNum != 0`) still fast-exit in pure POSIX `sh`. |

## Invocation Modes (`fast-wrapper.sh`)
`fast-wrapper.sh` supports two portable invocation styles (no external hook manager required):
1. **Standalone per-script mode (backwards-compatible)**: `fast-wrapper.sh stay-clean.py`
2. **Single-entrypoint event dispatch (`${MIXTAPE_HOOK_EVENT:-$1}`)**: pass the event name as `$1` (e.g. `fast-wrapper.sh pre-tool-use`) or set `MIXTAPE_HOOK_EVENT=<event>` (`session-start`, `user-prompt`, `pre-tool-use`, `stop`) and call `fast-wrapper.sh` with no arguments — handy for unified hook managers that route multiple lifecycle events through one wrapper script.

Replace `<SKILL_DIR>` below with the absolute path to your installed `project-coordinator` folder (e.g., `~/.claude/skills/project-coordinator`, `~/.codex/skills/project-coordinator`, or `~/.gemini/config/skills/project-coordinator`).

---

## Antigravity (`~/.gemini/config/hooks.json`)

```json
{
  "project-coordinator-stay-clean": {
    "PreToolUse": [
      {
        "matcher": "Edit|Write|Bash|Read|(edit|write|read)_file|(run|exec)_command|apply_patch|delegate_task|t3_thread_organize|tool_call|call_mcp_tool|update_(steps|plan)|[Tt]odo[Ww]rite|Task(Create|Update)",
        "hooks": [
          { "type": "command", "command": "<SKILL_DIR>/hooks/fast-wrapper.sh stay-clean.py", "timeout": 5 }
        ]
      }
    ]
  },
  "project-coordinator-task-sync": {
    "Stop": [
      { "type": "command", "command": "<SKILL_DIR>/hooks/fast-wrapper.sh task-sync.py", "timeout": 10 }
    ]
  },
  "project-coordinator-drift-guard": {
    "SessionStart": [
      { "type": "command", "command": "<SKILL_DIR>/hooks/fast-wrapper.sh drift-guard.py", "timeout": 5 }
    ]
  },
  "project-coordinator-cadence-refresh": {
    "PreInvocation": [
      { "type": "command", "command": "<SKILL_DIR>/hooks/fast-wrapper.sh cadence-refresh.py", "timeout": 5 }
    ]
  }
}
```

## Claude Code (`~/.claude/settings.json`)

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Edit|Write|Bash|Read|(edit|write|read)_file|(run|exec)_command|apply_patch|delegate_task|t3_thread_organize|tool_call|call_mcp_tool|update_(steps|plan)|[Tt]odo[Ww]rite|Task(Create|Update)",
        "hooks": [
          { "type": "command", "command": "<SKILL_DIR>/hooks/fast-wrapper.sh stay-clean.py", "timeout": 5 }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          { "type": "command", "command": "<SKILL_DIR>/hooks/fast-wrapper.sh task-sync.py", "timeout": 10 }
        ]
      }
    ],
    "SessionStart": [
      {
        "hooks": [
          { "type": "command", "command": "<SKILL_DIR>/hooks/fast-wrapper.sh drift-guard.py", "timeout": 5 }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          { "type": "command", "command": "<SKILL_DIR>/hooks/fast-wrapper.sh cadence-refresh.py", "timeout": 5 }
        ]
      }
    ]
  }
}
```
