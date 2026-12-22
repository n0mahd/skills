#!/usr/bin/env python3
"""Shared SQLite WAL coordination ledger & blackboard for Project Coordinator.

Zero external dependencies (Python 3 stdlib + sqlite3).
Provides typed shared state across Coordinator and parallel worktree/swarm workers:
  - announce : Coordinator broadcasts (base-branch shifts, contract changes, global rules)
  - tasks    : Atomic task & pull-able subtask ledger (no silent deletes; DB-enforced Merged != Done)
  - locks    : Exclusive TTL leases on shared hardware, build hosts, or semantic hotspots
  - notes    : Shared append-only worker/coordinator blackboard (mid-flight pitfalls & seams)
  - landed   : Immutable verified changelog of completed/merged work

Automatically renders a human-readable `.t3-project/board.md` view on every write.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sqlite3
import subprocess
import sys
from typing import Any

OPEN_STATUSES = ("waiting", "working", "ready", "merged", "queued")
EXIT_STATUSES = ("done", "canceled")
VALID_STATUSES = OPEN_STATUSES + EXIT_STATUSES
VALID_KINDS = ("assigned", "subtask", "gap")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS workstreams (
    name TEXT PRIMARY KEY,
    goal TEXT NOT NULL DEFAULT '',
    next_milestone TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    workstream TEXT NOT NULL,
    title TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('queued','working','ready','waiting','merged','done','canceled')),
    stage TEXT NOT NULL DEFAULT 'queued',
    kind TEXT NOT NULL DEFAULT 'assigned' CHECK (kind IN ('assigned','subtask','gap')),
    pool TEXT NOT NULL DEFAULT '',
    owner TEXT NOT NULL DEFAULT '',
    owned_paths TEXT NOT NULL DEFAULT '',
    branch TEXT NOT NULL DEFAULT '',
    pr_url TEXT NOT NULL DEFAULT '',
    thread_ref TEXT NOT NULL DEFAULT '',
    blocked_by TEXT NOT NULL DEFAULT '',
    requires_deploy INTEGER NOT NULL DEFAULT 0 CHECK (requires_deploy IN (0, 1)),
    verification TEXT NOT NULL DEFAULT '',
    deployed_at TEXT,
    cancel_reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT,
    CHECK (NOT (status = 'done' AND requires_deploy = 1 AND (deployed_at IS NULL OR trim(deployed_at) = ''))),
    CHECK (NOT (status = 'canceled' AND trim(cancel_reason) = ''))
);

CREATE TRIGGER IF NOT EXISTS prevent_task_delete
BEFORE DELETE ON tasks
BEGIN
    SELECT RAISE(ABORT, 'Silent task drops are forbidden: transition status to done or canceled with a reason instead.');
END;

CREATE TABLE IF NOT EXISTS locks (
    resource TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    task_id TEXT NOT NULL DEFAULT '',
    acquired_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS announce (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author TEXT NOT NULL DEFAULT 'coordinator',
    scope TEXT NOT NULL DEFAULT 'all',
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    author TEXT NOT NULL,
    task_id TEXT NOT NULL DEFAULT '',
    topic TEXT NOT NULL DEFAULT 'general',
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS landed (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    author TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT '',
    pr_url TEXT NOT NULL DEFAULT '',
    commit_sha TEXT NOT NULL DEFAULT '',
    files_changed TEXT NOT NULL DEFAULT '',
    verification TEXT NOT NULL DEFAULT '',
    proof TEXT NOT NULL DEFAULT '',
    deployed INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tasks_status_pool ON tasks(status, pool);
CREATE INDEX IF NOT EXISTS idx_notes_created ON notes(id DESC);
CREATE INDEX IF NOT EXISTS idx_announce_created ON announce(id DESC);
CREATE INDEX IF NOT EXISTS idx_landed_task ON landed(task_id);
"""


def utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def utc_future(ttl_seconds: int) -> str:
    t = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=max(1, ttl_seconds))
    return t.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def resolve_workspace_root(explicit_root: str | None) -> str:
    if explicit_root:
        return os.path.realpath(explicit_root)

    cwd = os.path.realpath(os.getcwd())
    # 1. If inside a git repo or git worktree, resolve main repo root via git-common-dir.
    try:
        common = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if common.returncode == 0 and common.stdout.strip():
            common_dir = common.stdout.strip()
            if not os.path.isabs(common_dir):
                common_dir = os.path.realpath(os.path.join(cwd, common_dir))
            else:
                common_dir = os.path.realpath(common_dir)
            if os.path.basename(common_dir) == ".git":
                candidate = os.path.dirname(common_dir)
                if os.path.isdir(os.path.join(candidate, ".t3-project")):
                    return candidate
    except Exception:
        pass

    # 2. Walk up looking for an existing .t3-project/ (supports multi-repo containers).
    cur = cwd
    while True:
        if os.path.isdir(os.path.join(cur, ".t3-project")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent

    # 3. Fallback to git toplevel (single-repo init) or cwd (multi-repo container init).
    try:
        top = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=2,
        )
        if top.returncode == 0 and top.stdout.strip():
            return os.path.realpath(top.stdout.strip())
    except Exception:
        pass
    return cwd


