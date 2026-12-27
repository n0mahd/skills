#!/usr/bin/env python3
"""Project Coordinator UserPromptSubmit / PreInvocation cadence refresh & on-demand digest trigger.

Supports Claude Code (`UserPromptSubmit`), Codex (`BeforeAgent`), and Antigravity (`PreInvocation`, `invocationNum == 0`).
"""
import hashlib
import json
import os
import re
import sys
import tempfile

REFRESH_INTERVAL = 10
BRIEF_WARN_BYTES = 10 * 1024
NON_NEGOTIABLES_MAX_CHARS = 1800
HEAD_BYTES = 64 * 1024
TAIL_BYTES = 256 * 1024
DEFAULT_TRANSCRIPT_WARN_BYTES = 4 * 1024 * 1024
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


def get_transcript_warn_bytes() -> int:
    raw = os.environ.get("COORD_TRANSCRIPT_WARN_BYTES", "").strip()
    if raw:
        try:
            val = int(raw)
            if val > 0:
                return val
        except ValueError:
            pass
    return DEFAULT_TRANSCRIPT_WARN_BYTES


def turn_cache_path(transcript_path: str) -> str:
    key = hashlib.sha256(os.path.realpath(transcript_path).encode("utf-8")).hexdigest()[:16]
    return os.path.join(tempfile.gettempdir(), f"coord-turn-cache-{key}.json")


def _is_compaction_bytes(raw_line: bytes) -> bool:
    if (
        b"CONTEXT_SUMMARY" not in raw_line
        and b'"COMPACTION"' not in raw_line
        and b'"CHECKPOINT"' not in raw_line
        and b'"compact_boundary"' not in raw_line
    ):
        return False
    try:
        e = json.loads(raw_line.decode("utf-8", errors="replace"))
    except Exception:
        return True
    if not isinstance(e, dict):
        return False
    t = str(e.get("type") or "").upper()
    if t in ("COMPACTION", "CHECKPOINT", "CONTEXT_SUMMARY", "SUMMARY"):
        return True
    if str(e.get("subtype") or "").lower() == "compact_boundary":
        return True
    return b"CONTEXT_SUMMARY" in raw_line and t != "USER_INPUT"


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
    tail_compaction_recent = False
    recent_flags: list[bool] = []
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
            for raw_line in f:
                is_turn = _is_user_turn_bytes(raw_line)
                is_comp = _is_compaction_bytes(raw_line)
                recent_flags.append(is_comp)
                if len(recent_flags) > 4:
                    recent_flags.pop(0)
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
            tail_compaction_recent = any(recent_flags)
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
    compacted_since = (total_compactions > cached_compactions) if used_cache else tail_compaction_recent
    return (persisted_turns + trailing_turns, compacted_since)


def build_rotation_nudge(size_bytes: int) -> str:
    warn_bytes = get_transcript_warn_bytes()
    urgent_bytes = warn_bytes * 2
    if size_bytes < warn_bytes:
        return ""
    size_mib = size_bytes / (1024 * 1024)
    if size_bytes >= urgent_bytes:
        urgent_mib = urgent_bytes / (1024 * 1024)
        return (
            f"[Coordinator URGENT Context-Rotation Prompt — transcript {size_mib:.1f} MiB >= {urgent_mib:.1f} MiB]\n"
            "Transcript is oversized; rotate to a fresh Coordinator thread (or `/compact`) now — "
            "all durable state is safely persisted in `.t3-project/coord.db`."
        )
    warn_mib = warn_bytes / (1024 * 1024)
    return (
        f"[Coordinator Context-Rotation Warning — transcript {size_mib:.1f} MiB >= {warn_mib:.1f} MiB]\n"
        "Context is growing large; consider running `/compact` or rotating to a fresh Coordinator thread "
        "at the next idle pause to avoid expensive uncached re-prefills."
    )


def inspect_session(transcript_path: str) -> tuple[bool, int, list[str], int, bool]:
    if not transcript_path or not os.path.isfile(transcript_path):
        return (False, 0, [], 0, False)
    try:
        size_bytes = os.path.getsize(transcript_path)
        head_lines, tail_lines = read_head_tail_lines(transcript_path)
    except OSError:
        return (False, 0, [], 0, False)
    if head_lines is tail_lines:
        sample_lines = head_lines[:60] + (head_lines[-120:] if len(head_lines) > 60 else [])
    else:
        sample_lines = head_lines[:60] + tail_lines[-120:]
    sample = "\n".join(sample_lines).lower()
    if not any(m in sample for m in MARKERS):
        return (False, 0, tail_lines, size_bytes, False)
    turns, compacted = count_user_turns_cached(transcript_path)
    return (True, turns, tail_lines, size_bytes, compacted)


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


def extract_project_brief(repo_root: str) -> tuple[str, str, str, str]:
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
                "Prune stale history into `.t3-project/archive.md` so standing rules stay sharp."
            )
    except OSError:
        pass
    if not os.path.isfile(inst):
        return ("", "pm-plain-english", "", bloat_warn)
    try:
        text = open(inst, "r", encoding="utf-8", errors="replace").read()
    except OSError:
        return ("", "pm-plain-english", "", bloat_warn)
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
    return (goal, style, nonneg, bloat_warn)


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
    bloat_warn: str = "",
    post_compaction: bool = False,
) -> str:
    header = (
        f"[Coordinator Post-Compaction Alignment Refresh — Turn {next_turn}]"
        if post_compaction
        else f"[Coordinator Periodic Alignment Refresh — Turn {next_turn}]"
    )
    gl = f"North Star: {goal}\n" if goal else ""
    nn = f"Project Non-Negotiables (re-pinned verbatim):\n{non_negotiables}\n" if non_negotiables else ""
    bw = f"{bloat_warn}\n" if bloat_warn else ""
    vl = (
        "- Voice (`technical-concise`): concise mobile-scannable subsystem facts; no raw internal IDs, 40-char SHAs, or log dumps.\n"
        if style == "technical-concise" else
        "- Voice (`pm-plain-english`): Workstream-grouped plain English for a Product Manager (outcomes & live status, zero SHAs/IDs/code paths).\n"
    )
    return (
        f"{header}\n{gl}{nn}{bw}"
        "Quick drift check:\n"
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

    ok, turns, transcript_lines, size_bytes, compacted = inspect_session(data.get("transcript_path") or data.get("transcriptPath") or "")
    cleaned_prompt = clean_user_prompt(extract_user_prompt(data, transcript_lines))
    bare_exact = bool(cleaned_prompt and BARE_UPDATE_DIGEST_RE.fullmatch(cleaned_prompt))
    want_digest = bool(cleaned_prompt and UPDATE_DIGEST_RE.search(cleaned_prompt) and (ok or bare_exact))
    want_cadence = bool(ok and (compacted or (turns + 1) % REFRESH_INTERVAL == 0))
    rotation_nudge = build_rotation_nudge(size_bytes) if ok else ""

    if not want_digest and not want_cadence and not rotation_nudge:
        return allow(is_ag)

    goal, style, non_negotiables, bloat_warn = extract_project_brief(root)
    parts: list[str] = []
    if want_digest:
        parts.append(build_digest_directive(root, style))
    if want_cadence:
        parts.append(build_cadence_refresh(turns + 1, goal, style, non_negotiables, bloat_warn, compacted))
    if rotation_nudge:
        parts.append(rotation_nudge)
    msg = "\n\n".join(parts)

    if is_ag:
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
