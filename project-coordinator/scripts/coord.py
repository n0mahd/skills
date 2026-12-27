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
import html
import json
import os
import re
import sqlite3
import subprocess
import sys
from typing import Any
from urllib.parse import urlparse

OPEN_STATUSES = ("waiting", "working", "ready", "merged", "queued")
EXIT_STATUSES = ("done", "canceled")
VALID_STATUSES = OPEN_STATUSES + EXIT_STATUSES
VALID_KINDS = ("assigned", "subtask", "gap")

BRIEF_BUDGET_OK_BYTES = 10240
BRIEF_BUDGET_WARN_BYTES = 16384
DURABLE_NOTE_TOPICS = frozenset({"pitfall", "contract", "reuse", "friction"})

WORKSTREAM_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("status", "TEXT NOT NULL DEFAULT 'active'"),
)

TASK_MIGRATION_COLUMNS: tuple[tuple[str, str], ...] = (
    ("handoff", "TEXT NOT NULL DEFAULT ''"),
    ("preview_url", "TEXT NOT NULL DEFAULT ''"),
    ("media_paths", "TEXT NOT NULL DEFAULT ''"),
    ("choices", "TEXT NOT NULL DEFAULT ''"),
    ("release_group", "TEXT NOT NULL DEFAULT ''"),
)

ACK_SPAM = frozenset({
    "ok",
    "okay",
    "k",
    "got it",
    "ack",
    "acknowledged",
    "on it",
    "roger",
    "will do",
    "thanks",
    "thank you",
    "ty",
    "thx",
})