def db_path_for(root: str, explicit_db: str | None) -> str:
    if explicit_db:
        return os.path.realpath(explicit_db)
    return os.path.join(root, ".t3-project", "coord.db")


def connect(db_path: str) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=10000;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(SCHEMA_SQL)
    return conn


def split_ids(raw: str) -> list[str]:
    if not raw:
        return []
    return [tok.strip() for tok in re.split(r"[,\s]+", raw) if tok.strip() and tok.strip().lower() not in ("none", "-", "—")]


def next_task_id(conn: sqlite3.Connection, prefix: str = "T") -> str:
    rows = conn.execute("SELECT id FROM tasks").fetchall()
    max_num = 0
    pat = re.compile(rf"^{re.escape(prefix)}-(\d+)$", re.IGNORECASE)
    for r in rows:
        m = pat.match(r["id"])
        if m:
            max_num = max(max_num, int(m.group(1)))
    return f"{prefix}-{max_num + 1}"


def ensure_workstream(conn: sqlite3.Connection, name: str, goal: str = "", next_milestone: str = "") -> None:
    now = utc_now()
    existing = conn.execute("SELECT name FROM workstreams WHERE name = ?", (name,)).fetchone()
    if not existing:
        conn.execute(
            "INSERT INTO workstreams(name, goal, next_milestone, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (name, goal, next_milestone, now, now),
        )
    elif goal or next_milestone:
        conn.execute(
            "UPDATE workstreams SET goal = COALESCE(NULLIF(?, ''), goal), next_milestone = COALESCE(NULLIF(?, ''), next_milestone), updated_at = ? WHERE name = ?",
            (goal, next_milestone, now, name),
        )


def find_unblocked_tasks(conn: sqlite3.Connection, pool: str = "", kind: str = "") -> list[dict[str, Any]]:
    exited = {r["id"].upper() for r in conn.execute("SELECT id FROM tasks WHERE status IN ('done','canceled')").fetchall()}
    query = "SELECT * FROM tasks WHERE status = 'queued'"
    params: list[Any] = []
    if pool:
        query += " AND pool = ?"
        params.append(pool)
    if kind:
        query += " AND kind = ?"
        params.append(kind)
    query += " ORDER BY created_at ASC, id ASC"
    rows = conn.execute(query, params).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        deps = [d.upper() for d in split_ids(r["blocked_by"])]
        if all(d in exited for d in deps):
            out.append(dict(r))
    return out


