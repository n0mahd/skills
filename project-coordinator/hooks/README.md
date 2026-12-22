# Optional Companion Hooks for `project-coordinator`

Agent harnesses (Claude Code, Codex, Antigravity) intentionally do **not** auto-register executable hooks from inside a skill folder. These companion scripts ship alongside the skill so anyone can opt in and enable mechanical guardrails in under a minute.

Every hook is fronted by `fast-wrapper.sh` (~7 ms POSIX `sh` fast-exit): non-Coordinator repos and git worktrees (`/.t3/worktrees/*`) exit immediately without starting Python.

## Included Guards
| Script | Lifecycle Event | What It Enforces |
| :--- | :--- | :--- |
| `fast-wrapper.sh stay-clean.py` | `PreToolUse` | Blocks direct product edits, hand-editing auto-rendered `board.md` when `coord.db` is active, >25 KB direct source reads, inline builds/tests/SSH CI-debug loops; enforces plain-English Tasks UI & `Merged != Done` before execution; validates `delegate_task` briefs & clean root base; checks active tasks/locks on settle. |
| `fast-wrapper.sh task-sync.py` | `Stop` | Scoped strictly to verified Coordinator sessions (never nags child/batch workers). Verifies native Tasks UI synced after `coord.py` / `board.md` mutations, sweeps unblocked queued tasks in SQLite, and fires idle+busy Context-Health nudges without duplicate replies. |
| `fast-wrapper.sh drift-guard.py` | `SessionStart` | Injects live `.t3-project/coord.db` (or `board.md`) snapshot + 7 Coordinator invariants on startup/resume. |
| `fast-wrapper.sh cadence-refresh.py` | `UserPromptSubmit` / `PreInvocation` | Injects a concise 20-turn alignment refresh (North Star + Reporting Style + invariants) to prevent long-horizon drift. |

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
