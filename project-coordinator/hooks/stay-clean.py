#!/usr/bin/env python3
"""Project Coordinator PreToolUse guard (SQLite-first, Markdown fallback).

Activates ONLY in verified Project Coordinator sessions (never trips on shared/batch child workers).
Enforces:
  1. No direct product code edits (root or worktrees), and no hand-editing auto-rendered `board.md` when `coord.db` is active.
  2. No heavy inline builds/tests/E2E/`gh run watch`/multi-step remote SSH CI-debug or deploy loops.
  3. No oversized (>25 KB) direct source reads.
  4. Plain-English PM Tasks UI labels & Merged != Done BEFORE executing Tasks UI tool.
  5. Stale-main worktree guard + implementation worker-brief quality gate on `delegate_task`.
  6. Clean-settle hygiene guard on `t3_thread_organize(settle=True)` reading `coord.db` tasks & locks.

Supports Claude Code, Codex, and Antigravity PreToolUse contracts.
"""
import json
import os
import re
import sqlite3
import subprocess
import sys

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "edit_file", "write_file", "apply_patch"}
READ_TOOLS = {"Read", "read_file"}
SHELL_TOOLS = {"Bash", "bash", "run_command", "exec_command", "shell"}
TASK_TOOLS = {"TaskCreate", "TaskUpdate", "TodoWrite", "todowrite", "update_plan", "update_steps"}

ALLOWED_READ_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".pdf", ".mp4", ".mov"}
ALLOWED_READ_NAMES = {
    "agents.md", "claude.md", "readme.md", "package.json", "pnpm-workspace.yaml",
    "turbo.json", "cargo.toml", "go.work", "skill.md",
}
MAX_DIRECT_SOURCE_BYTES = 25 * 1024
HEAD_BYTES = 64 * 1024
TAIL_BYTES = 256 * 1024

HEAVY_CMD_PATTERNS = [
    (re.compile(r"\bcargo\s+(build|test|clippy|check|run|fmt|nextest)\b"), "cargo build/test/clippy"),
    (re.compile(r"\b(npm|pnpm|yarn|bun)\s+(test|run\s+(test|build|lint|typecheck|e2e)|exec\s+playwright)\b"), "JS build/test/E2E"),
    (re.compile(r"\b(npx\s+)?playwright\s+test\b"), "Playwright E2E"),
    (re.compile(r"\b(pytest|go\s+test|xcodebuild|\.?/gradlew|gradle|maestro\s+test)\b"), "test/build runner"),
    (re.compile(r"\bgh\s+(run\s+watch|pr\s+checks\s+.*--watch)\b"), "blocking `gh watch`"),
    (re.compile(r"\bsleep\s+([5-9]|\d{2,})\b"), "blocking `sleep`"),
    (re.compile(r"\bssh\b[^\n]*(?:<<|python3?\s+-)"), "inline remote SSH script"),
    (
        re.compile(r"\bssh\b[^\n]*(?:;|&&)[^\n]*\b(?:find|tail|xargs|systemctl|launchctl|brew|bun|npm|cargo|maestro|xcodebuild|install)\b"),
        "multi-step inline remote SSH diagnostic/deploy command",
    ),
    (
        re.compile(r"\bpython3?\s+-c\b[^\n]*(?:\.system_generated/|ci-artifacts|maestro|checks\[)"),
        "inline CI/log parsing script",
    ),
]

COORDINATOR_SKILL_RE = re.compile(r"(?:^|[\s`\"'/])(?:\$|/)project-coordinator\b|project-coordinator/SKILL\.md", re.IGNORECASE)
WORKER_BRIEF_MARKERS = (
    "## required final report",
    "read-only, do not edit",
    "do not modify `.t3-project/`",
    "## batch queue worker assignment",
    "do not hand-edit `.t3-project/board.md`",
    "do not spawn sub-agents",
)
UNDEPLOYED_QUALIFIER_RE = re.compile(
    r"(?:"
    r"\bdeploying\s+(?:in|with|next|soon|later|at|after|via|on)\b"
    r"|\b(?:still|currently)\s+deploying\b"
    r"|\(\s*deploying\b"
    r"|\b(?:awaiting|pending|queued\s+for|waiting\s+(?:on|for|to))\s+(?:[\w-]+\s+){0,2}deploy(?:ment)?\b"
    r"|\bnot\s+(?:yet\s+)?deployed\b|\bundeployed\b|\bafter\s+merge\b"
    r")",
    re.IGNORECASE,
)
UI_INTERNAL_ID_RE = re.compile(r"\b(?:T|D|R|REV|MV|QA|FIX|UX|LHF|G|V\d+|W|H)[-_]?\d+[a-z0-9-]*\b")
UI_PR_NUM_RE = re.compile(r"(?:^|\s|\()(#\d+)\b")
UI_COMMIT_SHA_RE = re.compile(r"\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b")
MCP_PREFIX_RE = re.compile(r"^mcp_[a-zA-Z0-9-]+_")


