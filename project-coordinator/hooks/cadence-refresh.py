#!/usr/bin/env python3
"""Project Coordinator UserPromptSubmit / PreInvocation cadence refresh & on-demand digest trigger.

Supports Claude Code (`UserPromptSubmit`), Codex (`BeforeAgent`), and Antigravity (`PreInvocation`, `invocationNum == 0`).
"""
import json
import os
import re
import sys

REFRESH_INTERVAL = 20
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


def inspect_session(transcript_path: str) -> tuple[bool, int, list[str]]:
    if not transcript_path or not os.path.isfile(transcript_path):
        return (False, 0, [])
    try:
        lines = open(transcript_path, "r", encoding="utf-8", errors="replace").readlines()
    except OSError:
        return (False, 0, [])
    sample = "".join(lines[:60] + lines[-120:]).lower()
    if not any(m in sample for m in MARKERS):
        return (False, 0, lines)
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
    return (True, turns, lines)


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


def build_cadence_refresh(next_turn: int, goal: str, style: str) -> str:
    gl = f"North Star: {goal}\n" if goal else ""
    vl = (
        "- Voice (`technical-concise`): concise mobile-scannable subsystem facts; no raw internal IDs, 40-char SHAs, or log dumps.\n"
        if style == "technical-concise" else
        "- Voice (`pm-plain-english`): Workstream-grouped plain English for a Product Manager (outcomes & live status, zero SHAs/IDs/code paths).\n"
    )
    return (
        f"[Coordinator Periodic Alignment Refresh — Turn {next_turn}]\n{gl}"
        "Quick drift check:\n"
        f"{vl}"
        "- Ledger & Quiet-Work: use `coord.py`, keep `Merged != Done`, sync Tasks UI (`coord.py tasks-ui`, release-train rollups), require `--handoff` on `land` (no-ACK notes), and use `coord.py inbox` for decisions.\n"
        "- Rhythm & Looper: honor on-demand `\"update digest\"` in the 3-block format (Moved / #1 Slowdown & Fix / Needs Your Tap) and check `coord.py digest --only-if-active` for 2h Meta zoom-outs and Automated Looper triggers when friction accumulates.\n"
        "- Stay lean & safe: delegate code edits, large reads, builds/tests, and CI SSH debugging; `task_cancel` superseded tasks before replacing on shared hardware."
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

    ok, turns, transcript_lines = inspect_session(data.get("transcript_path") or data.get("transcriptPath") or "")
    cleaned_prompt = clean_user_prompt(extract_user_prompt(data, transcript_lines))
    bare_exact = bool(cleaned_prompt and BARE_UPDATE_DIGEST_RE.fullmatch(cleaned_prompt))
    want_digest = bool(cleaned_prompt and UPDATE_DIGEST_RE.search(cleaned_prompt) and (ok or bare_exact))
    want_cadence = bool(ok and (turns + 1) % REFRESH_INTERVAL == 0)

    if not want_digest and not want_cadence:
        return allow(is_ag)

    goal, style = extract_goal_and_style(root)
    parts: list[str] = []
    if want_digest:
        parts.append(build_digest_directive(root, style))
    if want_cadence:
        parts.append(build_cadence_refresh(turns + 1, goal, style))
    msg = "\n\n".join(parts)

    if is_ag:
        print(json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": msg}}]}))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": msg}}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