META_CHECK_PROMPTS: tuple[str, ...] = (
    "Are we still doing the right work?",
    "Should we ship the merged release pile instead of stacking more PRs?",
    "Should we scale up/down or are we missing anything big?",
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS workstreams (
    name TEXT PRIMARY KEY,
    goal TEXT NOT NULL DEFAULT '',
    next_milestone TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'active',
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
    handoff TEXT NOT NULL DEFAULT '',
    preview_url TEXT NOT NULL DEFAULT '',
    media_paths TEXT NOT NULL DEFAULT '',
    choices TEXT NOT NULL DEFAULT '',
    release_group TEXT NOT NULL DEFAULT '',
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

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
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


def parse_utc(ts: str | None) -> dt.datetime | None:
    if not ts or not ts.strip():
        return None
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str, now: str | None = None) -> None:
    ts = now or utc_now()
    conn.execute(
        "INSERT INTO meta(key, value, updated_at) VALUES (?, ?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, value, ts),
    )


def parse_choices(raw: str) -> list[str]:
    if not raw:
        return []
    return [c.strip() for c in raw.split("|") if c.strip()]


def parse_media_paths(raw: str) -> list[str]:
    if not raw:
        return []
    return [p.strip() for p in raw.split(",") if p.strip()]


def validate_media_paths(raw: str, root: str) -> tuple[list[str], str | None]:
    """Validate that every comma-separated --media path exists as a file or non-empty artifact dir.

    Relative paths resolve cleanly against cwd first, then --root.
    Returns (resolved_paths, error_message).
    """
    paths = parse_media_paths(raw)
    if not paths:
        return ([], None)

    resolved: list[str] = []
    cwd = os.getcwd()
    for item in paths:
        if os.path.isabs(item):
            candidate = item
        else:
            cwd_cand = os.path.join(cwd, item)
            root_cand = os.path.join(root, item)
            candidate = cwd_cand if os.path.exists(cwd_cand) else root_cand
        abs_path = os.path.abspath(candidate)
        if os.path.isfile(abs_path):
            resolved.append(abs_path)
            continue
        if os.path.isdir(abs_path):
            has_artifact = False
            for _dirpath, _dirnames, filenames in os.walk(abs_path):
                if any(not fn.startswith(".") for fn in filenames):
                    has_artifact = True
                    break
            if not has_artifact:
                return (
                    [],
                    f"--media directory contains no image/artifact files: {item!r} "
                    "(preserve real-app screenshots on disk until independent review completes)",
                )
            resolved.append(abs_path)
            continue
        return (
            [],
            f"--media path does not exist: {item!r} "
            "(preserve real-app screenshots on disk until independent review completes)",
        )
    return (resolved, None)


def is_safe_http_url(url: str) -> bool:
    if not url or not url.strip():
        return False
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    return parsed.scheme.lower() in ("http", "https") and bool(parsed.netloc)


def is_ack_spam(message: str) -> bool:
    normalized = re.sub(r"[.!?,;:\s]+$", "", (message or "").strip().lower()).strip()
    return not normalized or normalized in ACK_SPAM


def clean_plain_title(raw: str) -> str:
    cleaned = re.sub(r"\b(?:T|D|R|REV|MV|QA|FIX|UX|LHF|G|V\d+|W|H)[-_]?\d+[a-z0-9-]*\b:?\s*", "", raw or "").strip()
    cleaned = re.sub(r"\s*\(?#\d+\)?", "", cleaned).strip()
    cleaned = re.sub(r"\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b", "", cleaned).strip()
    return re.sub(r"\s{2,}", " ", cleaned).strip() or (raw or "").strip()


def truncate_stage(stage: str, max_len: int = 60) -> str:
    clean = " ".join((stage or "").split())
    if len(clean) <= max_len:
        return clean
    cut = clean[: max_len - 1].rstrip()
    if " " in cut and len(cut) > max_len // 2:
        cut = cut.rsplit(" ", 1)[0].rstrip(" ,;:-")
    return cut + "…"


def natural_task_id_key(task_id: str) -> tuple[str, int, str]:
    m = re.match(r"^([A-Za-z]+)-(\d+)$", task_id.strip())
    if m:
        return (m.group(1).upper(), int(m.group(2)), task_id)
    return ("~", 0, task_id)


def group_release_trains(merged_tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    order: list[str] = []
    for t in merged_tasks:
        grp = (t.get("release_group") or t.get("workstream") or "default").strip()
        if grp not in groups:
            groups[grp] = []
            order.append(grp)
        groups[grp].append(t)

    trains: list[dict[str, Any]] = []
    for grp in order:
        items = groups[grp]
        sorted_ids = sorted((t["id"] for t in items), key=natural_task_id_key)
        latest_ver = next((t["verification"] for t in items if (t.get("verification") or "").strip()), "")
        next_gate = next((t["stage"] for t in items if (t.get("stage") or "").strip()), "deploy & verify live")
        trains.append({
            "group": grp,
            "workstream": items[0].get("workstream", grp),
            "release_group": items[0].get("release_group", ""),
            "count": len(items),
            "task_ids": sorted_ids,
            "titles": [t["title"] for t in items],
            "latest_verification": latest_ver,
            "next_gate": next_gate,
            "tasks": items,
        })
    return trains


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
    ws_cols = {r["name"] for r in conn.execute("PRAGMA table_info('workstreams')").fetchall()}
    for col_name, col_def in WORKSTREAM_MIGRATION_COLUMNS:
        if col_name not in ws_cols:
            conn.execute(f"ALTER TABLE workstreams ADD COLUMN {col_name} {col_def}")
    existing_cols = {r["name"] for r in conn.execute("PRAGMA table_info('tasks')").fetchall()}
    for col_name, col_def in TASK_MIGRATION_COLUMNS:
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE tasks ADD COLUMN {col_name} {col_def}")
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
    existing = conn.execute("SELECT name, status FROM workstreams WHERE name = ?", (name,)).fetchone()
    if not existing:
        conn.execute(
            "INSERT INTO workstreams(name, goal, next_milestone, status, created_at, updated_at) VALUES (?, ?, ?, 'active', ?, ?)",
            (name, goal, next_milestone, now, now),
        )
    elif goal or next_milestone or (existing["status"] or "active") != "active":
        conn.execute(
            "UPDATE workstreams SET goal = COALESCE(NULLIF(?, ''), goal), next_milestone = COALESCE(NULLIF(?, ''), next_milestone), status = 'active', updated_at = ? WHERE name = ?",
            (goal, next_milestone, now, name),
        )


def cleanup_task_ephemeral_notes(conn: sqlite3.Connection, task_id: str) -> int:
    """Delete throwaway/ephemeral sibling notes tied to a completed/canceled task, keeping durable topics."""
    placeholders = ",".join("?" for _ in DURABLE_NOTE_TOPICS)
    cur = conn.execute(
        f"DELETE FROM notes WHERE task_id = ? AND lower(trim(topic)) NOT IN ({placeholders})",
        (task_id, *sorted(DURABLE_NOTE_TOPICS)),
    )
    return cur.rowcount or 0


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
    open_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT id, workstream, title, status, stage, requires_deploy, deployed_at, release_group, verification "
            "FROM tasks WHERE status IN ('waiting','working','ready','merged','queued') "
            "ORDER BY CASE status WHEN 'waiting' THEN 1 WHEN 'working' THEN 2 WHEN 'ready' THEN 3 WHEN 'merged' THEN 4 ELSE 5 END, updated_at DESC"
        ).fetchall()
    ]
    done_rows = [
        dict(r)
        for r in conn.execute(
            "SELECT id, workstream, title, status, stage, requires_deploy, deployed_at, release_group, verification "
            "FROM tasks WHERE status = 'done' ORDER BY COALESCE(completed_at, updated_at) DESC LIMIT ?",
            (done_limit,),
        ).fetchall()
    ]

    distinct_ws = {r["workstream"] for r in open_rows if r["workstream"]}
    multi_ws = len(distinct_ws) > 1

    def format_individual(r: dict[str, Any]) -> dict[str, str]:
        ui_status, default_stage = stage_map[r["status"]]
        stage = (r["stage"] or "").strip()
        if r["status"] == "done":
            stage = "live" if r["requires_deploy"] else "complete"
        elif r["status"] == "merged":
            stage = stage if stage and "deploy" in stage.lower() else default_stage
        elif not stage or stage.lower() in ("queued", "working", "ready", "waiting"):
            stage = default_stage
        stage = truncate_stage(stage, 60)
        prefix = f"{r['workstream']}: " if (multi_ws and r["workstream"]) else ""
        clean_title = clean_plain_title(r["title"])
        return {"title": f"{prefix}{clean_title} — {stage}", "status": ui_status}

    items: list[dict[str, str]] = []
    # 1. waiting -> working -> ready as individual rows
    for st in ("waiting", "working", "ready"):
        for r in open_rows:
            if r["status"] == st:
                items.append(format_individual(r))

    # 2. merged: collapse 2+ items sharing (release_group or workstream) into one release-train row
    merged_rows = [r for r in open_rows if r["status"] == "merged"]
    for train in group_release_trains(merged_rows):
        if train["count"] >= 2:
            label = train["group"]
            prefix = f"{label}: " if (multi_ws or train["release_group"]) and label else ""
            items.append({
                "title": f"{prefix}{train['count']} merged changes — waiting to deploy",
                "status": "in_progress",
            })
        else:
            items.append(format_individual(train["tasks"][0]))

    # 3. queued -> done
    for r in open_rows:
        if r["status"] == "queued":
            items.append(format_individual(r))
    for r in done_rows:
        items.append(format_individual(r))

    return items[:12]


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
        meta = ws_meta.get(ws, {})
        done_n = sum(1 for t in wt if t["status"] == "done")
        merged_n = sum(1 for t in wt if t["status"] == "merged")
        active_n = sum(1 for t in wt if t["status"] in ("working", "ready", "waiting", "queued"))
        if (meta.get("status") or "active") == "archived" and active_n == 0 and merged_n == 0:
            continue
        if not wt and not (meta.get("goal") or meta.get("next_milestone")):
            continue
        live_str = "Yes" if (done_n == len(wt) and done_n > 0) else ("Merged, awaiting deploy" if merged_n and not active_n else "Not yet")
        lines.append(
            f"| {md_cell(ws)} | {md_cell(meta.get('goal', ''))} | {done_n}/{len(wt)} done"
            + (f", {merged_n} awaiting deploy" if merged_n else "")
            + f" | {live_str} | {md_cell(meta.get('next_milestone', ''))} |"
        )

    lines += ["", "## Waiting on You"]
    if by_status["waiting"]:
        lines += ["| ID | Workstream | Task | Stage | Notes |", "| :--- | :--- | :--- | :--- | :--- |"]
        for t in by_status["waiting"]:
            note_parts: list[str] = []
            if (t.get("details") or "").strip():
                note_parts.append(t["details"].strip())
            if (t.get("preview_url") or "").strip():
                note_parts.append(f"Preview: {t['preview_url'].strip()}")
            choices = parse_choices(t.get("choices", ""))
            if choices:
                note_parts.append(f"Options: {' / '.join(choices)}")
            notes_cell = " · ".join(note_parts)
            lines.append(f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {md_cell(t['stage'])} | {md_cell(notes_cell)} |")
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
        note_parts = [p for p in ((t.get("details") or "").strip(), f"Handoff: {t['handoff'].strip()}" if (t.get("handoff") or "").strip() else "") if p]
        lines.append(
            f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {md_cell(t['stage'])} "
            f"| {md_cell(t['owned_paths'])} | {md_cell(bp)} | {md_cell(own)} | {md_cell(' · '.join(note_parts))} |"
        )

    lines += [
        "",
        "## Ready for Review (Not Done Yet)",
        "| ID | Workstream | Task | PR | Tests & Real-Target Proof | Stage |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for t in by_status["ready"]:
        proof_parts = [p for p in ((t.get("verification") or "").strip(), f"Handoff: {t['handoff'].strip()}" if (t.get("handoff") or "").strip() else "") if p]
        lines.append(
            f"| {t['id']} | {md_cell(t['workstream'])} | {md_cell(t['title'])} | {md_cell(t['pr_url'] or t['branch'])} "
            f"| {md_cell(' · '.join(proof_parts))} | {md_cell(t['stage'])} |"
        )

    lines += [
        "",
        "## Merged (Awaiting Deploy — Not Done Yet)",
        "| ID | Workstream | Task | PR / Branch | Verification Proof | Next Gate |",
        "| :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    for train in group_release_trains(by_status["merged"]):
        if train["count"] >= 4:
            id_range = f"{train['task_ids'][0]}..{train['task_ids'][-1]} ({train['count']} items)"
            train_title = f"Release train: {train['group']} ({train['count']} merged items)"
            train_ref = f"{train['count']} items in coord.db"
            lines.append(
                f"| {md_cell(id_range)} | {md_cell(train['workstream'])} "
                f"| {md_cell(train_title)} "
                f"| {md_cell(train_ref)} "
                f"| {md_cell(train['latest_verification'])} "
                f"| {md_cell(train['next_gate'])} |"
            )
        else:
            for t in train["tasks"]:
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


def serialize_trains(trains: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "group": tr["group"],
            "workstream": tr["workstream"],
            "count": tr["count"],
            "task_ids": tr["task_ids"],
            "titles": tr["titles"],
            "latest_verification": tr["latest_verification"],
            "next_gate": tr["next_gate"],
        }
        for tr in trains
    ]


def build_inbox_data(conn: sqlite3.Connection, title: str = "") -> dict[str, Any]:
    tasks = [dict(r) for r in conn.execute("SELECT * FROM tasks ORDER BY updated_at DESC, id ASC").fetchall()]
    ws_rows = [dict(r) for r in conn.execute("SELECT * FROM workstreams ORDER BY updated_at DESC").fetchall()]

    # Keep waiting before ready, newest updated_at first within each group (tasks already ordered updated_at DESC)
    waiting_rows = [t for t in tasks if t["status"] == "waiting"]
    ready_rows = [t for t in tasks if t["status"] == "ready"]
    decisions: list[dict[str, Any]] = []
    for t in waiting_rows + ready_rows:
        choices = parse_choices(t.get("choices", ""))
        if not choices and t["status"] == "ready":
            choices = ["Approve", "Revise", "Park"]
        decisions.append({
            "id": t["id"],
            "workstream": t["workstream"],
            "title": t["title"],
            "status": t["status"],
            "stage": t["stage"],
            "details": t["details"],
            "handoff": t.get("handoff", ""),
            "preview_url": t.get("preview_url", ""),
            "media_paths": parse_media_paths(t.get("media_paths", "")),
            "choices": choices,
            "pr_url": t.get("pr_url", ""),
        })

    merged_rows = [t for t in tasks if t["status"] == "merged"]
    trains = serialize_trains(group_release_trains(merged_rows))

    ws_names = [w["name"] for w in ws_rows]
    for t in tasks:
        if t["workstream"] not in ws_names:
            ws_names.append(t["workstream"])
    ws_meta = {w["name"]: w for w in ws_rows}

    active_workstreams: list[dict[str, Any]] = []
    for ws in ws_names:
        wt = [t for t in tasks if t["workstream"] == ws and t["status"] != "canceled"]
        if not wt:
            continue
        done_n = sum(1 for t in wt if t["status"] == "done")
        working_n = sum(1 for t in wt if t["status"] == "working")
        merged_n = sum(1 for t in wt if t["status"] == "merged")
        waiting_n = sum(1 for t in wt if t["status"] == "waiting")
        ready_n = sum(1 for t in wt if t["status"] == "ready")
        total_n = len(wt)
        meta = ws_meta.get(ws, {})
        active_workstreams.append({
            "name": ws,
            "goal": meta.get("goal", ""),
            "done": done_n,
            "total": total_n,
            "working": working_n,
            "merged": merged_n,
            "waiting": waiting_n,
            "ready": ready_n,
            "next_milestone": meta.get("next_milestone", ""),
            "percent": int(round((done_n / total_n) * 100)) if total_n else 0,
        })

    return {
        "title": title or "Project Decision & Progress Inbox",
        "generated_at": utc_now(),
        "decisions": decisions,
        "release_trains": trains,
        "active_workstreams": active_workstreams,
    }


def render_inbox_text(data: dict[str, Any]) -> str:
    lines: list[str] = [f"# {data['title']}", ""]
    decisions = data["decisions"]
    lines.append(f"## Needs Your Tap ({len(decisions)})")
    if not decisions:
        lines.append("Nothing waiting on you right now.")
    else:
        for d in decisions:
            headline = clean_plain_title(d["title"])
            ws_prefix = f"[{d['workstream']}] " if d["workstream"] else ""
            lines.append(f"- **{ws_prefix}{headline}** ({d['stage'] or d['status']})")
            if d["details"]:
                lines.append(f"  {d['details']}")
            if d["handoff"]:
                lines.append(f"  Handoff: {d['handoff']}")
            if is_safe_http_url(d["preview_url"]):
                lines.append(f"  Preview: {d['preview_url']}")
            if d["media_paths"]:
                lines.append(f"  Media: {', '.join(d['media_paths'])}")
            if d["choices"]:
                lines.append(f"  **Options:** {' / '.join(d['choices'])}")

    trains = data["release_trains"]
    if trains:
        lines += ["", f"## Release Trains Awaiting Deploy ({sum(t['count'] for t in trains)} merged)"]
        for tr in trains:
            lines.append(f"- **{tr['group']}**: {tr['count']} merged — {tr['next_gate']}")

    workstreams = data["active_workstreams"]
    if workstreams:
        lines += ["", "## Workstream Progress"]
        for ws in workstreams:
            extra = []
            if ws["working"]:
                extra.append(f"{ws['working']} active")
            if ws["merged"]:
                extra.append(f"{ws['merged']} awaiting deploy")
            if ws["waiting"] + ws["ready"]:
                extra.append(f"{ws['waiting'] + ws['ready']} waiting on you")
            tail = f" ({', '.join(extra)})" if extra else ""
            lines.append(f"- **{ws['name']}**: {ws['done']}/{ws['total']} done ({ws['percent']}%){tail}")
    return "\n".join(lines)


def render_inbox_html(data: dict[str, Any]) -> str:
    e = lambda v: html.escape(str(v or ""), quote=True)
    title_html = e(data["title"])
    gen_html = e(data["generated_at"])

    decision_cards: list[str] = []
    for d in data["decisions"]:
        headline = e(clean_plain_title(d["title"]))
        ws = e(d["workstream"])
        badge_cls = "badge-wait" if d["status"] == "waiting" else "badge-ready"
        badge_txt = "Waiting on You" if d["status"] == "waiting" else "Ready for Review"
        stage_html = f'<span class="stage">{e(d["stage"])}</span>' if d["stage"] else ""
        details_html = f'<p class="detail">{e(d["details"])}</p>' if d["details"] else ""
        handoff_html = f'<p class="handoff"><strong>Handoff:</strong> {e(d["handoff"])}</p>' if d["handoff"] else ""

        preview_html = ""
        if is_safe_http_url(d["preview_url"]):
            safe_url = e(d["preview_url"].strip())
            preview_html = f'<a class="preview-btn" href="{safe_url}" target="_blank" rel="noopener noreferrer">Open Preview ↗</a>'

        media_tags: list[str] = []
        for mp in d["media_paths"]:
            if not mp or "://" in mp:
                continue
            if os.path.isfile(mp):
                abs_mp = os.path.abspath(mp)
                media_tags.append(f'<img class="media-img" src="{e(abs_mp)}" alt="{headline}" loading="lazy">')
        media_html = f'<div class="media-grid">{"".join(media_tags)}</div>' if media_tags else ""

        chips_html = ""
        if d["choices"]:
            chips = "".join(f'<span class="chip">{e(c)}</span>' for c in d["choices"])
            chips_html = f'<div class="chips"><span class="chips-label">Reply:</span>{chips}</div>'

        decision_cards.append(
            f'<article class="card decision-card">'
            f'<div class="card-top"><span class="ws-tag">{ws}</span><span class="badge {badge_cls}">{badge_txt}</span>{stage_html}</div>'
            f'<h3>{headline}</h3>'
            f'{details_html}{handoff_html}{media_html}'
            f'<div class="card-actions">{preview_html}{chips_html}</div>'
            f'</article>'
        )

    decisions_section = (
        "".join(decision_cards)
        if decision_cards
        else '<div class="empty">Nothing waiting on your decision right now.</div>'
    )

    train_cards: list[str] = []
    for tr in data["release_trains"]:
        sample_titles = [clean_plain_title(t) for t in tr["titles"][:4]]
        more = tr["count"] - len(sample_titles)
        bullets = "".join(f"<li>{e(st)}</li>" for st in sample_titles)
        if more > 0:
            bullets += f'<li class="muted">+ {more} more merged items</li>'
        ver_html = f'<p class="meta-line"><strong>Latest verification:</strong> {e(tr["latest_verification"])}</p>' if tr["latest_verification"] else ""
        train_cards.append(
            f'<article class="card train-card">'
            f'<div class="card-top"><span class="ws-tag">{e(tr["group"])}</span><span class="badge badge-train">{tr["count"]} merged</span></div>'
            f'<p class="meta-line"><strong>Next gate:</strong> {e(tr["next_gate"])}</p>'
            f'{ver_html}'
            f'<ul class="train-list">{bullets}</ul>'
            f'</article>'
        )
    trains_section = (
        "".join(train_cards)
        if train_cards
        else '<div class="empty">No merged release trains awaiting deploy.</div>'
    )

    ws_cards: list[str] = []
    for ws in data["active_workstreams"]:
        pct = max(0, min(100, int(ws["percent"])))
        goal_html = f'<p class="detail">{e(ws["goal"])}</p>' if ws["goal"] else ""
        next_html = f'<p class="meta-line"><strong>Next milestone:</strong> {e(ws["next_milestone"])}</p>' if ws["next_milestone"] else ""
        ws_cards.append(
            f'<article class="card ws-card">'
            f'<div class="card-top"><span class="ws-name">{e(ws["name"])}</span><span class="ws-stat">{ws["done"]}/{ws["total"]} done ({pct}%)</span></div>'
            f'<div class="progress-bar"><div class="progress-fill" style="width:{pct}%"></div></div>'
            f'<div class="ws-pills">'
            f'<span class="pill">Active: {ws["working"]}</span>'
            f'<span class="pill">Awaiting deploy: {ws["merged"]}</span>'
            f'<span class="pill">Needs tap: {ws["waiting"] + ws["ready"]}</span>'
            f'</div>'
            f'{goal_html}{next_html}'
            f'</article>'
        )
    ws_section = "".join(ws_cards) if ws_cards else '<div class="empty">No workstreams recorded yet.</div>'

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title_html}</title>
<style>
  :root {{
    --bg: #0f1115; --surface: #171a21; --border: #262b36;
    --text: #eef1f6; --muted: #98a2b3; --accent: #5b8cff;
    --warn: #f59e0b; --ok: #22c55e; --train: #a855f7;
  }}
  @media (prefers-color-scheme: light) {{
    :root {{
      --bg: #f6f7fb; --surface: #ffffff; --border: #e2e6ef;
      --text: #111827; --muted: #667085; --accent: #2563eb;
      --warn: #d97706; --ok: #16a34a; --train: #7c3aed;
    }}
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: var(--bg); color: var(--text); line-height: 1.45; }}
  .wrap {{ max-width: 960px; margin: 0 auto; padding: 24px 16px 48px; }}
  header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: baseline; gap: 8px; border-bottom: 1px solid var(--border); padding-bottom: 14px; margin-bottom: 24px; }}
  h1 {{ margin: 0; font-size: 1.5rem; letter-spacing: -0.02em; }}
  .ts {{ color: var(--muted); font-size: 0.85rem; }}
  h2 {{ font-size: 1.05rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--muted); margin: 28px 0 12px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr)); gap: 14px; }}
  .stack {{ display: flex; flex-direction: column; gap: 14px; }}
  .card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 16px; }}
  .card-top {{ display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 8px; }}
  .ws-tag {{ font-size: 0.78rem; font-weight: 600; color: var(--accent); background: rgba(91,140,255,0.12); padding: 2px 8px; border-radius: 999px; }}
  .badge {{ font-size: 0.75rem; font-weight: 600; padding: 2px 8px; border-radius: 999px; }}
  .badge-wait {{ background: rgba(245,158,11,0.16); color: var(--warn); }}
  .badge-ready {{ background: rgba(34,197,94,0.16); color: var(--ok); }}
  .badge-train {{ background: rgba(168,85,247,0.16); color: var(--train); }}
  .stage {{ font-size: 0.8rem; color: var(--muted); }}
  h3 {{ margin: 0 0 6px; font-size: 1.05rem; }}
  .detail, .handoff, .meta-line {{ margin: 6px 0; font-size: 0.92rem; color: var(--text); }}
  .handoff {{ color: var(--muted); }}
  .media-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; margin: 10px 0; }}
  .media-img {{ width: 100%; height: auto; border-radius: 8px; border: 1px solid var(--border); display: block; }}
  .card-actions {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px; margin-top: 12px; }}
  .preview-btn {{ display: inline-block; background: var(--accent); color: #fff; text-decoration: none; font-size: 0.85rem; font-weight: 600; padding: 6px 12px; border-radius: 8px; }}
  .chips {{ display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }}
  .chips-label {{ font-size: 0.8rem; color: var(--muted); margin-right: 2px; }}
  .chip {{ font-size: 0.82rem; font-weight: 600; border: 1px solid var(--border); padding: 4px 10px; border-radius: 999px; background: var(--bg); }}
  .train-list {{ margin: 8px 0 0 18px; padding: 0; font-size: 0.9rem; }}
  .train-list li {{ margin: 3px 0; }}
  .muted {{ color: var(--muted); }}
  .ws-name {{ font-weight: 700; font-size: 1rem; }}
  .ws-stat {{ margin-left: auto; font-size: 0.85rem; color: var(--muted); }}
  .progress-bar {{ height: 8px; background: var(--border); border-radius: 999px; overflow: hidden; margin: 8px 0 10px; }}
  .progress-fill {{ height: 100%; background: var(--ok); border-radius: 999px; }}
  .ws-pills {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }}
  .pill {{ font-size: 0.78rem; color: var(--muted); border: 1px solid var(--border); border-radius: 6px; padding: 2px 7px; }}
  .empty {{ padding: 14px; border: 1px dashed var(--border); border-radius: 10px; color: var(--muted); font-size: 0.9rem; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>{title_html}</h1>
    <span class="ts">Updated {gen_html}</span>
  </header>
  <section>
    <h2>Decision Inbox ({len(data["decisions"])})</h2>
    <div class="stack">{decisions_section}</div>
  </section>
  <section>
    <h2>Release Trains Awaiting Deploy ({sum(t["count"] for t in data["release_trains"])})</h2>
    <div class="grid">{trains_section}</div>
  </section>
  <section>
    <h2>Active Workstreams ({len(data["active_workstreams"])})</h2>
    <div class="grid">{ws_section}</div>
  </section>
</div>
</body>
</html>
"""


def evaluate_looper(
    conn: sqlite3.Connection,
    tasks: list[dict[str, Any]],
    now_dt: dt.datetime | None = None,
    looper_threshold: int = 2,
) -> tuple[list[dict[str, Any]], int, bool]:
    ref_dt = now_dt or dt.datetime.now(dt.timezone.utc)
    last_looper_at = get_meta(conn, "last_looper_at")
    if last_looper_at:
        friction_notes = [
            dict(r)
            for r in conn.execute(
                "SELECT id, author, task_id, message, created_at FROM notes WHERE topic = 'friction' AND created_at > ? ORDER BY id DESC",
                (last_looper_at,),
            ).fetchall()
        ]
    else:
        friction_notes = [
            dict(r)
            for r in conn.execute(
                "SELECT id, author, task_id, message, created_at FROM notes WHERE topic = 'friction' ORDER BY id DESC"
            ).fetchall()
        ]

    stuck_signals: list[dict[str, Any]] = []
    total_merged = 0
    for t in tasks:
        if t.get("status") == "merged":
            total_merged += 1
        elif t.get("status") == "working":
            upd_dt = parse_utc(t.get("updated_at"))
            if upd_dt and (ref_dt - upd_dt).total_seconds() > 7200:
                age_min = int(max(0.0, (ref_dt - upd_dt).total_seconds() // 60))
                stuck_signals.append({
                    "kind": "stuck_working",
                    "task_id": t["id"],
                    "workstream": t["workstream"],
                    "message": f"{t['id']} ({t['title']}) stuck in working for {age_min}m",
                    "age_minutes": age_min,
                })

    friction_signals: list[dict[str, Any]] = [
        {
            "kind": "friction_note",
            "note_id": n["id"],
            "author": n["author"],
            "task_id": n["task_id"],
            "message": n["message"],
            "created_at": n["created_at"],
        }
        for n in friction_notes
    ] + stuck_signals

    looper_recommended = bool(len(friction_signals) >= looper_threshold or total_merged >= 6)
    return friction_signals, len(friction_notes), looper_recommended


def compute_brief_budget(t3_dir: str) -> dict[str, Any]:
    inst_path = os.path.join(t3_dir, "instructions.md")
    mem_path = os.path.join(t3_dir, "memory.md")
    try:
        instructions_bytes = os.path.getsize(inst_path) if os.path.isfile(inst_path) else 0
    except OSError:
        instructions_bytes = 0
    try:
        memory_bytes = os.path.getsize(mem_path) if os.path.isfile(mem_path) else 0
    except OSError:
        memory_bytes = 0
    combined_bytes = instructions_bytes + memory_bytes
    est_tokens = round(combined_bytes / 4)
    if combined_bytes <= BRIEF_BUDGET_OK_BYTES:
        status = "ok"
    elif combined_bytes <= BRIEF_BUDGET_WARN_BYTES:
        status = "warn"
    else:
        status = "bloat"
    return {
        "instructions_bytes": instructions_bytes,
        "memory_bytes": memory_bytes,
        "combined_bytes": combined_bytes,
        "est_tokens": est_tokens,
        "status": status,
    }


def brief_budget_recommendation(budget: dict[str, Any]) -> str:
    status = budget["status"]
    if status == "bloat":
        return (
            "Standing brief exceeds 16 KiB (bloat): prune resolved items from .t3-project/memory.md "
            "into .t3-project/archive.md and tighten .t3-project/instructions.md so every worker prompt stays lean."
        )
    if status == "warn":
        return (
            "Standing brief exceeds 10 KiB (warn): prune stale entries from .t3-project/memory.md "
            "and archive resolved history to .t3-project/archive.md."
        )
    return "Standing brief is within the 10 KiB budget."


def _find_prunable_items(
    conn: sqlite3.Connection,
    keep_hours: float = 24.0,
    keep_announce: int = 5,
    now_dt: dt.datetime | None = None,
) -> dict[str, Any]:
    ref_dt = now_dt or dt.datetime.now(dt.timezone.utc)
    cutoff_dt = ref_dt - dt.timedelta(hours=max(0.0, keep_hours))
    cutoff_iso = cutoff_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    open_ws = {
        r["workstream"]
        for r in conn.execute(
            "SELECT DISTINCT workstream FROM tasks WHERE status IN ('waiting','working','ready','merged','queued')"
        ).fetchall()
    }
    idle_workstreams = [
        dict(r)
        for r in conn.execute(
            "SELECT name, goal, next_milestone, updated_at FROM workstreams WHERE status != 'archived' ORDER BY name"
        ).fetchall()
        if r["name"] not in open_ws
    ]

    active_task_ids = {
        r["id"]
        for r in conn.execute(
            "SELECT id FROM tasks WHERE status IN ('waiting','working','ready','merged','queued')"
        ).fetchall()
    }
    ephemeral_notes: list[dict[str, Any]] = []
    for r in conn.execute("SELECT id, author, task_id, topic, message, created_at FROM notes ORDER BY id ASC").fetchall():
        topic = (r["topic"] or "").strip().lower()
        if topic in DURABLE_NOTE_TOPICS:
            continue
        tid = (r["task_id"] or "").strip()
        if tid:
            if tid not in active_task_ids:
                ephemeral_notes.append(dict(r))
        else:
            if keep_hours <= 0 or (r["created_at"] or "") <= cutoff_iso:
                ephemeral_notes.append(dict(r))

    all_ann = [dict(r) for r in conn.execute("SELECT id, author, scope, message, created_at FROM announce ORDER BY id DESC").fetchall()]
    stale_announces = all_ann[max(0, keep_announce):]

    expired_locks = conn.execute("SELECT COUNT(*) FROM locks WHERE expires_at <= ?", (utc_now(),)).fetchone()[0]
    return {
        "idle_workstreams": idle_workstreams,
        "ephemeral_notes": ephemeral_notes,
        "stale_announces": stale_announces,
        "expired_locks": expired_locks,
    }


def evaluate_hygiene(
    conn: sqlite3.Connection,
    t3_dir: str,
    budget: dict[str, Any] | None = None,
    now_dt: dt.datetime | None = None,
) -> dict[str, Any]:
    b = budget or compute_brief_budget(t3_dir)
    last_hygiene = get_meta(conn, "last_hygiene_at")
    if last_hygiene:
        landed_since = conn.execute("SELECT COUNT(*) FROM landed WHERE created_at > ?", (last_hygiene,)).fetchone()[0]
    else:
        landed_since = conn.execute("SELECT COUNT(*) FROM landed").fetchone()[0]
    prunable = _find_prunable_items(conn, keep_hours=24.0, keep_announce=5, now_dt=now_dt)
    reasons: list[str] = []
    if b["status"] in ("warn", "bloat"):
        reasons.append(f"standing brief {b['combined_bytes']}B > 10 KiB ({b['status']})")
    if landed_since >= 15:
        reasons.append(f"{landed_since} landings since last hygiene pass")
    if len(prunable["ephemeral_notes"]) >= 25:
        reasons.append(f"{len(prunable['ephemeral_notes'])} prunable ephemeral notes")
    if len(prunable["idle_workstreams"]) >= 5:
        reasons.append(f"{len(prunable['idle_workstreams'])} idle workstreams")
    return {
        "hygiene_recommended": bool(reasons),
        "hygiene_reasons": reasons,
        "last_hygiene_at": last_hygiene,
        "landed_since_hygiene": landed_since,
        "prunable_ephemeral_notes": len(prunable["ephemeral_notes"]),
        "idle_workstreams": len(prunable["idle_workstreams"]),
        "stale_announces": len(prunable["stale_announces"]),
    }


def prune_coord_db(
    conn: sqlite3.Connection,
    t3_dir: str,
    keep_hours: float = 24.0,
    keep_announce: int = 5,
    dry_run: bool = False,
    write_archive: bool = True,
) -> dict[str, Any]:
    prunable = _find_prunable_items(conn, keep_hours=keep_hours, keep_announce=keep_announce)
    idle_ws = prunable["idle_workstreams"]
    eph_notes = prunable["ephemeral_notes"]
    stale_ann = prunable["stale_announces"]
    expired_locks = prunable["expired_locks"]

    summary = {
        "dry_run": dry_run,
        "archived_workstreams": [w["name"] for w in idle_ws],
        "pruned_ephemeral_notes": len(eph_notes),
        "pruned_announcements": len(stale_ann),
        "purged_expired_locks": expired_locks,
        "archive_path": "",
    }
    if dry_run:
        return summary

    archive_path = os.path.join(t3_dir, "archive.md")
    if write_archive and (idle_ws or eph_notes or stale_ann):
        now = utc_now()
        sec: list[str] = [f"\n## Coord Prune Snapshot ({now})"]
        if idle_ws:
            sec.append("### Archived Idle Workstreams")
            for w in idle_ws:
                g = f" — {w['goal']}" if (w.get("goal") or "").strip() else ""
                sec.append(f"- **{w['name']}**{g}")
        if stale_ann:
            sec.append(f"### Archived Announcements ({len(stale_ann)})")
            for a in stale_ann:
                sec.append(f"- [#{a['id']} {a['scope']} {a['created_at']}] {a['message']}")
        if eph_notes:
            sec.append(f"### Pruned Ephemeral Notes ({len(eph_notes)})")
            for n in eph_notes:
                tid = f" task={n['task_id']}" if n.get("task_id") else ""
                sec.append(f"- [#{n['id']} {n['author']}/{n['topic']}{tid} {n['created_at']}] {n['message']}")
        with open(archive_path, "a", encoding="utf-8") as af:
            af.write("\n".join(sec) + "\n")
        summary["archive_path"] = archive_path

    now = utc_now()
    conn.execute("BEGIN IMMEDIATE")
    if idle_ws:
        conn.executemany(
            "UPDATE workstreams SET status = 'archived', updated_at = ? WHERE name = ?",
            [(now, w["name"]) for w in idle_ws],
        )
    if eph_notes:
        conn.executemany("DELETE FROM notes WHERE id = ?", [(n["id"],) for n in eph_notes])
    if stale_ann:
        conn.executemany("DELETE FROM announce WHERE id = ?", [(a["id"],) for a in stale_ann])
    purge_expired_locks(conn)
    conn.execute("COMMIT")
    return summary


def build_digest_data(
    conn: sqlite3.Connection,
    meta_hours: float = 2.0,
    looper_threshold: int = 2,
    t3_dir: str = "",
) -> dict[str, Any]:
    now_str = utc_now()
    now_dt = parse_utc(now_str) or dt.datetime.now(dt.timezone.utc)
    last_digest_at = get_meta(conn, "last_digest_at")
    last_meta_at = get_meta(conn, "last_meta_check_at")

    tasks = [dict(r) for r in conn.execute("SELECT * FROM tasks ORDER BY updated_at DESC, id ASC").fetchall()]
    active_working: list[dict[str, Any]] = []
    for t in tasks:
        if t["status"] == "working":
            upd_dt = parse_utc(t["updated_at"])
            age_min = int(max(0.0, (now_dt - upd_dt).total_seconds() // 60)) if upd_dt else 0
            active_working.append({
                "id": t["id"],
                "workstream": t["workstream"],
                "title": t["title"],
                "stage": t["stage"],
                "owner": t["owner"],
                "updated_at": t["updated_at"],
                "age_minutes": age_min,
            })

    if last_digest_at:
        moved_tasks = [t for t in tasks if t["updated_at"] > last_digest_at]
        landed_since = [
            dict(r)
            for r in conn.execute(
                "SELECT task_id, author, verification, created_at FROM landed WHERE created_at > ? ORDER BY id DESC",
                (last_digest_at,),
            ).fetchall()
        ]
        notes_since_count = conn.execute(
            "SELECT COUNT(*) FROM notes WHERE created_at > ?",
            (last_digest_at,),
        ).fetchone()[0]
        has_changes = bool(moved_tasks or landed_since or notes_since_count > 0)
    else:
        moved_tasks = [t for t in tasks if t["status"] != "queued"]
        landed_since = [
            dict(r)
            for r in conn.execute(
                "SELECT task_id, author, verification, created_at FROM landed ORDER BY id DESC LIMIT 20"
            ).fetchall()
        ]
        has_changes = any(t["status"] in OPEN_STATUSES for t in tasks)

    is_active = bool(active_working or has_changes)

    moved_by_ws: dict[str, list[dict[str, Any]]] = {}
    seen_ids: set[str] = set()
    for t in moved_tasks:
        seen_ids.add(t["id"])
        moved_by_ws.setdefault(t["workstream"], []).append({
            "id": t["id"],
            "title": t["title"],
            "status": t["status"],
            "stage": t["stage"],
            "updated_at": t["updated_at"],
        })
    task_map = {t["id"]: t for t in tasks}
    for ln in landed_since:
        tid = ln["task_id"]
        if tid in seen_ids:
            continue
        t = task_map.get(tid)
        ws = t["workstream"] if t else "general"
        moved_by_ws.setdefault(ws, []).append({
            "id": tid,
            "title": t["title"] if t else tid,
            "status": t["status"] if t else "landed",
            "stage": t["stage"] if t else "landed",
            "updated_at": ln["created_at"],
        })

    merged_rows = [t for t in tasks if t["status"] == "merged"]
    trains = serialize_trains(group_release_trains(merged_rows))

    decision_rows = [t for t in tasks if t["status"] in ("waiting", "ready")]
    needs_tap = {
        "count": len(decision_rows),
        "items": [
            {
                "id": t["id"],
                "workstream": t["workstream"],
                "title": clean_plain_title(t["title"]),
                "status": t["status"],
                "choices": parse_choices(t.get("choices", "")) or (["Approve", "Revise", "Park"] if t["status"] == "ready" else []),
                "preview_url": t.get("preview_url", ""),
            }
            for t in decision_rows
        ],
    }

    last_meta_dt = parse_utc(last_meta_at)
    meta_elapsed_hours = ((now_dt - last_meta_dt).total_seconds() / 3600.0) if last_meta_dt else None
    meta_check_due = bool(is_active and (last_meta_dt is None or (meta_elapsed_hours is not None and meta_elapsed_hours >= meta_hours)))

    friction_signals, _, looper_recommended = evaluate_looper(
        conn,
        tasks,
        now_dt=now_dt,
        looper_threshold=looper_threshold,
    )

    brief_budget = compute_brief_budget(t3_dir) if t3_dir else compute_brief_budget(".")
    hygiene = evaluate_hygiene(conn, t3_dir or ".", budget=brief_budget, now_dt=now_dt)
    return {
        "emit": True,
        "is_active": is_active,
        "generated_at": now_str,
        "last_digest_at": last_digest_at,
        "moved": moved_by_ws,
        "active_working": active_working,
        "release_trains": trains,
        "needs_tap": needs_tap,
        "meta_check_due": meta_check_due,
        "meta_prompts": list(META_CHECK_PROMPTS) if meta_check_due else [],
        "friction_signals": friction_signals,
        "looper_recommended": looper_recommended,
        "brief_budget": brief_budget,
        "hygiene_recommended": hygiene["hygiene_recommended"],
        "hygiene_reasons": hygiene["hygiene_reasons"],
    }


def render_digest_text(data: dict[str, Any]) -> str:
    lines: list[str] = ["=== Activity Digest ==="]

    lines.append("Moved:")
    if data["moved"]:
        for ws, items in data["moved"].items():
            lines.append(f"  [{ws}]")
            for it in items:
                lines.append(f"    - {clean_plain_title(it['title'])} -> {it['status']} ({it['stage']})")
    else:
        lines.append("  Nothing moved since the last update.")
    if data["active_working"]:
        lines.append("  Currently active:")
        for w in data["active_working"]:
            lines.append(f"    - [{w['workstream']}] {clean_plain_title(w['title'])} — {w['stage']} ({w['age_minutes']}m)")
    if data["release_trains"]:
        lines.append("  Release trains awaiting deploy:")
        for tr in data["release_trains"]:
            lines.append(f"    - {tr['group']}: {tr['count']} merged ({tr['next_gate']})")

    lines.append("#1 Slowdown & Fix:")
    has_slowdown = False
    if data["looper_recommended"]:
        has_slowdown = True
        lines.append(
            f"  - Automated Looper recommended ({len(data['friction_signals'])} friction signals, "
            f"{sum(tr['count'] for tr in data['release_trains'])} merged awaiting deploy)"
        )
    if data["friction_signals"]:
        has_slowdown = True
        for sig in data["friction_signals"][:5]:
            lines.append(f"  - {sig['message']}")
    if not has_slowdown:
        lines.append("  None right now.")
    if data.get("hygiene_recommended"):
        lines.append("  - Project Hygiene pass recommended: " + "; ".join(data.get("hygiene_reasons") or []))
    if data["meta_check_due"]:
        lines.append("  2h Meta Check:")
        for pr in data["meta_prompts"]:
            lines.append(f"    - {pr}")

    nt = data["needs_tap"]
    lines.append(f"Needs your tap ({nt['count']}):" if nt["count"] else "Needs your tap:")
    if nt["count"]:
        for it in nt["items"]:
            opts = f" [Options: {' / '.join(it['choices'])}]" if it["choices"] else ""
            lines.append(f"  - [{it['workstream']}] {it['title']}{opts}")
    else:
        lines.append("  Nothing waiting on you.")
    return "\n".join(lines)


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
    add_p.add_argument("--handoff", default="", help="Concise quiet-work handoff for next agent/reviewer/human")
    add_p.add_argument("--preview-url", default="", help="Shareable visual preview / prototype / artifact URL")
    add_p.add_argument("--media", default="", help="Comma-separated local image/screenshot file paths")
    add_p.add_argument("--choices", default="", help="Pipe-separated quick-reply choices (e.g. Approve|Revise|Park)")
    add_p.add_argument("--release-group", default="", help="Optional release-train group label (defaults to workstream)")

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
    up_p.add_argument("--handoff")
    up_p.add_argument("--preview-url")
    up_p.add_argument("--media")
    up_p.add_argument("--choices")
    up_p.add_argument("--release-group")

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
    la_p.add_argument("--handoff", default="")
    la_p.add_argument("--preview-url", default="")
    la_p.add_argument("--media", default="")
    la_p.add_argument("--choices", default="")

    sub.add_parser("unblocked", help="List queued tasks whose dependencies are all finished")

    an_p = sub.add_parser("announce", help="Broadcast a global/pool announcement to workers")
    an_p.add_argument("--message", required=True)
    an_p.add_argument("--scope", default="all")
    an_p.add_argument("--author", default="coordinator")

    no_p = sub.add_parser("note", help="Append a discovery/pitfall/seam/friction note to the shared blackboard")
    no_p.add_argument("--author", required=True)
    no_p.add_argument("--message", required=True)
    no_p.add_argument("--task", default="")
    no_p.add_argument("--topic", default="general", help="Topic tag (pitfall, contract, reuse, friction, general)")

    cx_p = sub.add_parser("context", help="Worker read: recent announcements, sibling notes, locks, handoffs, and landed work")
    cx_p.add_argument("--since-id", type=int, default=0)
    cx_p.add_argument("--limit", type=int, default=15)
    cx_p.add_argument("--pool", default="")
    cx_p.add_argument("--json", dest="cmd_json", action="store_true")

    in_p = sub.add_parser("inbox", help="Decision & Progress Inbox (plain text, JSON, or self-contained visual HTML)")
    in_p.add_argument("--html", dest="html_path", default="", help="Write responsive self-contained HTML inbox to path")
    in_p.add_argument("--title", default="", help="Optional project title for the inbox")
    in_p.add_argument("--json", dest="cmd_json", action="store_true")

    dg_p = sub.add_parser("digest", help="Activity-gated periodic digest with 2h meta check and Looper bottleneck signals")
    dg_p.add_argument("--only-if-active", action="store_true", help="Exit quietly without spam when idle")
    dg_p.add_argument("--meta-hours", type=float, default=2.0, help="Hours between 2h meta checks (default: 2.0)")
    dg_p.add_argument("--looper-threshold", type=int, default=2, help="Friction signal count triggering Looper (default: 2)")
    dg_p.add_argument("--mark-sent", action="store_true", help="Record last_digest_at in meta")
    dg_p.add_argument("--mark-meta", action="store_true", help="Record last_meta_check_at in meta")
    dg_p.add_argument("--mark-looper", action="store_true", help="Record last_looper_at in meta")
    dg_p.add_argument("--mark-hygiene", action="store_true", help="Record last_hygiene_at in meta")
    dg_p.add_argument("--json", dest="cmd_json", action="store_true")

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

    hl_p = sub.add_parser("health", help="Report standing brief budget (instructions.md + memory.md) and hygiene recommendations")
    hl_p.add_argument("--json", dest="cmd_json", action="store_true")

    pr_p = sub.add_parser("prune", help="Archive idle workstreams, prune completed/old ephemeral notes & stale announcements")
    pr_p.add_argument("--dry-run", action="store_true", help="Preview what would be pruned without modifying coord.db")
    pr_p.add_argument("--keep-hours", type=float, default=24.0, help="Keep unlinked ephemeral notes newer than N hours (default: 24)")
    pr_p.add_argument("--keep-announce", type=int, default=5, help="Keep latest N announcements (default: 5)")
    pr_p.add_argument("--no-archive", action="store_true", help="Do not append pruned summary to .t3-project/archive.md")
    pr_p.add_argument("--json", dest="cmd_json", action="store_true")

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
                        verification, deployed_at, cancel_reason, handoff, preview_url,
                        media_paths, choices, release_group, created_at, updated_at, completed_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        tid, args.workstream, args.title, args.details, args.status, stage, args.kind,
                        args.pool, args.owner, args.paths, args.branch, args.pr, args.thread,
                        args.blocked_by, 1 if args.requires_deploy else 0, args.verification,
                        deployed_at, args.cancel_reason, args.handoff, args.preview_url,
                        args.media, args.choices, args.release_group, now, now, completed_at,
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
                ("cancel_reason", "cancel_reason"), ("handoff", "handoff"), ("preview_url", "preview_url"),
                ("media", "media_paths"), ("choices", "choices"), ("release_group", "release_group"),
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
                cleanup_task_ephemeral_notes(conn, args.id)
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
            resolved_media, media_err = validate_media_paths(args.media, root)
            if media_err:
                sys.stderr.write(f"ERROR: {media_err}\n")
                return 2
            media_str = ",".join(resolved_media)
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
                       handoff=COALESCE(NULLIF(?,''), handoff), preview_url=COALESCE(NULLIF(?,''), preview_url),
                       media_paths=COALESCE(NULLIF(?,''), media_paths), choices=COALESCE(NULLIF(?,''), choices),
                       deployed_at=?, completed_at=?, updated_at=? WHERE id=?""",
                    (
                        new_status, new_stage, args.branch, args.pr, args.verification,
                        args.handoff, args.preview_url, media_str, args.choices,
                        deployed_at, completed_at, now, args.id,
                    ),
                )
                conn.execute("DELETE FROM locks WHERE task_id = ?", (args.id,))
                if new_status in EXIT_STATUSES:
                    cleanup_task_ephemeral_notes(conn, args.id)
                conn.execute("COMMIT")
            except sqlite3.IntegrityError as e:
                conn.execute("ROLLBACK")
                sys.stderr.write(f"ERROR (invariant violation): {e}\n")
                return 2
            render_board(conn, board_path)
            unblocked = find_unblocked_tasks(conn)
            return emit(
                {"ok": True, "id": args.id, "status": new_status, "media_paths": resolved_media, "unblocked": [u["id"] for u in unblocked]},
                as_json,
                f"Landed {args.id} -> {new_status} ({new_stage})"
                + (f" | media: {', '.join(resolved_media)}" if resolved_media else "")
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
            if is_ack_spam(args.message):
                sys.stderr.write(
                    "ERROR: Quiet-work discipline rejects empty or pure-ACK notes "
                    "('ok', 'got it', 'ack', 'on it', 'thanks', etc.). "
                    "Log only concrete pitfalls, contracts, reuse pointers, or friction.\n"
                )
                return 2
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
            active_handoffs = []
            for r in conn.execute(
                "SELECT id, workstream, title, status, owner, handoff, media_paths FROM tasks "
                "WHERE status IN ('working','ready','waiting') AND (trim(handoff) != '' OR trim(media_paths) != '') "
                "ORDER BY updated_at DESC LIMIT 10"
            ).fetchall():
                item = dict(r)
                item["media_paths"] = parse_media_paths(item.get("media_paths", ""))
                active_handoffs.append(item)
            payload = {
                "announce": announces,
                "notes": notes,
                "locks": locks,
                "active_handoffs": active_handoffs,
                "recent_landed": landed,
            }
            if as_json:
                return emit(payload, True)
            out: list[str] = ["=== Coordinator Blackboard Context ==="]
            if announces:
                out.append("Announcements:")
                for a in reversed(announces):
                    out.append(f"  [#{a['id']} {a['scope']}] {a['message']}")
            if active_handoffs:
                out.append("Active Handoffs:")
                for h in active_handoffs:
                    parts: list[str] = []
                    if (h.get("handoff") or "").strip():
                        parts.append(h["handoff"].strip())
                    if h["media_paths"]:
                        parts.append(f"Media: {', '.join(h['media_paths'])}")
                    out.append(f"  {h['id']} [{h['workstream']}/{h['status']}]: {' | '.join(parts)}")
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

        if args.cmd == "inbox":
            payload = build_inbox_data(conn, title=args.title)
            if args.html_path:
                out_path = os.path.abspath(args.html_path)
                os.makedirs(os.path.dirname(out_path), exist_ok=True)
                tmp_html = out_path + ".tmp"
                with open(tmp_html, "w", encoding="utf-8") as hf:
                    hf.write(render_inbox_html(payload))
                os.replace(tmp_html, out_path)
                payload["html_path"] = out_path
            return emit(payload, as_json, render_inbox_text(payload))

        if args.cmd == "digest":
            payload = build_digest_data(
                conn,
                meta_hours=args.meta_hours,
                looper_threshold=args.looper_threshold,
                t3_dir=os.path.dirname(db_path),
            )
            if args.only_if_active and not payload["is_active"]:
                idle_payload = {"emit": False, "reason": "idle"}
                return emit(idle_payload, as_json, "IDLE: no active work or changes since last digest.")
            if args.mark_sent or args.mark_meta or args.mark_looper or args.mark_hygiene:
                mark_ts = payload["generated_at"]
                conn.execute("BEGIN IMMEDIATE")
                if args.mark_sent:
                    set_meta(conn, "last_digest_at", mark_ts, mark_ts)
                if args.mark_meta:
                    set_meta(conn, "last_meta_check_at", mark_ts, mark_ts)
                if args.mark_looper:
                    set_meta(conn, "last_looper_at", mark_ts, mark_ts)
                if args.mark_hygiene:
                    set_meta(conn, "last_hygiene_at", mark_ts, mark_ts)
                conn.execute("COMMIT")
            return emit(payload, as_json, render_digest_text(payload))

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

        if args.cmd == "health":
            t3_dir = os.path.dirname(db_path)
            budget = compute_brief_budget(t3_dir)
            rec = brief_budget_recommendation(budget)
            hygiene = evaluate_hygiene(conn, t3_dir, budget=budget)
            payload = {"brief_budget": budget, "recommendation": rec, "hygiene": hygiene}
            txt_lines = [
                f"Brief budget: {budget['combined_bytes']} bytes (~{budget['est_tokens']} est. tokens) [{budget['status']}]",
                f"  instructions.md: {budget['instructions_bytes']} bytes",
                f"  memory.md:       {budget['memory_bytes']} bytes",
                f"Hygiene: {'RECOMMENDED (' + '; '.join(hygiene['hygiene_reasons']) + ')' if hygiene['hygiene_recommended'] else 'ok'} "
                f"(prunable ephemeral notes: {hygiene['prunable_ephemeral_notes']}, idle workstreams: {hygiene['idle_workstreams']})",
                f"Recommendation: {rec}",
            ]
            return emit(payload, as_json, "\n".join(txt_lines))

        if args.cmd == "prune":
            t3_dir = os.path.dirname(db_path)
            res = prune_coord_db(
                conn,
                t3_dir,
                keep_hours=args.keep_hours,
                keep_announce=args.keep_announce,
                dry_run=args.dry_run,
                write_archive=not args.no_archive,
            )
            if not args.dry_run:
                render_board(conn, board_path)
            prefix = "[DRY RUN] Would prune" if args.dry_run else "Pruned"
            msg = (
                f"{prefix}: {len(res['archived_workstreams'])} idle workstream(s), "
                f"{res['pruned_ephemeral_notes']} ephemeral note(s), "
                f"{res['pruned_announcements']} stale announcement(s), "
                f"{res['purged_expired_locks']} expired lock(s)"
                + (f" (archived to {res['archive_path']})" if res["archive_path"] else "")
            )
            return emit(res, as_json, msg)

        if args.cmd == "status":
            purge_expired_locks(conn)
            counts = {r["status"]: r["n"] for r in conn.execute("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status").fetchall()}
            open_tasks = []
            for r in conn.execute(
                "SELECT id, workstream, title, status, stage, owner, owned_paths, pr_url, blocked_by, release_group, verification, media_paths, updated_at "
                "FROM tasks WHERE status IN ('waiting','working','ready','merged','queued') ORDER BY status, id"
            ).fetchall():
                t = dict(r)
                t["media_paths"] = parse_media_paths(t.get("media_paths", ""))
                open_tasks.append(t)
            unblocked = find_unblocked_tasks(conn)
            locks = [dict(r) for r in conn.execute("SELECT * FROM locks ORDER BY resource ASC").fetchall()]
            notes = [dict(r) for r in conn.execute("SELECT id, author, task_id, topic, message FROM notes ORDER BY id DESC LIMIT 5").fetchall()]
            announces = [dict(r) for r in conn.execute("SELECT id, scope, message FROM announce ORDER BY id DESC LIMIT 3").fetchall()]
            ui_items = plain_tasks_ui_items(conn)
            merged_rows = [t for t in open_tasks if t["status"] == "merged"]
            release_trains = serialize_trains(group_release_trains(merged_rows))
            _, friction_count, looper_recommended = evaluate_looper(conn, open_tasks)
            brief_budget = compute_brief_budget(os.path.dirname(db_path))
            payload = {
                "counts": counts,
                "open_tasks": open_tasks,
                "unblocked_queued": [u["id"] for u in unblocked],
                "locks": locks,
                "release_trains": release_trains,
                "friction_count": friction_count,
                "looper_recommended": looper_recommended,
                "brief_budget": brief_budget,
                "recent_announce": announces,
                "recent_notes": notes,
                "tasks_ui": ui_items,
            }
            if as_json:
                return emit(payload, True)
            lines = [
                f"Counts: {counts} | Unblocked queued: {[u['id'] for u in unblocked]} "
                f"| Active locks: {[l['resource'] for l in locks]} | Friction signals: {friction_count}"
                + (" | Looper: recommended" if looper_recommended else "")
                + f" | Brief budget: {brief_budget['combined_bytes']}B (~{brief_budget['est_tokens']} tok, {brief_budget['status']})"
            ]
            if release_trains:
                tr_summary = ", ".join(f"{tr['group']}({tr['count']})" for tr in release_trains)
                lines.append(f"Release trains awaiting deploy: {tr_summary}")
            for t in open_tasks:
                media_suffix = f" | media={', '.join(t['media_paths'])}" if t["media_paths"] else ""
                lines.append(
                    f"  [{t['status']:7}] {t['id']} ({t['workstream']}): {t['title']} — {t['stage']}"
                    + (f" (owner={t['owner']})" if t["owner"] else "")
                    + media_suffix
                )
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