def allow(is_ag: bool) -> int:
    if is_ag:
        print("{}")
    return 0


def deny(is_ag: bool, reason: str) -> int:
    if is_ag:
        print(json.dumps({"decision": "deny", "reason": reason}))
    else:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))
    return 0


def parse_obj(val) -> dict:
    if isinstance(val, dict):
        return val
    if isinstance(val, str):
        try:
            p = json.loads(val)
            return p if isinstance(p, dict) else {"raw": val}
        except Exception:
            return {"raw": val}
    return {}


def normalize_tool_name(name: str) -> str:
    if "." in name:
        name = name.split(".")[-1]
    return MCP_PREFIX_RE.sub("", name)


def extract_tool(data: dict, is_ag: bool) -> tuple[str, dict]:
    if is_ag:
        tc = data.get("toolCall") or {}
        name, args = str(tc.get("name") or ""), parse_obj(tc.get("args"))
    else:
        name, args = str(data.get("tool_name") or ""), parse_obj(data.get("tool_input"))
    norm = normalize_tool_name(name)
    if norm == "call_mcp_tool":
        inner = normalize_tool_name(str(args.get("ToolName") or ""))
        iargs = parse_obj(args.get("Arguments"))
        if inner == "tool_call":
            return (normalize_tool_name(str(iargs.get("name") or "")), parse_obj(iargs.get("arguments")))
        return (inner, iargs)
    if norm == "tool_call":
        return (normalize_tool_name(str(args.get("name") or "")), parse_obj(args.get("arguments")))
    return (norm, args)


def find_project_root(paths: list[str]) -> str | None:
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


