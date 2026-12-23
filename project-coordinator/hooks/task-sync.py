#!/usr/bin/env python3
"""Project Coordinator Stop guard (SQLite-first, Markdown fallback).

Scoped strictly to verified Project Coordinator sessions (never nags shared or batch-swarm workers).
Checks:
  1. Native Tasks UI synced after any `coord.py` or `board.md` mutation (suggests `coord.py tasks-ui`).
  2. Unblocked queued tasks left idle in `coord.db`.
  3. Idle + busy-thread Context-Health nudges with the Antigravity anti-duplicate rule.

Supports Claude Code, Codex, and Antigravity Stop contracts.
"""
import hashlib
import json
import os
import re
import sqlite3
import sys

TASK_TOOLS = {"TaskCreate", "TaskUpdate", "TodoWrite", "update_plan", "update_steps", "todowrite"}
EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "edit_file", "write_file", "apply_patch"}
SHELL_TOOLS = {"Bash", "bash", "run_command", "exec_command", "shell"}
COORD_MUTATE_RE = re.compile(r"\bcoord\.py\b[^\n]*\b(?:add|update|claim|land|workstream)\b")
COORDINATOR_SKILL_RE = re.compile(r"(?:^|[\s`\"'/])(?:\$|/)project-coordinator\b|project-coordinator/SKILL\.md", re.IGNORECASE)
DELEGATE_BRIEF_MARKERS = (
    "## required final report",
    "read-only, do not edit",
    "do not modify `.t3-project/`",
    "## batch queue worker assignment",
    "do not hand-edit `.t3-project/board.md`",
    "do not spawn sub-agents",
)
UNDEPLOYED_RE = re.compile(
    r"(?:\bdeploying\s+(?:in|with|next|soon|later|at|after|via|on)\b|\b(?:still|currently)\s+deploying\b"
    r"|\(\s*deploying\b|\b(?:awaiting|pending|queued\s+for|waiting\s+(?:on|for|to))\s+(?:[\w-]+\s+){0,2}deploy(?:ment)?\b"
    r"|\bnot\s+(?:yet\s+)?deployed\b|\bundeployed\b|\bafter\s+merge\b)",
    re.IGNORECASE,
)
IDLE_TOKENS, IDLE_TURNS = (180_000, 320_000, 500_000), (120, 200, 320)
BUSY_TOKENS, BUSY_TURNS = (250_000, 400_000, 600_000), (160, 260, 400)


def allow(is_ag: bool) -> int:
    if is_ag:
        print("{}")
    return 0


