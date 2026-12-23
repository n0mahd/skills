#!/usr/bin/env python3
"""Project Coordinator UserPromptSubmit / PreInvocation cadence refresh (every 20 user turns).

Supports Claude Code (`UserPromptSubmit`), Codex (`BeforeAgent`), and Antigravity (`PreInvocation`, `invocationNum == 0`).
"""
import json
import os
import re
import sys

REFRESH_INTERVAL = 20
MARKERS = ("project-coordinator", ".t3-project/board.md", ".t3-project/instructions.md", "coord.py")


def allow(is_ag: bool) -> int:
    if is_ag:
        print("{}")
    return 0


def find_root(paths: list[str]) -> str | None:
    for root in paths:
        if not root or not os.path.isdir(root):
            continue
        cur = os.path.realpath(root)
        if "/.t3/worktrees/" in cur.replace("\\", "/"):
            return None
        while True:
            t3dir = os.path.join(cur, ".t3-project")
            if os.path.isfile(os.path.join(t3dir, "coord.db")) or os.path.isfile(os.path.join(t3dir, "board.md")):
                return cur
            if os.path.exists(os.path.join(cur, ".git")):
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    return None


def inspect_session(transcript_path: str) -> tuple[bool, int]:
    if not transcript_path or not os.path.isfile(transcript_path):
        return (False, 0)
    try:
        lines = open(transcript_path, "r", encoding="utf-8", errors="replace").readlines()
    except OSError:
        return (False, 0)
    sample = "".join(lines[:60] + lines[-120:]).lower()
    if not any(m in sample for m in MARKERS):
        return (False, 0)
    turns = 0
    for line in lines:
        if '"USER_INPUT"' in line or '"type":"user"' in line or '"type": "user"' in line or '"role":"user"' in line or '"role": "user"' in line:
            try:
                e = json.loads(line)
                if not isinstance(e, dict):
                    continue
                t = e.get("type")
                if t == "USER_INPUT":
                    turns += 1
                elif t == "user":
                    c = (e.get("message") or {}).get("content")
                    if (isinstance(c, str) and c.strip()) or (isinstance(c, list) and any(isinstance(b, dict) and b.get("type") != "tool_result" for b in c)):
                        turns += 1
                elif t == "response_item":
                    p = e.get("payload") or {}
                    if p.get("type") == "message" and p.get("role") == "user":
                        turns += 1
            except Exception:
                pass
    return (True, turns)


def extract_goal_and_style(repo_root: str) -> tuple[str, str]:
    inst = os.path.join(repo_root, ".t3-project", "instructions.md")
    if not os.path.isfile(inst):
        return ("", "pm-plain-english")
    try:
        text = open(inst, "r", encoding="utf-8", errors="replace").read()
    except OSError:
        return ("", "pm-plain-english")
    goal, in_goal = "", False
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("## "):
            in_goal = s.lower().startswith("## goal")
            continue
        if in_goal and s and not s.startswith("<"):
            goal = s[:220]
            break
    m = re.search(r"reporting\s+style[^:\n]*:\s*`?([a-z0-9_-]+)`?", text, re.IGNORECASE)
    return (goal, "technical-concise" if (m and "technical" in m.group(1).lower()) else "pm-plain-english")


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    is_ag = "invocationNum" in data or "hookEventName" in data or "conversationId" in data
    if is_ag and int(data.get("invocationNum") or 0) != 0:
        return allow(True)

    paths = [p for p in ([data.get("cwd")] + list(data.get("workspacePaths") or [])) if isinstance(p, str) and p] or [os.getcwd()]
    root = find_root(paths)
    if not root:
        return allow(is_ag)

    ok, turns = inspect_session(data.get("transcript_path") or data.get("transcriptPath") or "")
    if not ok or (turns + 1) % REFRESH_INTERVAL != 0:
        return allow(is_ag)

    next_turn = turns + 1
    goal, style = extract_goal_and_style(root)
    gl = f"North Star: {goal}\n" if goal else ""
    vl = (
        "- Voice (`technical-concise`): concise mobile-scannable subsystem facts; no raw internal IDs, 40-char SHAs, or log dumps.\n"
        if style == "technical-concise" else
        "- Voice (`pm-plain-english`): Workstream-grouped plain English for a Product Manager (outcomes & live status, zero SHAs/IDs/code paths).\n"
    )
    msg = (
        f"[Coordinator Periodic Alignment Refresh — Turn {next_turn}]\n{gl}"
        "Quick drift check:\n"
        f"{vl}"
        "- Ledger & Quiet-Work: use `coord.py`, keep `Merged != Done`, sync Tasks UI (`coord.py tasks-ui`, release-train rollups), require `--handoff` on `land` (no-ACK notes), and use `coord.py inbox` for decisions.\n"
        "- Rhythm & Looper: check `coord.py digest --only-if-active` for 2h Meta zoom-outs and Automated Looper triggers when friction accumulates.\n"
        "- Stay lean & safe: delegate code edits, large reads, builds/tests, and CI SSH debugging; `task_cancel` superseded tasks before replacing on shared hardware."
    )
    if is_ag:
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
