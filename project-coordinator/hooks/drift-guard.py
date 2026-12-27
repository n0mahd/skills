#!/usr/bin/env python3
"""Project Coordinator SessionStart guard (SQLite-first, Markdown fallback).

Injects a compact live `.t3-project/coord.db` (or `board.md`) horizon snapshot
(North Star, Workstreams, open tasks, verbatim `## Non-Negotiables`, and Coordinator invariants)
on startup/resume. Supports Claude Code, Codex, and Antigravity SessionStart contracts.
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


def _trim(text: str, limit: int) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= limit else s[: limit - 3].rstrip() + "..."


def read_brief_meta(t3dir: str) -> tuple[str, str, str, str]:
    inst = os.path.join(t3dir, "instructions.md")
    mem = os.path.join(t3dir, "memory.md")
    bloat = ""
    try:
        ib = os.path.getsize(inst) if os.path.isfile(inst) else 0
        mb = os.path.getsize(mem) if os.path.isfile(mem) else 0
        if ib + mb > 10 * 1024:
            bloat = f"Brief bloat warning: instructions.md ({ib} B) + memory.md ({mb} B) > 10 KiB — dispatch Project Hygiene (mini-dream) worker + `coord.py prune`."
    except OSError:
        pass
    if not os.path.isfile(inst):
        return ("", "pm-plain-english", "", bloat)
    try:
        text = open(inst, "r", encoding="utf-8", errors="replace").read()
    except OSError:
        return ("", "pm-plain-english", "", bloat)
    goal, in_goal = "", False
    in_nn = False
    lines = []
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("## "):
            low = s.lower()
            in_goal = low.startswith("## goal")
            in_nn = low.startswith("## non-negotiable")
            continue
        if in_goal and not goal and s and not s.startswith("<"):
            goal = s[:220]
        if in_nn and s:
            lines.append(s)
    nn = "\n".join(lines)
    if len(nn) > 1800:
        nn = nn[:1797].rstrip() + "..."
    m = re.search(r"reporting\s+style[^:\n]*:\s*`?([a-z0-9_-]+)`?", text, re.IGNORECASE)
    style = "technical-concise" if (m and "technical" in m.group(1).lower()) else "pm-plain-english"
    return (goal, style, nn, bloat)


def summarize(t3dir: str) -> tuple[bool, str, str]:
    db = os.path.join(t3dir, "coord.db")
    if os.path.isfile(db):
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
            ws_cols = {r[1] for r in conn.execute("PRAGMA table_info('workstreams')").fetchall()}
            has_ws_status = "status" in ws_cols
            ws_where = "WHERE COALESCE(w.status, 'active') != 'archived' OR COALESCE(ot.open_cnt, 0) > 0" if has_ws_status else ""
            ws_rows = conn.execute(
                "SELECT w.name, w.next_milestone FROM workstreams w "
                "LEFT JOIN (SELECT workstream, COUNT(*) AS open_cnt FROM tasks "
                "WHERE status IN ('waiting','working','ready','merged','queued') GROUP BY workstream) ot "
                f"ON ot.workstream = w.name {ws_where} "
                "ORDER BY CASE WHEN COALESCE(ot.open_cnt, 0) > 0 THEN 0 ELSE 1 END, COALESCE(ot.open_cnt, 0) DESC, w.updated_at DESC"
            ).fetchall()
            ws_lines = [
                f"  - {_trim(n, 40)}" + (f" (Next: {_trim(nxt, 70)})" if (nxt or "").strip() else "")
                for n, nxt in ws_rows[:8]
            ]
            ws_block = ("Workstreams:\n" + "\n".join(ws_lines)) if ws_lines else ""

            groups: dict[str, list[str]] = {}
            merged_trains: set[str] = set()
            merged_count = 0
            cols = {r[1] for r in conn.execute("PRAGMA table_info('tasks')").fetchall()}
            if "release_group" in cols:
                for tid, st, ws, rg in conn.execute(
                    "SELECT id, status, workstream, release_group FROM tasks WHERE status IN ('waiting','working','ready','merged','queued') ORDER BY status, id"
                ).fetchall():
                    groups.setdefault(st, []).append(tid)
                    if st == "merged":
                        merged_count += 1
                        merged_trains.add((rg or ws or "default").strip() or "default")
            else:
                for tid, st in conn.execute(
                    "SELECT id, status FROM tasks WHERE status IN ('waiting','working','ready','merged','queued') ORDER BY status, id"
                ).fetchall():
                    groups.setdefault(st, []).append(tid)
                    if st == "merged":
                        merged_count += 1
            locks = [f"{r}({o})" for r, o in conn.execute("SELECT resource, owner FROM locks WHERE expires_at > strftime('%Y-%m-%dT%H:%M:%SZ','now')").fetchall()]
            notes = conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
            friction = 0
            try:
                has_meta = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() is not None
                last_looper = ""
                if has_meta:
                    row = conn.execute("SELECT value FROM meta WHERE key = 'last_looper_at'").fetchone()
                    last_looper = (row[0] or "") if row else ""
                if last_looper:
                    friction = conn.execute("SELECT COUNT(*) FROM notes WHERE topic = 'friction' AND created_at > ?", (last_looper,)).fetchone()[0]
                else:
                    friction = conn.execute("SELECT COUNT(*) FROM notes WHERE topic = 'friction'").fetchone()[0]
            except Exception:
                friction = 0
            conn.close()
            parts = [f"{k}: {', '.join(v)}" for k, v in groups.items()]
            if merged_count:
                parts.append(f"Release trains: {len(merged_trains) or 1} ({merged_count} merged)")
            if locks:
                parts.append(f"Locks: {', '.join(locks)}")
            if friction:
                parts.append(f"Friction signals: {friction}")
            if notes:
                parts.append(f"Blackboard notes: {notes}")
            return (True, " | ".join(parts) if parts else "No open tasks in coord.db.", ws_block)
        except Exception:
            pass
    bp = os.path.join(t3dir, "board.md")
    if not os.path.isfile(bp):
        return (False, "No open tasks.", "")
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
    return (False, " | ".join(parts) if parts else "No open tasks recorded in board.md.", "")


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

    has_db, summary, ws_block = summarize(t3dir)
    goal, style, non_neg, bloat_warn = read_brief_meta(t3dir)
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
    gl_block = f"North Star: {goal}\n" if goal else ""
    ws_out = f"{ws_block}\n" if ws_block else ""
    nn_block = f"Project Non-Negotiables:\n{non_neg}\n" if non_neg else ""
    bw_block = f"{bloat_warn}\n" if bloat_warn else ""
    msg = (
        "[Project Coordinator Drift Guard — `.t3-project/` detected]\n"
        f"{gl_block}"
        f"Current snapshot: {summary}\n"
        f"{ws_out}{nn_block}{bw_block}"
        "If this thread is running as a Project Coordinator (single-thread long-horizon mode — never suggest starting a fresh thread):\n"
        f"{first}\n"
        "2. Atomic ledger & Quiet-Work blackboard: record every ask before dispatch (`coord.py add`), use `--handoff` on `land`, and keep `note` strictly for `pitfall`/`contract`/`reuse`/`friction` (no ACKs).\n"
        "3. Stay lean: delegate code edits, >25 KB reads, builds/tests, and CI SSH debugging.\n"
        "4. Merged != Done: keep merged tasks awaiting deploy in `merged` (`in_progress` in Tasks UI; 2+ auto-roll up per train) until live deploy succeeds.\n"
        f"{voice}\n"
        "6. Rhythm & Looper: use `coord.py inbox` for quick-reply decisions, `coord.py digest --only-if-active` for 2h Meta zoom-outs & Automated Looper dispatch, and fast-forward clean root after every merge.\n"
        "7. Restart/supersede safety: ALWAYS call `task_cancel` on superseded/zombie `taskId`s before launching replacements on shared hosts/hardware."
    )
    if is_ag:
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": msg}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
