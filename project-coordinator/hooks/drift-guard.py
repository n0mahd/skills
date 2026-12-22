#!/usr/bin/env python3
"""Project Coordinator SessionStart guard (SQLite-first, Markdown fallback).

Injects a compact live `.t3-project/coord.db` (or `board.md`) snapshot + 7 Coordinator invariants on startup/resume.
Supports Claude Code, Codex, and Antigravity SessionStart contracts.
"""
import json
import os
import re
import sqlite3
import sys


def allow(is_ag: bool) -> int:
    if is_ag:
        print("{}")
    return 0


def find_t3dir(paths: list[str]) -> str | None:
    for root in paths:
        if not root or not os.path.isdir(root):
            continue
        cur = os.path.realpath(root)
        if "/.t3/worktrees/" in cur.replace("\\", "/"):
            return None
        while True:
            t3dir = os.path.join(cur, ".t3-project")
            if os.path.isfile(os.path.join(t3dir, "coord.db")) or os.path.isfile(os.path.join(t3dir, "board.md")):
                return t3dir
            if os.path.exists(os.path.join(cur, ".git")):
                break
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    return None


def read_reporting_style(t3dir: str) -> str:
    inst = os.path.join(t3dir, "instructions.md")
    if not os.path.isfile(inst):
        return "pm-plain-english"
    try:
        m = re.search(r"reporting\s+style[^:\n]*:\s*`?([a-z0-9_-]+)`?", open(inst, "r", encoding="utf-8", errors="replace").read(), re.IGNORECASE)
        return "technical-concise" if (m and "technical" in m.group(1).lower()) else "pm-plain-english"
    except OSError:
        return "pm-plain-english"


def summarize(t3dir: str) -> tuple[bool, str]:
    db = os.path.join(t3dir, "coord.db")
    if os.path.isfile(db):
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
            groups: dict[str, list[str]] = {}
            for tid, st in conn.execute("SELECT id, status FROM tasks WHERE status IN ('waiting','working','ready','merged','queued') ORDER BY status, id").fetchall():
                groups.setdefault(st, []).append(tid)
            locks = [f"{r}({o})" for r, o in conn.execute("SELECT resource, owner FROM locks WHERE expires_at > strftime('%Y-%m-%dT%H:%M:%SZ','now')").fetchall()]
            notes = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
            conn.close()
            parts = [f"{k}: {', '.join(v)}" for k, v in groups.items()]
            if locks:
                parts.append(f"Locks: {', '.join(locks)}")
            if notes:
                parts.append(f"Blackboard notes: {notes}")
            return (True, " | ".join(parts) if parts else "No open tasks in coord.db.")
        except Exception:
            pass
    bp = os.path.join(t3dir, "board.md")
    if not os.path.isfile(bp):
        return (False, "No open tasks.")
    mapping = [("## waiting", "Waiting on You"), ("## working", "Working"), ("## ready", "Ready for Review"), ("## merged", "Merged (Awaiting Deploy)"), ("## queued", "Queued")]
    counts: dict[str, list[str]] = {lbl: [] for _, lbl in mapping}
    sec, hdr = None, False
    for raw in open(bp, "r", encoding="utf-8", errors="replace"):
        line = raw.strip()
        if line.startswith("## "):
            low = line.lower()
            sec = next((lbl for pref, lbl in mapping if low.startswith(pref)), None)
            hdr = False
            continue
        if sec is None or not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if not cells or not hdr:
            hdr = True
            continue
        if all(set(c) <= set(":- ") for c in cells):
            continue
        tid = cells[0].strip("*`~_ ")
        if tid and tid.lower() not in ("-", "—", "none", "n/a") and not tid.startswith("<"):
            counts[sec].append(tid)
    parts = [f"{k}: {', '.join(v)}" for k, v in counts.items() if v]
    return (False, " | ".join(parts) if parts else "No open tasks recorded in board.md.")


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    is_ag = "hookEventName" in data or "conversationId" in data or "workspacePaths" in data
    paths = [p for p in ([data.get("cwd")] + list(data.get("workspacePaths") or [])) if isinstance(p, str) and p] or [os.getcwd()]
    t3dir = find_t3dir(paths)
    if not t3dir:
        return allow(is_ag)

    has_db, summary = summarize(t3dir)
    style = read_reporting_style(t3dir)
    voice = (
        "5. Reporting style (`technical-concise`): concise mobile-scannable subsystem/hardware facts; no raw internal IDs, 40-char SHAs, or log dumps."
        if style == "technical-concise" else
        "5. Reporting style (`pm-plain-english`): Workstream-grouped plain English for a Product Manager (outcomes, live status, decisions; zero SHAs/IDs/file paths); intermediate wake-ups 1–2 lines."
    )
    first = (
        "1. Run `coord.py status` (`.t3-project/coord.db` active; do NOT hand-edit `board.md`), re-read `instructions.md` & `memory.md`, and sync Tasks UI from `coord.py tasks-ui`."
        if has_db else
        "1. Re-read `.t3-project/instructions.md`, `memory.md`, and `board.md`, and re-sync plain-English native Tasks UI."
    )
    msg = (
        "[Project Coordinator Drift Guard — `.t3-project/` detected]\n"
        f"Current snapshot: {summary}\n"
        "If this thread is running as a Project Coordinator:\n"
        f"{first}\n"
        "2. Atomic ledger & blackboard: record every ask before dispatch (`coord.py add`); use `announce` / `note` / `lock` so sibling workers share live context.\n"
        "3. Stay lean: delegate code edits, >25 KB reads, builds/tests, and CI SSH debugging.\n"
        "4. Merged != Done: keep merged tasks awaiting deploy in `merged` (`in_progress` in Tasks UI) until live deploy succeeds.\n"
        f"{voice}\n"
        "6. Fast-forward clean root `<default-branch>` after every merge (single-repo) and sweep unblocked queued tasks.\n"
        "7. Restart/supersede safety: ALWAYS call `task_cancel` on superseded/zombie `taskId`s before launching replacements on shared hosts/hardware."
    )
    if is_ag:
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": msg}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