def parse_input(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            p = json.loads(raw)
            return p if isinstance(p, dict) else {"raw": raw}
        except Exception:
            return {"raw": raw}
    return {}


def find_t3dir(paths: list[str]) -> str | None:
    for root in paths:
        if not root or not os.path.isdir(root):
            continue
        cur = os.path.realpath(root)
        if "/.t3/worktrees/" in cur.replace("\\", "/"):
            continue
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


def is_user_turn(e: dict) -> bool:
    t = e.get("type")
    if t == "USER_INPUT":
        return True
    if t == "user":
        c = (e.get("message") or {}).get("content")
        return bool(c.strip()) if isinstance(c, str) else any(isinstance(b, dict) and b.get("type") != "tool_result" for b in (c or []))
    if t == "response_item":
        p = e.get("payload") or {}
        return p.get("type") == "message" and p.get("role") == "user"
    return False


def tool_calls_of(e: dict) -> list[tuple[str, object]]:
    out, t = [], e.get("type")
    if t == "PLANNER_RESPONSE":
        for tc in e.get("tool_calls") or []:
            if isinstance(tc, dict):
                out.append((str(tc.get("name") or ""), tc.get("args")))
    elif t == "assistant":
        for b in (e.get("message") or {}).get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                out.append((str(b.get("name") or ""), b.get("input")))
    elif t == "response_item":
        p = e.get("payload") or {}
        if p.get("type") in ("function_call", "custom_tool_call"):
            out.append((str(p.get("name") or ""), p.get("arguments") or p.get("input")))
    return out


def tokens_of(e: dict) -> int:
    t = e.get("type")
    if t == "PLANNER_RESPONSE":
        i, c = e.get("input_tokens") or 0, e.get("cache_read_tokens") or 0
        if isinstance(i, int) and isinstance(c, int):
            return max(i, i + c) if c and i < c else i + c
    if t == "assistant":
        u = (e.get("message") or {}).get("usage") or {}
        if isinstance(u, dict):
            return int(u.get("input_tokens") or 0) + int(u.get("cache_read_input_tokens") or 0) + int(u.get("cache_creation_input_tokens") or 0)
    return 0


def mutated(name: str, raw) -> bool:
    inp = parse_input(raw)
    if name in EDIT_TOOLS:
        blob = " ".join(str(inp.get(k) or "") for k in ("file_path", "path", "Path", "filePath", "raw", "input", "patch")).replace("\\", "/")
        if name == "apply_patch":
            blob += " " + json.dumps(inp).replace("\\", "/")
        return ".t3-project/board.md" in blob
    if name in SHELL_TOOLS:
        cmd = str(inp.get("command") or inp.get("CommandLine") or inp.get("cmd") or "")
        return bool(COORD_MUTATE_RE.search(cmd)) or (".t3-project/board.md" in cmd.replace("\\", "/") and any(op in cmd for op in (">", "tee ", "sed -i", "python")))
    return False


def inspect_transcript(transcript_path: str) -> dict:
    res = {"active_session": False, "mutated": False, "synced_after": True, "latest_tokens": 0, "user_turns": 0}
    if not transcript_path or not os.path.isfile(transcript_path):
        return res
    try:
        all_lines = open(transcript_path, "r", encoding="utf-8", errors="replace").readlines()
    except OSError:
        return res

    first_user_checked = False
    is_active = False
    for line in all_lines[:80] + (all_lines[-120:] if len(all_lines) > 80 else []):
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except Exception:
            continue
        if not isinstance(e, dict):
            continue
        t = e.get("type")
        utext = ""
        if t == "USER_INPUT":
            utext = str(e.get("content") or "")
        elif t == "user":
            c = (e.get("message") or {}).get("content")
            utext = c if isinstance(c, str) else " ".join(str(b.get("text") or "") for b in (c or []) if isinstance(b, dict) and b.get("type") != "tool_result")
        elif t == "response_item":
            p = e.get("payload") or {}
            if p.get("type") == "message" and p.get("role") == "user":
                utext = str(p.get("content") or "")
        if utext:
            low_u = utext.lower()
            if not first_user_checked:
                first_user_checked = True
                if any(m in low_u for m in DELEGATE_BRIEF_MARKERS) and not COORDINATOR_SKILL_RE.search(utext):
                    return res
            if COORDINATOR_SKILL_RE.search(utext):
                is_active = True
        for cname, cargs in tool_calls_of(e):
            blob = (json.dumps(cargs) if not isinstance(cargs, str) else cargs).replace("\\", "/")
            if (cname in ("Read", "read_file") and "project-coordinator/SKILL.md" in blob) or (cname in EDIT_TOOLS and ".t3-project/board.md" in blob):
                is_active = True
            if cname in SHELL_TOOLS and "coord.py" in blob and any(k in blob for k in (" init", " add ", " status", " announce", " inbox", " digest")):
                is_active = True

    res["active_session"] = is_active
    if not is_active:
        return res

    turns = 0
    for line in all_lines:
        if '"USER_INPUT"' in line or '"type":"user"' in line or '"type": "user"' in line or '"role":"user"' in line or '"role": "user"' in line:
            try:
                e = json.loads(line)
                if isinstance(e, dict) and is_user_turn(e):
                    turns += 1
            except Exception:
                pass
    res["user_turns"] = turns

    last_mut, last_task, step = -1, -1, 0
    for line in all_lines[-400:]:
        line = line.strip()
        if not line:
            continue
        try:
            e = json.loads(line)
        except Exception:
            continue
        if not isinstance(e, dict):
            continue
        toks = tokens_of(e)
        if toks > 0:
            res["latest_tokens"] = toks
        if is_user_turn(e):
            last_mut, last_task = -1, -1
            continue
        calls = tool_calls_of(e)
        if not calls:
            continue
        step += 1
        for name, inp in calls:
            if mutated(name, inp):
                last_mut = step
            if name in TASK_TOOLS:
                last_task = step

    res["mutated"] = last_mut != -1
    res["synced_after"] = last_task >= last_mut
    return res


def check_context_health(t3dir: str, transcript_path: str, is_busy: bool, info: dict) -> str | None:
    toks, turns = info["latest_tokens"], info["user_turns"]
    tb = max((t for t in (BUSY_TOKENS if is_busy else IDLE_TOKENS) if toks >= t), default=0)
    ub = max((t for t in (BUSY_TURNS if is_busy else IDLE_TURNS) if turns >= t), default=0)
    if not tb and not ub:
        return None
    sp = os.path.join(t3dir, ".hook-state.json")
    st = {}
    if os.path.isfile(sp):
        try:
            st = json.load(open(sp, "r", encoding="utf-8"))
        except Exception:
            st = {}
    key = hashlib.sha256((transcript_path or t3dir).encode("utf-8")).hexdigest()[:12]
    tag = f"tok:{tb}:turn:{ub}"
    nudged = st.get("context_nudged") if isinstance(st.get("context_nudged"), dict) else {}
    if nudged.get(key) == tag:
        return None
    nudged[key] = tag
    st["context_nudged"] = nudged
    try:
        json.dump(st, open(sp, "w", encoding="utf-8"), indent=2)
    except OSError:
        pass
    metric = f"~{toks // 1000}k tokens" if tb else f"{turns} turns"
    timing = "next idle moment" if is_busy else "now"
    return f"Context-health checkpoint ({metric}): post a single 1-line note (DO NOT repeat your prior reply) suggesting `/compact` or rotating to a fresh Coordinator thread at the {timing}."


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0
    is_ag = any(k in data for k in ("hookEventName", "continuationActive", "terminationReason", "conversationId"))
    if bool(data.get("stop_hook_active") or data.get("stopHookActive") or data.get("continuationActive")):
        return allow(is_ag)
    if is_ag and data.get("terminationReason") and data.get("terminationReason") != "NO_TOOL_CALL":
        return allow(is_ag)

    paths = [p for p in ([data.get("cwd")] + list(data.get("workspacePaths") or [])) if isinstance(p, str) and p] or [os.getcwd()]
    t3dir = find_t3dir(paths)
    if not t3dir:
        return allow(is_ag)

    tr = data.get("transcript_path") or data.get("transcriptPath") or ""
    info = inspect_transcript(tr)
    if not info["active_session"]:
        return allow(is_ag)

    problems = []
    is_busy = False
    db = os.path.join(t3dir, "coord.db")
    if os.path.isfile(db):
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2.0)
            is_busy = bool(conn.execute("SELECT 1 FROM tasks WHERE status = 'working' LIMIT 1").fetchone())
            exited = {r[0].upper() for r in conn.execute("SELECT id FROM tasks WHERE status IN ('done','canceled')").fetchall()}
            queued = conn.execute("SELECT id, title, blocked_by FROM tasks WHERE status = 'queued' AND blocked_by != ''").fetchall()
            conn.close()
            unblocked = [f"`{i}` ({t})" for i, t, b in queued if (deps := [d.strip().upper() for d in re.split(r"[,\s]+", b) if d.strip() and d.strip().lower() not in ("none", "-", "—")]) and all(d in exited for d in deps)]
            if info["mutated"]:
                if not info["synced_after"]:
                    problems.append("Sync the native Tasks UI using plain-English items from `coord.py tasks-ui`.")
                if unblocked:
                    problems.append("Unblocked queued task(s) in `coord.db`: " + ", ".join(unblocked) + ".")
        except Exception:
            pass
    else:
        bp = os.path.join(t3dir, "board.md")
        done_issues = []
        if os.path.isfile(bp):
            sec, hdr = None, False
            for raw in open(bp, "r", encoding="utf-8", errors="replace"):
                line = raw.strip()
                if line.startswith("## "):
                    low = line.lower()
                    sec = "working" if low.startswith("## working") else ("done" if low.startswith("## done") else None)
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
                if not tid or tid.lower() in ("-", "—", "none", "n/a") or tid.startswith("<"):
                    continue
                if sec == "working":
                    is_busy = True
                elif sec == "done":
                    m = UNDEPLOYED_RE.search(" | ".join(cells))
                    if m:
                        done_issues.append(f"Done row `{tid}` has undeployed qualifier `{m.group(0)}`.")
        if info["mutated"]:
            if not info["synced_after"]:
                problems.append("You updated `.t3-project/board.md` without syncing the native Tasks UI afterward (plain English).")
            if done_issues:
                problems.append("Merged != Done violation: " + " ".join(done_issues))

    if not problems:
        nudge = check_context_health(t3dir, tr, is_busy, info)
        if nudge:
            problems.append(nudge)

    if problems:
        if is_ag:
            problems.append("[Anti-duplicate rule: your previous reply was already shown to the user. Fix this via tool calls and finish with at most one short sentence (<=12 words) — NEVER repeat or re-summarize your earlier message.]")
            print(json.dumps({"decision": "continue", "reason": " ".join(problems)}))
        else:
            print(json.dumps({"decision": "block", "reason": " ".join(problems)}))
        return 0
    return allow(is_ag)


if __name__ == "__main__":
    sys.exit(main())