def is_coordinator_session(transcript_path: str) -> bool:
    if not transcript_path or not os.path.isfile(transcript_path):
        return False
    try:
        head_lines, tail_lines = read_head_tail_lines(transcript_path)
    except OSError:
        return False

    if head_lines is tail_lines:
        sample = head_lines[:80] + (head_lines[-120:] if len(head_lines) > 80 else [])
    else:
        sample = head_lines[:80] + tail_lines[-120:]
    first_user_checked = False
    for line in sample:
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except Exception:
            continue
        if not isinstance(entry, dict):
            continue
        t = entry.get("type")
        utext = ""
        if t == "USER_INPUT":
            utext = str(entry.get("content") or "")
        elif t == "user":
            c = (entry.get("message") or {}).get("content")
            utext = c if isinstance(c, str) else " ".join(str(b.get("text") or "") for b in (c or []) if isinstance(b, dict) and b.get("type") != "tool_result")
        elif t == "response_item":
            p = entry.get("payload") or {}
            if p.get("type") == "message" and p.get("role") == "user":
                utext = str(p.get("content") or "")
        if utext:
            low_u = utext.lower()
            if not first_user_checked:
                first_user_checked = True
                if any(m in low_u for m in WORKER_BRIEF_MARKERS) and not COORDINATOR_SKILL_RE.search(utext):
                    return False
            if COORDINATOR_SKILL_RE.search(utext):
                return True

        calls = []
        if t == "PLANNER_RESPONSE":
            for tc in entry.get("tool_calls") or []:
                if isinstance(tc, dict):
                    calls.append((str(tc.get("name") or ""), tc.get("args")))
        elif t == "assistant":
            for b in (entry.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    calls.append((str(b.get("name") or ""), b.get("input")))
        elif t == "response_item":
            p = entry.get("payload") or {}
            if p.get("type") in ("function_call", "custom_tool_call"):
                calls.append((str(p.get("name") or ""), p.get("arguments") or p.get("input")))

        for cname, cargs in calls:
            blob = (json.dumps(cargs) if not isinstance(cargs, str) else cargs).replace("\\", "/")
            if cname in READ_TOOLS and "project-coordinator/SKILL.md" in blob:
                return True
            if cname in EDIT_TOOLS and ".t3-project/board.md" in blob:
                return True
            if cname in SHELL_TOOLS and "coord.py" in blob and any(k in blob for k in (" init", " add ", " status", " announce", " inbox", " digest")):
                return True
    return False


def extract_edit_targets(tool_name: str, args: dict) -> list[str]:
    targets = []
    for k in ("file_path", "path", "Path", "filePath"):
        v = args.get(k)
        if isinstance(v, str) and v.strip():
            targets.append(v.strip().strip('"'))
    if tool_name == "apply_patch":
        raw = str(args.get("input") or args.get("patch") or args.get("raw") or "")
        for m in re.finditer(r"^\*\*\*\s+(?:Update|Add|Delete)\s+File:\s+(.+)$", raw, re.MULTILINE):
            targets.append(m.group(1).strip())
    return targets


def check_tasks_ui(tool_name: str, args: dict) -> str | None:
    pairs = []
    if tool_name in ("TaskCreate", "TaskUpdate"):
        lbl = str(args.get("subject") or args.get("description") or "").strip('"')
        st = str(args.get("status") or "").strip('"').lower()
        if lbl:
            pairs.append((lbl, st))
    else:
        items = None
        for key in ("steps", "todos", "plan", "tasks"):
            val = args.get(key)
            if isinstance(val, str):
                try:
                    val = json.loads(val)
                except Exception:
                    continue
            if isinstance(val, list):
                items = val
                break
        for it in items or []:
            if isinstance(it, dict):
                lbl = str(it.get("title") or it.get("content") or it.get("step") or it.get("subject") or "")
                st = str(it.get("status") or "").lower()
                if lbl:
                    pairs.append((lbl, st))
    if not pairs:
        return None
    jargon, premature = [], []
    for lbl, st in pairs:
        hits = UI_INTERNAL_ID_RE.findall(lbl) + UI_PR_NUM_RE.findall(lbl) + UI_COMMIT_SHA_RE.findall(lbl)
        if hits:
            jargon.append(f"`{lbl}` ({', '.join(dict.fromkeys(hits))})")
        if st in ("done", "completed") and UNDEPLOYED_QUALIFIER_RE.search(lbl):
            premature.append(f"`{lbl}`")
    issues = []
    if jargon:
        issues.append("Tasks UI contains internal IDs/SHAs/PR numbers: " + "; ".join(jargon[:4]) + ". Rewrite in plain English (tip: `coord.py tasks-ui`).")
    if premature:
        issues.append("Tasks UI marks undeployed item(s) done: " + ", ".join(premature[:4]) + ". Keep merged items awaiting deploy `in_progress`.")
    return ("Coordinator Tasks-UI Gate: " + " ".join(issues)) if issues else None


def check_stale_root_main(repo_root: str) -> str | None:
    if not os.path.exists(os.path.join(repo_root, ".git")):
        return None
    try:
        br = subprocess.run(["git", "-C", repo_root, "symbolic-ref", "--short", "HEAD"], capture_output=True, text=True, timeout=2)
        if br.returncode != 0 or not br.stdout.strip():
            return None
        bname = br.stdout.strip()
        remote_ref = f"origin/{bname}"
        if subprocess.run(["git", "-C", repo_root, "rev-parse", "--verify", "--quiet", remote_ref], capture_output=True, timeout=2).returncode != 0:
            return None
        behind = subprocess.run(["git", "-C", repo_root, "rev-list", "--count", f"HEAD..{remote_ref}"], capture_output=True, text=True, timeout=2)
        if behind.returncode == 0 and int(behind.stdout.strip() or "0") > 0:
            return f"Coordinator Stale-Base Gate: root `{bname}` is behind `{remote_ref}`. Fast-forward (`git merge --ff-only {remote_ref}`) before spawning a worktree worker."
    except Exception:
        return None
    return None


def check_worker_brief(args: dict) -> str | None:
    if str(args.get("role") or "").lower() != "implementation" or str(args.get("isolation") or "").lower() != "worktree":
        return None
    low = str(args.get("task") or "").lower()
    missing = []
    if not any(k in low for k in ("verify", "verification", "test", "clippy", "typecheck", "lint", "proof")):
        missing.append("verification/proof bar")
    if not any(k in low for k in ("owned", "scope", "off-limits", ".t3-project", "paths", "coord.py")):
        missing.append("scope/ownership or `.t3-project/` context")
    return ("Coordinator Worker-Brief Gate: implementation worktree brief is missing " + " and ".join(missing) + ".") if missing else None


def check_settle_hygiene(repo_root: str) -> str | None:
    db_path = os.path.join(repo_root, ".t3-project", "coord.db")
    if os.path.isfile(db_path):
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            rows = conn.execute("SELECT id, status FROM tasks WHERE status IN ('working', 'merged') ORDER BY id").fetchall()
            locks = conn.execute("SELECT resource, owner FROM locks WHERE expires_at > strftime('%Y-%m-%dT%H:%M:%SZ','now')").fetchall()
            conn.close()
            blocking = [f"`{r[0]}` ({r[1]})" for r in rows] + [f"lock `{l[0]}` ({l[1]})" for l in locks]
            return ("Coordinator Settle Gate: `.t3-project/coord.db` still has active/undeployed items: " + ", ".join(blocking[:8]) + ".") if blocking else None
        except Exception:
            pass
    return None


def main() -> int:
    try:
        data = json.load(sys.stdin)
    except Exception:
        return 0
    if not isinstance(data, dict):
        return 0

    is_ag = "toolCall" in data or "hookEventName" in data or "conversationId" in data
    paths = [p for p in ([data.get("cwd")] + list(data.get("workspacePaths") or [])) if isinstance(p, str) and p] or [os.getcwd()]
    repo_root = find_project_root(paths)
    if not repo_root:
        return allow(is_ag)
    if not is_coordinator_session(data.get("transcript_path") or data.get("transcriptPath") or ""):
        return allow(is_ag)

    tool_name, args = extract_tool(data, is_ag)
    if tool_name in TASK_TOOLS:
        err = check_tasks_ui(tool_name, args)
        if err:
            return deny(is_ag, err)
    elif tool_name in EDIT_TOOLS:
        has_db = os.path.isfile(os.path.join(repo_root, ".t3-project", "coord.db"))
        repo_norm = os.path.realpath(repo_root).replace("\\", "/")
        for p in extract_edit_targets(tool_name, args):
            norm = p.replace("\\", "/")
            real = os.path.realpath(p if os.path.isabs(p) else os.path.join(repo_root, p)).replace("\\", "/")
            if "/.t3-project/" in norm or norm.startswith(".t3-project/") or "/.t3-project/" in real:
                if has_db and real.endswith("/.t3-project/board.md"):
                    return deny(is_ag, "Coordinator SQLite Ledger Gate: `.t3-project/coord.db` is active — use `scripts/coord.py` instead of hand-editing `board.md`.")
                continue
            if "/brain/" in norm and "/scratch/" in norm:
                continue
            if "/.t3/worktrees/" in real or real == repo_norm or real.startswith(repo_norm + "/"):
                return deny(is_ag, f"Coordinator Stay-Clean Gate: blocked direct edit to `{p}`. Project Coordinators only edit `.t3-project/` — dispatch a worker via `delegate_task`.")
    elif tool_name in READ_TOOLS:
        path = str(args.get("file_path") or args.get("path") or args.get("Path") or "").strip().strip('"')
        norm = path.replace("\\", "/")
        if path and "/.t3-project/" not in norm and "/skills/" not in norm and "/brain/" not in norm:
            base = os.path.basename(norm).lower()
            if os.path.splitext(base)[1] not in ALLOWED_READ_EXTS and base not in ALLOWED_READ_NAMES:
                real = os.path.realpath(path if os.path.isabs(path) else os.path.join(repo_root, path))
                repo_norm = os.path.realpath(repo_root).replace("\\", "/")
                if "/.t3/worktrees/" in real.replace("\\", "/") or real.replace("\\", "/").startswith(repo_norm + "/"):
                    s, e, lim = args.get("StartLine") or args.get("offset"), args.get("EndLine"), args.get("limit")
                    windowed = (isinstance(s, int) and isinstance(e, int) and 0 <= (e - s) <= 250) or (isinstance(lim, int) and 0 < lim <= 250)
                    try:
                        if not windowed and os.path.isfile(real) and os.path.getsize(real) > MAX_DIRECT_SOURCE_BYTES:
                            return deny(is_ag, f"Coordinator Context-Bloat Gate: `{path}` is >25 KB. Dispatch a read-only research sub-agent for a compact summary.")
                    except OSError:
                        pass
    elif tool_name in SHELL_TOOLS:
        cmd = str(args.get("command") or args.get("CommandLine") or args.get("cmd") or "")
        if "coord.py" not in cmd:
            for pat, label in HEAVY_CMD_PATTERNS:
                if pat.search(cmd):
                    return deny(is_ag, f"Coordinator Stay-Clean Gate: blocked inline `{label}`. Delegate builds, tests, E2E, CI debugging, and multi-step SSH scripts via `delegate_task`.")
    elif tool_name == "delegate_task":
        if str(args.get("isolation") or "").lower() == "worktree":
            err = check_stale_root_main(repo_root)
            if err:
                return deny(is_ag, err)
        err = check_worker_brief(args)
        if err:
            return deny(is_ag, err)
    elif tool_name == "t3_thread_organize" and (args.get("settle") is True or str(args.get("action") or "").lower() == "settle"):
        err = check_settle_hygiene(repo_root)
        if err:
            return deny(is_ag, err)

    return allow(is_ag)


if __name__ == "__main__":
    sys.exit(main())
