#!/usr/bin/env python3
"""Project Coordinator UserPromptSubmit / PreInvocation horizon refresh & on-demand digest trigger.

Supports Claude Code (`UserPromptSubmit`), Codex (`BeforeAgent`), and Antigravity (`PreInvocation`, `invocationNum == 0`).
Designed for single-thread ultra-long-horizon operation (1,000+ turns across hundreds of compactions):
  - Never nags the user to start a fresh thread or rotate threads.
  - On EVERY compaction: performs a lossless disk-sourced Ground-Truth Reset (North Star,
    verbatim `## Non-Negotiables`, `.t3-project/memory.md`, live `coord.db` Workstreams,
    Open Backlog, active locks, recent `pitfall`/`contract` notes, and recent landings)
    to eliminate telephone-game summary decay across repeated compactions.
  - Every 10 turns: injects a compact Periodic Horizon Refresh (North Star, verbatim
    `## Non-Negotiables`, Workstreams & Open Backlog, brief-bloat warning).
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile

REFRESH_INTERVAL = 10
BRIEF_WARN_BYTES = 10 * 1024
NON_NEGOTIABLES_MAX_CHARS = 1800
MEMORY_RESET_MAX_CHARS = 3200
HORIZON_MAX_CHARS = 1800
HEAD_BYTES = 64 * 1024
TAIL_BYTES = 256 * 1024
MARKERS = ("project-coordinator", ".t3-project/board.md", ".t3-project/instructions.md", "coord.py")
UPDATE_DIGEST_RE = re.compile(r"\b(?:update\s+digest|digest\s+update)\b", re.IGNORECASE)
BARE_UPDATE_DIGEST_RE = re.compile(
    r"[\s\"'?!.,:;]*(?:update\s+digest|digest\s+update)[\s\"'?!.,:;]*",
    re.IGNORECASE,
)
STRIP_TAG_RES = tuple(
    re.compile(rf"<{tag}\b[^>]*>.*?</{tag}>", re.DOTALL | re.IGNORECASE)
    for tag in ("t3_code_instructions", "CONTEXT_SUMMARY", "runtime_info", "assistant_citations")
)
INNERMOST_USER_REQUEST_RE = re.compile(
    r"<user_request\b[^>]*>((?:(?!</?user_request\b).)*?)</user_request>",
    re.DOTALL | re.IGNORECASE,
)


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


def _text_from_content(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                btype = block.get("type")
                if btype == "tool_result":
                    continue
                txt = block.get("text") or block.get("content")
                if isinstance(txt, str):
                    parts.append(txt)
        return "\n".join(parts)
    return ""


def read_head_tail_lines(
    path: str,
    head_bytes: int = HEAD_BYTES,
    tail_bytes: int = TAIL_BYTES,
) -> tuple[list[str], list[str]]:
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        if size <= head_bytes + tail_bytes:
            f.seek(0)
            lines = f.read().decode("utf-8", errors="replace").splitlines()
            return (lines, lines)
        f.seek(0)
        head_raw = f.read(head_bytes)
        if not head_raw.endswith(b"\n"):
            nl = head_raw.rfind(b"\n")
            if nl != -1:
                head_raw = head_raw[:nl]
        head_lines = head_raw.decode("utf-8", errors="replace").splitlines()
        start = max(0, size - tail_bytes - 1)
        f.seek(start)
        tail_raw = f.read(size - start)
        if start > 0:
            nl = tail_raw.find(b"\n")
            if nl != -1:
                tail_raw = tail_raw[nl + 1 :]
        tail_lines = tail_raw.decode("utf-8", errors="replace").splitlines()
        return (head_lines, tail_lines)


def turn_cache_path(transcript_path: str) -> str:
    key = hashlib.sha256(os.path.realpath(transcript_path).encode("utf-8")).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), f"coord-turn-cache-{key}.json")


def _is_compaction_bytes(raw_line: bytes) -> bool:
    if (
        b'"CHECKPOINT"' not in raw_line
        and b'"COMPACTION"' not in raw_line
        and b'"CONTEXT_SUMMARY"' not in raw_line
        and b'"SUMMARY"' not in raw_line
        and b'"summary"' not in raw_line
        and b'"compact_boundary"' not in raw_line
        and b'"context_compacted"' not in raw_line
        and b'"compacted"' not in raw_line
    ):
        return False
    try:
        e = json.loads(raw_line.decode("utf-8", errors="replace"))
    except Exception:
        return False
    if not isinstance(e, dict):
        return False
    t = str(e.get("type") or "").upper()
    if t in ("CHECKPOINT", "COMPACTION", "CONTEXT_SUMMARY", "SUMMARY", "COMPACTED"):
        return True
    if str(e.get("subtype") or "").lower() == "compact_boundary":
        return True
    if t == "EVENT_MSG":
        p = e.get("payload")
        if isinstance(p, dict) and str(p.get("type") or "").lower() in ("context_compacted", "compacted"):
            return True
    return False


def _is_user_turn_bytes(raw_line: bytes) -> bool:
    if (
        b'"USER_INPUT"' not in raw_line
        and b'"type":"user"' not in raw_line
        and b'"type": "user"' not in raw_line
        and b'"role":"user"' not in raw_line
        and b'"role": "user"' not in raw_line
    ):
        return False
    try:
        e = json.loads(raw_line.decode("utf-8", errors="replace"))
    except Exception:
        return False
    if not isinstance(e, dict):
        return False
    t = e.get("type")
    if t == "USER_INPUT":
        return True
    if t == "user":
        c = (e.get("message") or {}).get("content")
        return bool(
            (isinstance(c, str) and c.strip())
            or (isinstance(c, list) and any(isinstance(b, dict) and b.get("type") != "tool_result" for b in c))
        )
    if t == "response_item":
        p = e.get("payload") or {}
        return p.get("type") == "message" and p.get("role") == "user"
    return False


def _boundary_fingerprint(f, offset: int) -> str:
    if offset <= 0:
        return ""
    h = hashlib.sha256()
    f.seek(0)
    h.update(f.read(min(64, offset)))
    tail_start = max(0, offset - 64)
    f.seek(tail_start)
    h.update(f.read(offset - tail_start))
    return h.hexdigest()[:16]


def count_user_turns_cached(transcript_path: str) -> tuple[int, bool]:
    try:
        st = os.stat(transcript_path)
    except OSError:
        return (0, False)
    inode, size = st.st_ino, st.st_size
    cpath = turn_cache_path(transcript_path)

    cached_offset = 0
    cached_turns = 0
    cached_compactions = 0
    cached_fp = ""
    cache_candidate = False
    if os.path.isfile(cpath):
        try:
            with open(cpath, "r", encoding="utf-8") as cf:
                c = json.load(cf)
            if (
                isinstance(c, dict)
                and c.get("inode") == inode
                and isinstance(c.get("byte_offset"), int)
                and isinstance(c.get("turns"), int)
                and isinstance(c.get("boundary_fp"), str)
                and 0 <= c["byte_offset"] <= size
            ):
                cached_offset = c["byte_offset"]
                cached_turns = c["turns"]
                cached_compactions = int(c.get("compactions") or 0)
                cached_fp = c["boundary_fp"]
                cache_candidate = True
        except Exception:
            pass

    persisted_offset = 0
    persisted_turns = 0
    persisted_compactions = 0
    trailing_turns = 0
    trailing_compactions = 0
    used_cache = False
    compaction_since_prev_turn = False
    new_fp = ""
    try:
        with open(transcript_path, "rb") as f:
            if cache_candidate and _boundary_fingerprint(f, cached_offset) == cached_fp:
                if cached_offset == size:
                    return (cached_turns, False)
                persisted_offset = cached_offset
                persisted_turns = cached_turns
                persisted_compactions = cached_compactions
                used_cache = True
            f.seek(persisted_offset)
            # Track whether a compaction occurred during the last completed turn (for cold scans).
            compaction_in_current_turn = False
            compaction_in_prev_turn = False
            for raw_line in f:
                is_turn = _is_user_turn_bytes(raw_line)
                is_comp = _is_compaction_bytes(raw_line)
                if is_turn:
                    compaction_in_prev_turn = compaction_in_current_turn
                    compaction_in_current_turn = False
                if is_comp:
                    compaction_in_current_turn = True
                if raw_line.endswith(b"\n"):
                    persisted_offset += len(raw_line)
                    if is_turn:
                        persisted_turns += 1
                    if is_comp:
                        persisted_compactions += 1
                else:
                    if is_turn:
                        trailing_turns += 1
                    if is_comp:
                        trailing_compactions += 1
            new_fp = _boundary_fingerprint(f, persisted_offset)
            compaction_since_prev_turn = compaction_in_current_turn or compaction_in_prev_turn
    except OSError:
        return (persisted_turns, False)

    try:
        tmp = f"{cpath}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as wf:
            json.dump(
                {
                    "inode": inode,
                    "byte_offset": persisted_offset,
                    "turns": persisted_turns,
                    "compactions": persisted_compactions,
                    "boundary_fp": new_fp,
                },
                wf,
            )
        os.replace(tmp, cpath)
    except OSError:
        pass

    total_compactions = persisted_compactions + trailing_compactions
    compacted_since = (total_compactions > cached_compactions) if used_cache else compaction_since_prev_turn
    return (persisted_turns + trailing_turns, compacted_since)


def inspect_session(transcript_path: str) -> tuple[bool, int, list[str], bool]:
    if not transcript_path or not os.path.isfile(transcript_path):
        return (False, 0, [], False)
    try:
        head_lines, tail_lines = read_head_tail_lines(transcript_path)
    except OSError:
        return (False, 0, [], False)
    if head_lines is tail_lines:
        sample_lines = head_lines[:60] + (head_lines[-120:] if len(head_lines) > 60 else [])
    else:
        sample_lines = head_lines[:60] + tail_lines[-120:]
    sample = "\n".join(sample_lines).lower()
    if not any(m in sample for m in MARKERS):
        return (False, 0, tail_lines, False)
    turns, compacted = count_user_turns_cached(transcript_path)
    return (True, turns, tail_lines, compacted)


def extract_user_prompt(data: dict, transcript_lines: list[str]) -> str:
    for key in ("prompt", "lastUserInput", "userPrompt", "user_prompt"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            return val
    for line in reversed(transcript_lines):
        if '"USER_INPUT"' not in line and '"type":"user"' not in line and '"type": "user"' not in line and '"role":"user"' not in line and '"role": "user"' not in line:
            continue
        try:
            e = json.loads(line)
        except Exception:
            continue
        if not isinstance(e, dict):
            continue
        t = e.get("type")
        if t == "USER_INPUT":
            txt = _text_from_content(e.get("content"))
            if txt.strip():
                return txt
        elif t == "user":
            txt = _text_from_content((e.get("message") or {}).get("content"))
            if txt.strip():
                return txt
        elif t == "response_item":
            p = e.get("payload") or {}
            if p.get("type") == "message" and p.get("role") == "user":
                txt = _text_from_content(p.get("content"))
                if txt.strip():
                    return txt
    return ""


def clean_user_prompt(raw: str) -> str:
    if not raw:
        return ""
    cleaned = raw
    for rx in STRIP_TAG_RES:
        cleaned = rx.sub("", cleaned)
    matches = [m.group(1).strip() for m in INNERMOST_USER_REQUEST_RE.finditer(cleaned) if m.group(1).strip()]
    if matches:
        cleaned = matches[-1]
    return cleaned.strip()


def extract_project_brief(repo_root: str, include_memory: bool = False) -> tuple[str, str, str, str, str]:
    t3dir = os.path.join(repo_root, ".t3-project")
    inst = os.path.join(t3dir, "instructions.md")
    mem = os.path.join(t3dir, "memory.md")
    bloat_warn = ""
    try:
        ib = os.path.getsize(inst) if os.path.isfile(inst) else 0
        mb = os.path.getsize(mem) if os.path.isfile(mem) else 0
        if ib + mb > BRIEF_WARN_BYTES:
            bloat_warn = (
                f"[Brief Bloat Warning: instructions.md ({ib} B) + memory.md ({mb} B) = {ib + mb} B > 10 KiB] "
                "Dispatch a Project Hygiene (mini-dream) worker (`references/worker-briefs.md` #9) to verify bullets against live code, "
                "prune stale history into `.t3-project/archive.md`, run `coord.py prune`, and stamp `coord.py digest --mark-hygiene`."
            )
    except OSError:
        pass

    memory_text = ""
    if include_memory and os.path.isfile(mem):
        try:
            raw_mem = open(mem, "r", encoding="utf-8", errors="replace").read().strip()
            if len(raw_mem) > MEMORY_RESET_MAX_CHARS:
                memory_text = raw_mem[: MEMORY_RESET_MAX_CHARS - 3].rstrip() + "..."
            else:
                memory_text = raw_mem
        except OSError:
            pass

    if not os.path.isfile(inst):
        return ("", "pm-plain-english", "", memory_text, bloat_warn)
    try:
        text = open(inst, "r", encoding="utf-8", errors="replace").read()
    except OSError:
        return ("", "pm-plain-english", "", memory_text, bloat_warn)
    goal, in_goal = "", False
    in_nonneg = False
    nonneg_lines: list[str] = []
    for raw in text.splitlines():
        s = raw.strip()
        if s.startswith("## "):
            low = s.lower()
            in_goal = low.startswith("## goal")
            in_nonneg = low.startswith("## non-negotiable")
            continue
        if in_goal and not goal and s and not s.startswith("<"):
            goal = s[:220]
        if in_nonneg and s:
            nonneg_lines.append(s)
    nonneg = "\n".join(nonneg_lines)
    if len(nonneg) > NON_NEGOTIABLES_MAX_CHARS:
        nonneg = nonneg[: NON_NEGOTIABLES_MAX_CHARS - 3].rstrip() + "..."
    m = re.search(r"reporting\s+style[^:\n]*:\s*`?([a-z0-9_-]+)`?", text, re.IGNORECASE)
    style = "technical-concise" if (m and "technical" in m.group(1).lower()) else "pm-plain-english"
    return (goal, style, nonneg, memory_text, bloat_warn)


def _trim(text: str, limit: int) -> str:
    s = " ".join((text or "").split())
    return s if len(s) <= limit else s[: limit - 3].rstrip() + "..."


def extract_horizon_snapshot(repo_root: str, include_deep_reset: bool = False) -> str:
    t3dir = os.path.join(repo_root, ".t3-project")
    db = os.path.join(t3dir, "coord.db")
    if os.path.isfile(db):
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.5)
            lines: list[str] = []
            ws_cols = {r[1] for r in conn.execute("PRAGMA table_info('workstreams')").fetchall()}
            has_ws_status = "status" in ws_cols
            ws_where = "WHERE COALESCE(w.status, 'active') != 'archived' OR COALESCE(ot.open_cnt, 0) > 0" if has_ws_status else ""
            ws_rows = conn.execute(
                "SELECT w.name, w.goal, w.next_milestone FROM workstreams w "
                "LEFT JOIN (SELECT workstream, COUNT(*) AS open_cnt FROM tasks "
                "WHERE status IN ('waiting','working','ready','merged','queued') GROUP BY workstream) ot "
                f"ON ot.workstream = w.name {ws_where} "
                "ORDER BY CASE WHEN COALESCE(ot.open_cnt, 0) > 0 THEN 0 ELSE 1 END, COALESCE(ot.open_cnt, 0) DESC, w.updated_at DESC"
            ).fetchall()
            if ws_rows:
                lines.append("Workstreams:")
                for name, ws_goal, nxt in ws_rows[:8]:
                    parts = [_trim(ws_goal, 70)] if (ws_goal or "").strip() else []
                    if (nxt or "").strip():
                        parts.append(f"Next: {_trim(nxt, 70)}")
                    suffix = f" — {' | '.join(parts)}" if parts else ""
                    lines.append(f"  - {_trim(name, 40)}{suffix}")

            task_rows = conn.execute(
                "SELECT id, status, workstream, title, blocked_by FROM tasks "
                "WHERE status IN ('waiting','working','ready','merged','queued') "
                "ORDER BY CASE status WHEN 'waiting' THEN 1 WHEN 'working' THEN 2 WHEN 'ready' THEN 3 WHEN 'merged' THEN 4 ELSE 5 END, updated_at DESC"
            ).fetchall()
            if task_rows:
                counts: dict[str, int] = {}
                for _, st, _, _, _ in task_rows:
                    counts[st] = counts.get(st, 0) + 1
                summary = ", ".join(f"{st}:{counts[st]}" for st in ("waiting", "working", "ready", "merged", "queued") if st in counts)
                lines.append(f"Open Backlog ({summary}):")
                for tid, st, ws, title, blk in task_rows[:18]:
                    btxt = f" [blocked_by={_trim(blk, 30)}]" if st == "queued" and (blk or "").strip() else ""
                    lines.append(f"  - [{st}] {tid} ({_trim(ws, 24)}): {_trim(title, 75)}{btxt}")
                if len(task_rows) > 18:
                    lines.append(f"  - (+{len(task_rows) - 18} more open tasks; run `coord.py status`)")
            else:
                lines.append("Open Backlog: none (all recorded tasks complete).")

            locks = conn.execute(
                "SELECT resource, owner FROM locks WHERE expires_at > strftime('%Y-%m-%dT%H:%M:%SZ','now') ORDER BY resource"
            ).fetchall()
            if locks:
                lines.append("Active Locks: " + ", ".join(f"{r} ({o})" for r, o in locks[:6]))

            if include_deep_reset:
                ann = conn.execute("SELECT scope, message FROM announce ORDER BY id DESC LIMIT 3").fetchall()
                if ann:
                    lines.append("Recent Announcements:")
                    for scope, msg in ann:
                        lines.append(f"  - [{_trim(scope, 20)}] {_trim(msg, 110)}")
                key_notes = conn.execute(
                    "SELECT topic, message FROM notes WHERE topic IN ('pitfall','contract') ORDER BY id DESC LIMIT 5"
                ).fetchall()
                if key_notes:
                    lines.append("Recent Pitfalls & Contracts:")
                    for topic, msg in key_notes:
                        lines.append(f"  - [{topic}] {_trim(msg, 110)}")
                recent_landed = conn.execute(
                    "SELECT task_id, verification, deployed FROM landed ORDER BY id DESC LIMIT 5"
                ).fetchall()
                if recent_landed:
                    landed_bits = [
                        f"{tid} ({'live' if dep else 'merged'})" for tid, _, dep in recent_landed
                    ]
                    lines.append("Recently Landed: " + ", ".join(landed_bits))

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
                if friction:
                    lines.append(f"Open Friction Signals: {friction}")
            except Exception:
                pass
            conn.close()
            limit = HORIZON_MAX_CHARS + (800 if include_deep_reset else 0)
            out = "\n".join(lines)
            if len(out) > limit:
                out = out[: limit - 3].rstrip() + "..."
            return out
        except Exception:
            pass
    bp = os.path.join(t3dir, "board.md")
    if not os.path.isfile(bp):
        return ""
    try:
        mapping = [("## waiting", "waiting"), ("## working", "working"), ("## ready", "ready"), ("## merged", "merged"), ("## queued", "queued")]
        items: list[str] = []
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
                title = _trim(cells[1] if len(cells) > 1 else "", 75)
                items.append(f"  - [{sec}] {tid}: {title}")
        if not items:
            return ""
        out = "Open Backlog (board.md):\n" + "\n".join(items[:18])
        return out[: HORIZON_MAX_CHARS - 3].rstrip() + "..." if len(out) > HORIZON_MAX_CHARS else out
    except OSError:
        return ""


def build_digest_directive(repo_root: str, style: str) -> str:
    has_db = os.path.isfile(os.path.join(repo_root, ".t3-project", "coord.db"))
    fetch_step = (
        "1. Run `coord.py digest --json` (WITHOUT `--only-if-active` so it always responds on demand)."
        if has_db
        else "1. Synthesize the current status directly from `.t3-project/board.md` (no `coord.db` present)."
    )
    voice_rule = (
        "Honor `technical-concise` Reporting Style (concise mobile-scannable subsystem facts; zero raw ticket IDs, 40-char SHAs, file paths, or log dumps)."
        if style == "technical-concise"
        else "Honor `pm-plain-english` Reporting Style (mobile-scannable outcomes & live status; zero raw ticket IDs like `T-12`, commit SHAs, or file paths)."
    )
    return (
        "[Coordinator On-Demand Update Digest Triggered]\n"
        f"{fetch_step}\n"
        "2. If any `waiting`/`ready` item has `media_paths` or `preview_url`, also run `coord.py inbox --html <tmp-path>` and render inline via `html_preview` -> `html_render`.\n"
        f"3. Reply strictly in the clean 3-block format ({voice_rule}):\n"
        "   - **Moved** — shipped, merged (grouped as release trains), or progressed since the last digest (or \"Nothing moved since the last update\" + brief active workstreams note).\n"
        "   - **#1 Slowdown & Fix** — top friction signal/blocker or Automated Looper action (or \"None right now\").\n"
        "   - **Needs Your Tap** — waiting/ready decisions with crisp quick-reply choices (or \"Nothing waiting on you\").\n"
        "4. Stamp `coord.py digest --mark-sent` (and `--mark-meta` if addressing a due 2h Meta check) so the next `update digest` only counts fresh movement."
    )


def build_cadence_refresh(
    next_turn: int,
    goal: str,
    style: str,
    non_negotiables: str = "",
    memory_text: str = "",
    horizon: str = "",
    bloat_warn: str = "",
    post_compaction: bool = False,
) -> str:
    header = (
        f"[Coordinator Post-Compaction Ground-Truth Reset — Turn {next_turn}]"
        if post_compaction
        else f"[Coordinator Periodic Horizon Refresh — Turn {next_turn}]"
    )
    gl = f"North Star: {goal}\n" if goal else ""
    nn = f"Project Non-Negotiables (re-pinned verbatim from disk):\n{non_negotiables}\n" if non_negotiables else ""
    mm = f"Active Project Memory (lossless from `.t3-project/memory.md`):\n{memory_text}\n" if (post_compaction and memory_text) else ""
    hz = f"Live Horizon Anchor (from `.t3-project/`):\n{horizon}\n" if horizon else ""
    bw = f"{bloat_warn}\n" if bloat_warn else ""
    comp_line = (
        "- Anti-telephone-game rule: compaction summaries decay across repeated compactions. If the summary above conflicts with the disk-sourced Ground Truth here (`instructions.md`, `memory.md`, `coord.db`), ALWAYS trust disk ground truth, run `coord.py status` if you need full details, and sync the native Tasks UI via `coord.py tasks-ui`.\n"
        if post_compaction
        else ""
    )
    vl = (
        "- Voice (`technical-concise`): concise mobile-scannable subsystem facts; no raw internal IDs, 40-char SHAs, or log dumps.\n"
        if style == "technical-concise" else
        "- Voice (`pm-plain-english`): Workstream-grouped plain English for a Product Manager (outcomes & live status, zero SHAs/IDs/code paths).\n"
    )
    return (
        f"{header}\n{gl}{nn}{mm}{hz}{bw}"
        "Single-thread long-horizon drift check:\n"
        f"{comp_line}"
        "- Single continuous thread: NEVER ask or suggest starting a fresh Coordinator thread or rotating threads — keep driving this single thread cleanly from `.t3-project/` ground truth.\n"
        f"{vl}"
        "- Ledger & Quiet-Work: use `coord.py`, keep `Merged != Done`, sync Tasks UI (`coord.py tasks-ui`, release-train rollups), require `--handoff` on `land` (no-ACK notes, <=8-line worker returns), and use `coord.py inbox` for decisions.\n"
        "- Rhythm & Looper: honor on-demand `\"update digest\"` in the 3-block format (Moved / #1 Slowdown & Fix / Needs Your Tap) and check `coord.py digest --only-if-active` for 2h Meta zoom-outs and Automated Looper triggers when friction accumulates.\n"
        "- Stay lean & safe: delegate code edits, large reads, builds/tests, and CI SSH debugging; `task_cancel` superseded tasks before replacing on shared hardware.\n"
        "- Visual proof gate: require preserved real-app PNGs (`coord.py land --media`) independently inspected by a Reviewer — never mock/unit-test renders, even when user approval gates are lifted."
    )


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

    ok, turns, transcript_lines, compacted = inspect_session(data.get("transcript_path") or data.get("transcriptPath") or "")
    cleaned_prompt = clean_user_prompt(extract_user_prompt(data, transcript_lines))
    bare_exact = bool(cleaned_prompt and BARE_UPDATE_DIGEST_RE.fullmatch(cleaned_prompt))
    want_digest = bool(cleaned_prompt and UPDATE_DIGEST_RE.search(cleaned_prompt) and (ok or bare_exact))
    want_cadence = bool(ok and (compacted or (turns + 1) % REFRESH_INTERVAL == 0))

    if not want_digest and not want_cadence:
        return allow(is_ag)

    goal, style, non_negotiables, memory_text, bloat_warn = extract_project_brief(root, include_memory=compacted)
    parts: list[str] = []
    if want_digest:
        parts.append(build_digest_directive(root, style))
    if want_cadence:
        horizon = extract_horizon_snapshot(root, include_deep_reset=compacted)
        parts.append(
            build_cadence_refresh(
                turns + 1,
                goal,
                style,
                non_negotiables,
                memory_text,
                horizon,
                bloat_warn,
                compacted,
            )
        )
    msg = "\n\n".join(parts)

    if is_ag:
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