def purge_expired_locks(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM locks WHERE expires_at <= ?", (utc_now(),))


def md_cell(val: str) -> str:
    return (val or "—").replace("|", "/").replace("\n", " ").strip() or "—"


def plain_tasks_ui_items(conn: sqlite3.Connection, done_limit: int = 5) -> list[dict[str, str]]:
    """Build plain-English PM Tasks UI items (zero internal IDs, SHAs, or PR numbers)."""
    stage_map = {
        "queued": ("pending", "queued next"),
        "waiting": ("pending", "waiting on you"),
        "ready": ("pending", "waiting for your approval"),
        "merged": ("in_progress", "merged, waiting to deploy"),
        "working": ("in_progress", "in progress"),
        "done": ("done", "live"),
    }
    open_rows = conn.execute(
        "SELECT workstream, title, status, stage, requires_deploy, deployed_at FROM tasks "
        "WHERE status IN ('waiting','working','ready','merged','queued') "
        "ORDER BY CASE status WHEN 'waiting' THEN 1 WHEN 'working' THEN 2 WHEN 'merged' THEN 3 WHEN 'ready' THEN 4 ELSE 5 END, updated_at DESC"
    ).fetchall()
    done_rows = conn.execute(
        "SELECT workstream, title, status, stage, requires_deploy, deployed_at FROM tasks "
        "WHERE status = 'done' ORDER BY COALESCE(completed_at, updated_at) DESC LIMIT ?",
        (done_limit,),
    ).fetchall()

    all_rows = list(open_rows) + list(done_rows)
    distinct_ws = {r["workstream"] for r in open_rows if r["workstream"]}
    multi_ws = len(distinct_ws) > 1

    items: list[dict[str, str]] = []
    for r in all_rows[:12]:
        ui_status, default_stage = stage_map[r["status"]]
        stage = (r["stage"] or "").strip()
        if r["status"] == "done":
            stage = "live" if r["requires_deploy"] else "complete"
        elif r["status"] == "merged":
            stage = stage if stage and "deploy" in stage.lower() else default_stage
        elif not stage or stage.lower() in ("queued", "working", "ready", "waiting"):
            stage = default_stage
        prefix = f"{r['workstream']}: " if (multi_ws and r["workstream"]) else ""
        # Strip any accidental internal IDs / PR numbers / SHAs from title
        clean_title = re.sub(r"\b(?:T|D|R|REV|MV|QA|FIX|UX|LHF|G|V\d+|W|H)[-_]?\d+[a-z0-9-]*\b:?\s*", "", r["title"]).strip()
        clean_title = re.sub(r"\s*\(?#\d+\)?", "", clean_title).strip()
        items.append({"title": f"{prefix}{clean_title} — {stage}", "status": ui_status})
    return items


def render_board(conn: sqlite3.Connection, board_path: str) -> None:
    purge_expired_locks(conn)
    tasks = [dict(r) for r in conn.execute("SELECT * FROM tasks ORDER BY updated_at DESC, id ASC").fetchall()]
    ws_rows = [dict(r) for r in conn.execute("SELECT * FROM workstreams ORDER BY updated_at DESC").fetchall()]
    locks = [dict(r) for r in conn.execute("SELECT * FROM locks ORDER BY resource ASC").fetchall()]
    announces = [dict(r) for r in conn.execute("SELECT * FROM announce ORDER BY id DESC LIMIT 5").fetchall()]
    notes = [dict(r) for r in conn.execute("SELECT * FROM notes ORDER BY id DESC LIMIT 8").fetchall()]

    by_status: dict[str, list[dict[str, Any]]] = {s: [] for s in VALID_STATUSES}
    gaps: list[dict[str, Any]] = []
    for t in tasks:
        if t["kind"] == "gap" and t["status"] in OPEN_STATUSES:
            gaps.append(t)
        by_status[t["status"]].append(t)

    lines: list[str] = [
        "# Project Board",
        "",
        "> Auto-rendered from `.t3-project/coord.db` by `coord.py`. Use `coord.py` to mutate state (SQLite enforces `Merged != Done`, no silent drops, atomic subtask claims, and exclusive locks).",
        "",
        "## Workstreams (Sub-Projects)",
        "| Workstream | Outcome / Goal | Progress | Live for User? | Next Milestone |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]

    ws_names = [w["name"] for w in ws_rows]
    for t in tasks:
        if t["workstream"] not in ws_names:
            ws_names.append(t["workstream"])
    ws_meta = {w["name"]: w for w in ws_rows}

    for ws in ws_names:
        wt = [t for t in tasks if t["workstream"] == ws and t["status"] != "canceled"]
        if not wt:
            continue
        done_n = sum(1 for t in wt if t["status"] == "done")
        merged_n = sum(1 for t in wt if t["status"] == "merged")
        active_n = sum(1 for t in wt if t["status"] in ("working", "ready", "waiting", "queued"))
        live_str = "Yes" if (done_n == len(wt) and done_n > 0) else ("Merged, awaiting deploy" if merged_n and not active_n else "Not yet")
        meta = ws_meta.get(ws, {})
        lines.append(
            f"| {md_cell(ws)} | {md_cell(meta.get('goal', ''))} | {done_n}/{len(wt)} done"
            + (f", {merged_n} awaiting deploy" if merged_n else "")
            + f" | {live_str} | {md_cell(meta.get('next_milestone', ''))} |"
        )

    lines += ["", "## Waiting on You"]
    if by_status["waiting"]:
        lines += ["| ID | Workstream | Task | Stage | Notes |", "| :--- | :--- | :--- | :--- | :--- |"]
        for t in by_status["waiting"]:
            lines.append(f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {md_cell(t['stage'])} | {md_cell(t['details'])} |")
    else:
        lines.append("_Nothing currently blocked on user input._")

    lines += [
        "",
        "## Working (Active Ownership & Deployment)",
        "| ID | Workstream | Task | Stage | Owned Paths / Resources | Branch / PR | Delegate / Owner | Notes |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for t in by_status["working"]:
        bp = " / ".join(x for x in (t["branch"], t["pr_url"]) if x)
        own = " / ".join(x for x in (t["owner"], t["thread_ref"]) if x)
        lines.append(
            f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {md_cell(t['stage'])} "
            f"| {md_cell(t['owned_paths'])} | {md_cell(bp)} | {md_cell(own)} | {md_cell(t['details'])} |"
        )

    lines += [
        "",
        "## Ready for Review (Not Done Yet)",
        "| ID | Workstream | Task | PR | Tests & Real-Target Proof | Stage |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for t in by_status["ready"]:
        lines.append(
            f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {md_cell(t['pr_url'] or t['branch'])} "
            f"| {md_cell(t['verification'])} | {md_cell(t['stage'])} |"
        )

    lines += [
        "",
        "## Merged (Awaiting Deploy — Not Done Yet)",
        "| ID | Workstream | Task | PR / Branch | Verification Proof | Next Gate |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for t in by_status["merged"]:
        lines.append(
            f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {md_cell(t['pr_url'] or t['branch'])} "
            f"| {md_cell(t['verification'])} | {md_cell(t['stage'] or 'deploy & verify live')} |"
        )

    lines += [
        "",
        "## Queued (Sequenced / Pull Pool)",
        "| ID | Workstream | Task | Pool / Kind | Target Paths | Blocked By |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for t in by_status["queued"]:
        pk = f"{t['kind']} ({t['pool']})" if t["pool"] else t["kind"]
        lines.append(
            f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {md_cell(pk)} "
            f"| {md_cell(t['owned_paths'])} | {md_cell(t['blocked_by'])} |"
        )

    lines += ["", "## Open Gaps"]
    if gaps:
        lines += ["| ID | Workstream | Gap | Status | Notes |", "| :--- | :--- | :--- | :--- | :--- |"]
        for t in gaps:
            lines.append(f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {t['status']} | {md_cell(t['details'])} |")
    else:
        lines.append("_No open cross-task gaps._")

    lines += [
        "",
        "## Active Hardware / Hotspot Locks",
        "| Resource | Owner | Task | Expires (UTC) |",
        "| :--- | :--- | :--- | :--- |",
    ]
    for lk in locks:
        lines.append(f"| {md_cell(lk['resource'])} | {md_cell(lk['owner'])} | {md_cell(lk['task_id'])} | {lk['expires_at']} |")

    lines += [
        "",
        "## Canceled / Deferred (Explicit Exit Only)",
        "| ID | Workstream | Task | Reason | Updated |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]
    for t in by_status["canceled"][:15]:
        lines.append(
            f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {md_cell(t['cancel_reason'])} | {t['updated_at'][:10]} |"
        )

    lines += [
        "",
        "## Done (Fully Verified & Shipped — Latest 15 in View; Full History in coord.db)",
        "| ID | Workstream | Task | PR / Branch | Verification & Deploy Status | Completed |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for t in by_status["done"][:15]:
        dep = f"Live ({t['deployed_at'][:16]})" if t["deployed_at"] else ("Deploy: N/A" if not t["requires_deploy"] else "Verified")
        v = f"{t['verification']} · {dep}" if t["verification"] else dep
        lines.append(
            f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {md_cell(t['pr_url'] or t['branch'])} "
            f"| {md_cell(v)} | {(t['completed_at'] or t['updated_at'])[:10]} |"
        )

    if announces or notes:
        lines += ["", "## Recent Blackboard (Announcements & Sibling Notes)"]
        for a in announces:
            lines.append(f"- **[ANNOUNCE #{a['id']} · {a['scope']}]** {a['message']} _({a['created_at'][:16]})_")
        for n in notes:
            tag = f"{n['topic']}" + (f"/{n['task_id']}" if n["task_id"] else "")
            lines.append(f"- **[NOTE #{n['id']} · {n['author']} · {tag}]** {n['message']} _({n['created_at'][:16]})_")

    tmp_path = board_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(tmp_path, board_path)


def emit(data: Any, as_json: bool, text_fallback: str = "") -> int:
    if as_json or not text_fallback:
        print(json.dumps(data, indent=2))
    else:
        print(text_fallback)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Project Coordinator SQLite WAL ledger & blackboard CLI")
    p.add_argument("--root", help="Workspace root containing .t3-project/")
    p.add_argument("--db", help="Explicit path to coord.db")
    p.add_argument("--json", action="store_true", help="Output JSON")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init", help="Initialize coord.db and render board.md")

    st = sub.add_parser("status", help="Compact Coordinator status digest + plain-English Tasks UI")
    st.add_argument("--json", dest="cmd_json", action="store_true")

    ws_p = sub.add_parser("workstream", help="Create or update a workstream goal/milestone")
    ws_p.add_argument("--name", required=True)
    ws_p.add_argument("--goal", default="")
    ws_p.add_argument("--next", dest="next_milestone", default="")

    add_p = sub.add_parser("add", help="Add a task or pull-able subtask atomically")
    add_p.add_argument("--id", default="")
    add_p.add_argument("--workstream", required=True)
    add_p.add_argument("--title", required=True)
    add_p.add_argument("--details", default="")
    add_p.add_argument("--status", default="queued", choices=VALID_STATUSES)
    add_p.add_argument("--stage", default="")
    add_p.add_argument("--kind", default="assigned", choices=VALID_KINDS)
    add_p.add_argument("--pool", default="")
    add_p.add_argument("--owner", default="")
    add_p.add_argument("--paths", default="")
    add_p.add_argument("--branch", default="")
    add_p.add_argument("--pr", default="")
    add_p.add_argument("--thread", default="")
    add_p.add_argument("--blocked-by", default="")
    add_p.add_argument("--requires-deploy", action="store_true")
    add_p.add_argument("--verification", default="")
    add_p.add_argument("--deployed", action="store_true")
    add_p.add_argument("--cancel-reason", default="")

    up_p = sub.add_parser("update", help="Update an existing task")
    up_p.add_argument("id")
    up_p.add_argument("--status", choices=VALID_STATUSES)
    up_p.add_argument("--stage")
    up_p.add_argument("--title")
    up_p.add_argument("--details")
    up_p.add_argument("--owner")
    up_p.add_argument("--paths")
    up_p.add_argument("--branch")
    up_p.add_argument("--pr")
    up_p.add_argument("--thread")
    up_p.add_argument("--blocked-by")
    up_p.add_argument("--requires-deploy", choices=("0", "1"))
    up_p.add_argument("--verification")
    up_p.add_argument("--deployed", action="store_true")
    up_p.add_argument("--cancel-reason")

    cl_p = sub.add_parser("claim", help="Atomically claim the next unblocked queued task/subtask")
    cl_p.add_argument("--owner", required=True)
    cl_p.add_argument("--pool", default="")
    cl_p.add_argument("--kind", default="")
    cl_p.add_argument("--lock", dest="lock_resource", default="")
    cl_p.add_argument("--ttl", type=int, default=3600)

    la_p = sub.add_parser("land", help="Log verified completion in `landed`, advance task, release locks")
    la_p.add_argument("id")
    la_p.add_argument("--author", required=True)
    la_p.add_argument("--branch", default="")
    la_p.add_argument("--pr", default="")
    la_p.add_argument("--sha", default="")
    la_p.add_argument("--files", default="")
    la_p.add_argument("--verification", default="")
    la_p.add_argument("--proof", default="")
    la_p.add_argument("--status", choices=("ready", "merged", "done"), default="")
    la_p.add_argument("--stage", default="")
    la_p.add_argument("--deployed", action="store_true")

    sub.add_parser("unblocked", help="List queued tasks whose dependencies are all finished")

    an_p = sub.add_parser("announce", help="Broadcast a global/pool announcement to workers")
    an_p.add_argument("--message", required=True)
    an_p.add_argument("--scope", default="all")
    an_p.add_argument("--author", default="coordinator")

    no_p = sub.add_parser("note", help="Append a discovery/pitfall/seam note to the shared blackboard")
    no_p.add_argument("--author", required=True)
    no_p.add_argument("--message", required=True)
    no_p.add_argument("--task", default="")
    no_p.add_argument("--topic", default="general")

    cx_p = sub.add_parser("context", help="Worker read: recent announcements, sibling notes, locks, and landed work")
    cx_p.add_argument("--since-id", type=int, default=0)
    cx_p.add_argument("--limit", type=int, default=15)
    cx_p.add_argument("--pool", default="")

    lk_p = sub.add_parser("lock", help="Acquire or renew an exclusive resource/hardware lock")
    lk_p.add_argument("resource")
    lk_p.add_argument("--owner", required=True)
    lk_p.add_argument("--task", default="")
    lk_p.add_argument("--ttl", type=int, default=3600)

    ul_p = sub.add_parser("unlock", help="Release an exclusive lock")
    ul_p.add_argument("resource")
    ul_p.add_argument("--owner", default="")
    ul_p.add_argument("--force", action="store_true")

    sub.add_parser("locks", help="List active unexpired locks")
    sub.add_parser("tasks-ui", help="Emit plain-English PM Tasks UI JSON items")
    sub.add_parser("render", help="Re-render .t3-project/board.md from coord.db")

    args = p.parse_args(argv)
    as_json = bool(args.json or getattr(args, "cmd_json", False))
    root = resolve_workspace_root(args.root)
    db_path = db_path_for(root, args.db)
    board_path = os.path.join(os.path.dirname(db_path), "board.md")
    conn = connect(db_path)

    try:
        if args.cmd == "init":
            backup_path = None
            task_count = conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
            if task_count == 0 and os.path.isfile(board_path):
                try:
                    existing_md = open(board_path, "r", encoding="utf-8", errors="replace").read()
                except OSError:
                    existing_md = ""
                if existing_md.strip() and "Auto-rendered from `.t3-project/coord.db`" not in existing_md:
                    backup_path = os.path.join(os.path.dirname(board_path), "board.legacy.md")
                    if not os.path.exists(backup_path):
                        with open(backup_path, "w", encoding="utf-8") as bf:
                            bf.write(existing_md)
            render_board(conn, board_path)
            msg = f"Initialized {db_path} and rendered {board_path}"
            if backup_path:
                msg += f" (backed up existing board.md to {backup_path} — import open tasks via `coord.py add`)"
            return emit({"ok": True, "root": root, "db": db_path, "board": board_path, "legacy_backup": backup_path}, as_json, msg)

        if args.cmd == "render":
            render_board(conn, board_path)
            return emit({"ok": True, "board": board_path}, as_json, f"Rendered {board_path}")

        if args.cmd == "workstream":
            conn.execute("BEGIN IMMEDIATE")
            ensure_workstream(conn, args.name, args.goal, args.next_milestone)
            conn.execute("COMMIT")
            render_board(conn, board_path)
            return emit({"ok": True, "workstream": args.name}, as_json, f"Updated workstream: {args.name}")

        if args.cmd == "add":
            now = utc_now()
            conn.execute("BEGIN IMMEDIATE")
            tid = args.id.strip() or next_task_id(conn, "G" if args.kind == "gap" else "T")
            ensure_workstream(conn, args.workstream)
            stage = args.stage or ("live" if args.status == "done" else args.status)
            deployed_at = now if args.deployed else None
            completed_at = now if args.status == "done" else None
            try:
                conn.execute(
                    """INSERT INTO tasks(
                        id, workstream, title, details, status, stage, kind, pool, owner,
                        owned_paths, branch, pr_url, thread_ref, blocked_by, requires_deploy,
                        verification, deployed_at, cancel_reason, created_at, updated_at, completed_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        tid, args.workstream, args.title, args.details, args.status, stage, args.kind,
                        args.pool, args.owner, args.paths, args.branch, args.pr, args.thread,
                        args.blocked_by, 1 if args.requires_deploy else 0, args.verification,
                        deployed_at, args.cancel_reason, now, now, completed_at,
                    ),
                )
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as e:
                conn.execute("ROLLBACK")
                sys.stderr.write(f"ERROR: {e}\n")
                return 2
            render_board(conn, board_path)
            row = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (tid,)).fetchone())
            return emit(row, as_json, f"Added {tid} [{row['status']}] ({row['workstream']}): {row['title']}")

        if args.cmd == "update":
            now = utc_now()
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("SELECT * FROM tasks WHERE id = ?", (args.id,)).fetchone()
            if not cur:
                conn.execute("ROLLBACK")
                sys.stderr.write(f"ERROR: task {args.id} not found\n")
                return 1
            updates: dict[str, Any] = {"updated_at": now}
            for flag, col in (
                ("status", "status"), ("stage", "stage"), ("title", "title"), ("details", "details"),
                ("owner", "owner"), ("paths", "owned_paths"), ("branch", "branch"), ("pr", "pr_url"),
                ("thread", "thread_ref"), ("blocked_by", "blocked_by"), ("verification", "verification"),
                ("cancel_reason", "cancel_reason"),
            ):
                val = getattr(args, flag)
                if val is not None:
                    updates[col] = val
            if args.requires_deploy is not None:
                updates["requires_deploy"] = int(args.requires_deploy)
            if args.deployed:
                updates["deployed_at"] = now
            new_status = updates.get("status", cur["status"])
            if new_status == "done" and not cur["completed_at"]:
                updates["completed_at"] = now
            if new_status in EXIT_STATUSES:
                conn.execute("DELETE FROM locks WHERE task_id = ?", (args.id,))
            cols_sql = ", ".join(f"{k} = ?" for k in updates)
            try:
                conn.execute(f"UPDATE tasks SET {cols_sql} WHERE id = ?", [*updates.values(), args.id])
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as e:
                conn.execute("ROLLBACK")
                sys.stderr.write(f"ERROR (invariant violation): {e}\n")
                return 2
            render_board(conn, board_path)
            row = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (args.id,)).fetchone())
            return emit(row, as_json, f"Updated {args.id} -> status={row['status']} stage={row['stage']}")

        if args.cmd == "claim":
            now = utc_now()
            conn.execute("BEGIN IMMEDIATE")
            purge_expired_locks(conn)
            if args.lock_resource:
                held = conn.execute("SELECT * FROM locks WHERE resource = ?", (args.lock_resource,)).fetchone()
                if held and held["owner"] != args.owner:
                    conn.execute("ROLLBACK")
                    return emit({"claimed": None, "reason": f"lock `{args.lock_resource}` held by {held['owner']} until {held['expires_at']}"}, True)
            candidates = find_unblocked_tasks(conn, pool=args.pool, kind=args.kind)
            if not candidates:
                conn.execute("ROLLBACK")
                return emit({"claimed": None, "reason": "no unblocked queued tasks"}, as_json, "No unblocked queued tasks available.")
            target = candidates[0]
            cur = conn.execute(
                "UPDATE tasks SET status = 'working', stage = 'building', owner = ?, updated_at = ? "
                "WHERE id = ? AND status = 'queued' RETURNING *",
                (args.owner, now, target["id"]),
            ).fetchone()
            if not cur:
                conn.execute("ROLLBACK")
                return emit({"claimed": None, "reason": "concurrently claimed"}, True)
            if args.lock_resource:
                conn.execute(
                    "INSERT INTO locks(resource, owner, task_id, acquired_at, expires_at) VALUES (?,?,?,?,?) "
                    "ON CONFLICT(resource) DO UPDATE SET owner=excluded.owner, task_id=excluded.task_id, acquired_at=excluded.acquired_at, expires_at=excluded.expires_at",
                    (args.lock_resource, args.owner, target["id"], now, utc_future(args.ttl)),
                )
            conn.execute("COMMIT")
            render_board(conn, board_path)
            claimed = dict(cur)
            return emit({"claimed": claimed}, as_json, f"Claimed {claimed['id']} ({claimed['workstream']}): {claimed['title']}")

        if args.cmd == "land":
            now = utc_now()
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute("SELECT * FROM tasks WHERE id = ?", (args.id,)).fetchone()
            if not cur:
                conn.execute("ROLLBACK")
                sys.stderr.write(f"ERROR: task {args.id} not found\n")
                return 1
            new_status = args.status or ("done" if (args.deployed or not cur["requires_deploy"]) else "merged")
            new_stage = args.stage or ("live" if new_status == "done" else ("merged, waiting to deploy" if new_status == "merged" else "waiting for review"))
            deployed_at = now if args.deployed else cur["deployed_at"]
            completed_at = now if new_status == "done" else cur["completed_at"]
            try:
                conn.execute(
                    """INSERT INTO landed(task_id, author, branch, pr_url, commit_sha, files_changed, verification, proof, deployed, created_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (
                        args.id, args.author, args.branch or cur["branch"], args.pr or cur["pr_url"],
                        args.sha, args.files, args.verification or cur["verification"], args.proof,
                        1 if args.deployed else 0, now,
                    ),
                )
                conn.execute(
                    """UPDATE tasks SET status=?, stage=?, branch=COALESCE(NULLIF(?,''), branch),
                       pr_url=COALESCE(NULLIF(?,''), pr_url), verification=COALESCE(NULLIF(?,''), verification),
                       deployed_at=?, completed_at=?, updated_at=? WHERE id=?""",
                    (new_status, new_stage, args.branch, args.pr, args.verification, deployed_at, completed_at, now, args.id),
                )
                conn.execute("DELETE FROM locks WHERE task_id = ?", (args.id,))
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as e:
                conn.execute("ROLLBACK")
                sys.stderr.write(f"ERROR (invariant violation): {e}\n")
                return 2
            render_board(conn, board_path)
            unblocked = find_unblocked_tasks(conn)
            return emit(
                {"ok": True, "id": args.id, "status": new_status, "unblocked": [u["id"] for u in unblocked]},
                as_json,
                f"Landed {args.id} -> {new_status} ({new_stage})"
                + (f" | newly unblocked: {', '.join(u['id'] for u in unblocked)}" if unblocked else ""),
            )

        if args.cmd == "unblocked":
            items = find_unblocked_tasks(conn)
            txt = "\n".join(f"{t['id']} [{t['workstream']}] {t['title']}" for t in items) or "None."
            return emit(items, as_json, txt)

        if args.cmd == "announce":
            now = utc_now()
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "INSERT INTO announce(author, scope, message, created_at) VALUES (?,?,?,?) RETURNING *",
                (args.author, args.scope, args.message, now),
            ).fetchone()
            conn.execute("COMMIT")
            render_board(conn, board_path)
            row = dict(cur)
            return emit(row, as_json, f"Announced #{row['id']} [{row['scope']}]: {row['message']}")

        if args.cmd == "note":
            now = utc_now()
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                "INSERT INTO notes(author, task_id, topic, message, created_at) VALUES (?,?,?,?,?) RETURNING *",
                (args.author, args.task, args.topic, args.message, now),
            ).fetchone()
            conn.execute("COMMIT")
            render_board(conn, board_path)
            row = dict(cur)
            return emit(row, as_json, f"Note #{row['id']} [{row['author']}/{row['topic']}]: {row['message']}")

        if args.cmd == "context":
            purge_expired_locks(conn)
            ann_sql = "SELECT * FROM announce WHERE id > ?"
            ann_params: list[Any] = [args.since_id]
            if args.pool:
                ann_sql += " AND scope IN ('all', ?)"
                ann_params.append(args.pool)
            ann_sql += " ORDER BY id DESC LIMIT ?"
            ann_params.append(args.limit)
            announces = [dict(r) for r in conn.execute(ann_sql, ann_params).fetchall()]
            notes = [dict(r) for r in conn.execute("SELECT * FROM notes WHERE id > ? ORDER BY id DESC LIMIT ?", (args.since_id, args.limit)).fetchall()]
            locks = [dict(r) for r in conn.execute("SELECT * FROM locks ORDER BY resource ASC").fetchall()]
            landed = [dict(r) for r in conn.execute("SELECT task_id, author, pr_url, commit_sha, verification, created_at FROM landed ORDER BY id DESC LIMIT 10").fetchall()]
            payload = {"announce": announces, "notes": notes, "locks": locks, "recent_landed": landed}
            if as_json:
                return emit(payload, True)
            out: list[str] = ["=== Coordinator Blackboard Context ==="]
            if announces:
                out.append("Announcements:")
                for a in reversed(announces):
                    out.append(f"  [#{a['id']} {a['scope']}] {a['message']}")
            if notes:
                out.append("Sibling Notes:")
                for n in reversed(notes):
                    out.append(f"  [#{n['id']} {n['author']} {n['topic']} {n['task_id']}] {n['message']}")
            if locks:
                out.append("Active Locks:")
                for lk in locks:
                    out.append(f"  {lk['resource']} -> {lk['owner']} (task {lk['task_id'] or '-'}, exp {lk['expires_at']})")
            if landed:
                out.append("Recently Landed:")
                for l in landed[:5]:
                    out.append(f"  {l['task_id']} by {l['author']} ({l['pr_url'] or l['commit_sha'] or '-'}): {l['verification']}")
            print("\n".join(out))
            return 0

        if args.cmd == "lock":
            now = utc_now()
            conn.execute("BEGIN IMMEDIATE")
            purge_expired_locks(conn)
            held = conn.execute("SELECT * FROM locks WHERE resource = ?", (args.resource,)).fetchone()
            if held and held["owner"] != args.owner:
                conn.execute("ROLLBACK")
                sys.stderr.write(f"LOCKED: `{args.resource}` is held by `{held['owner']}` (task {held['task_id'] or '-'}) until {held['expires_at']}\n")
                return 1
            exp = utc_future(args.ttl)
            conn.execute(
                "INSERT INTO locks(resource, owner, task_id, acquired_at, expires_at) VALUES (?,?,?,?,?) "
                "ON CONFLICT(resource) DO UPDATE SET task_id=excluded.task_id, acquired_at=excluded.acquired_at, expires_at=excluded.expires_at",
                (args.resource, args.owner, args.task, now, exp),
            )
            conn.execute("COMMIT")
            render_board(conn, board_path)
            return emit({"ok": True, "resource": args.resource, "owner": args.owner, "expires_at": exp}, as_json, f"Locked `{args.resource}` for {args.owner} until {exp}")

        if args.cmd == "unlock":
            conn.execute("BEGIN IMMEDIATE")
            held = conn.execute("SELECT * FROM locks WHERE resource = ?", (args.resource,)).fetchone()
            if held and not args.force and args.owner and held["owner"] != args.owner:
                conn.execute("ROLLBACK")
                sys.stderr.write(f"ERROR: `{args.resource}` is owned by `{held['owner']}`, not `{args.owner}` (use --force to override)\n")
                return 1
            conn.execute("DELETE FROM locks WHERE resource = ?", (args.resource,))
            conn.execute("COMMIT")
            render_board(conn, board_path)
            return emit({"ok": True, "resource": args.resource}, as_json, f"Unlocked `{args.resource}`")

        if args.cmd == "locks":
            purge_expired_locks(conn)
            locks = [dict(r) for r in conn.execute("SELECT * FROM locks ORDER BY resource ASC").fetchall()]
            txt = "\n".join(f"{l['resource']} -> {l['owner']} (task {l['task_id'] or '-'}, exp {l['expires_at']})" for l in locks) or "No active locks."
            return emit(locks, as_json, txt)

        if args.cmd == "tasks-ui":
            items = plain_tasks_ui_items(conn)
            return emit(items, True)

        if args.cmd == "status":
            purge_expired_locks(conn)
            counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status").fetchall()}
            open_tasks = [dict(r) for r in conn.execute("SELECT id, workstream, title, status, stage, owner, owned_paths, pr_url, blocked_by FROM tasks WHERE status IN ('waiting','working','ready','merged','queued') ORDER BY status, id").fetchall()]
            unblocked = find_unblocked_tasks(conn)
            locks = [dict(r) for r in conn.execute("SELECT * FROM locks ORDER BY resource ASC").fetchall()]
            notes = [dict(r) for r in conn.execute("SELECT id, author, task_id, topic, message FROM notes ORDER BY id DESC LIMIT 5").fetchall()]
            announces = [dict(r) for r in conn.execute("SELECT id, scope, message FROM announce ORDER BY id DESC LIMIT 3").fetchall()]
            ui_items = plain_tasks_ui_items(conn)
            payload = {
                "counts": counts,
                "open_tasks": open_tasks,
                "unblocked_queued": [u["id"] for u in unblocked],
                "locks": locks,
                "recent_announce": announces,
                "recent_notes": notes,
                "tasks_ui": ui_items,
            }
            if as_json:
                return emit(payload, True)
            lines = [f"Counts: {counts} | Unblocked queued: {[u['id'] for u in unblocked]} | Active locks: {[l['resource'] for l in locks]}"]
            for t in open_tasks:
                lines.append(f"  [{t['status']:7}] {t['id']} ({t['workstream']}): {t['title']} — {t['stage']}" + (f" (owner={t['owner']})" if t["owner"] else ""))
            if notes:
                lines.append("Latest notes:")
                for n in notes:
                    lines.append(f"  #{n['id']} [{n['author']}/{n['topic']}]: {n['message']}")
            print("\n".join(lines))
            return 0
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
