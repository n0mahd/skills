#!/usr/bin/env python3
"""End-to-end test suite for Project Coordinator coord.py v2 ledger & CLI."""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
COORD_PY = os.path.join(REPO_ROOT, "project-coordinator", "scripts", "coord.py")


class CoordV2TestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = self.tmpdir.name

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def run_coord(self, *args: str, expect_ok: bool = True) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [sys.executable, COORD_PY, "--root", self.root, *args],
            capture_output=True,
            text=True,
            timeout=15,
        )
        if expect_ok and proc.returncode != 0:
            self.fail(f"coord.py {' '.join(args)} failed (rc={proc.returncode}):\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        return proc

    def test_01_fresh_init_and_legacy_v1_migration(self) -> None:
        # Fresh init
        res = self.run_coord("--json", "init")
        data = json.loads(res.stdout)
        self.assertTrue(data["ok"])
        self.assertTrue(os.path.isfile(os.path.join(self.root, ".t3-project", "coord.db")))
        self.assertTrue(os.path.isfile(os.path.join(self.root, ".t3-project", "board.md")))

        # Legacy v1 DB (missing 5 new columns and meta table)
        with tempfile.TemporaryDirectory() as v1_root:
            t3_dir = os.path.join(v1_root, ".t3-project")
            os.makedirs(t3_dir, exist_ok=True)
            v1_db = os.path.join(t3_dir, "coord.db")
            conn = sqlite3.connect(v1_db)
            conn.executescript(
                """
                CREATE TABLE workstreams (
                    name TEXT PRIMARY KEY,
                    goal TEXT NOT NULL DEFAULT '',
                    next_milestone TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE tasks (
                    id TEXT PRIMARY KEY,
                    workstream TEXT NOT NULL,
                    title TEXT NOT NULL,
                    details TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    stage TEXT NOT NULL DEFAULT 'queued',
                    kind TEXT NOT NULL DEFAULT 'assigned',
                    pool TEXT NOT NULL DEFAULT '',
                    owner TEXT NOT NULL DEFAULT '',
                    owned_paths TEXT NOT NULL DEFAULT '',
                    branch TEXT NOT NULL DEFAULT '',
                    pr_url TEXT NOT NULL DEFAULT '',
                    thread_ref TEXT NOT NULL DEFAULT '',
                    blocked_by TEXT NOT NULL DEFAULT '',
                    requires_deploy INTEGER NOT NULL DEFAULT 0,
                    verification TEXT NOT NULL DEFAULT '',
                    deployed_at TEXT,
                    cancel_reason TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    completed_at TEXT
                );
                INSERT INTO workstreams VALUES ('Core', 'Ship v1', 'Release', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
                INSERT INTO tasks VALUES (
                    'T-1', 'Core', 'Legacy task', 'Original detail', 'working', 'building',
                    'assigned', '', 'worker-a', 'src/', 'feat/legacy', '', '', '', 0, '',
                    NULL, '', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z', NULL
                );
                """
            )
            conn.commit()
            conn.close()

            # Run v2 CLI against legacy v1 DB
            p_status = subprocess.run(
                [sys.executable, COORD_PY, "--root", v1_root, "--json", "status"],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(p_status.returncode, 0, p_status.stderr)
            st = json.loads(p_status.stdout)
            self.assertEqual(st["counts"].get("working"), 1)

            # Update using new v2 columns on migrated row
            p_upd = subprocess.run(
                [
                    sys.executable, COORD_PY, "--root", v1_root, "--json", "update", "T-1",
                    "--handoff", "Ready for QA", "--preview-url", "https://example.test/preview",
                    "--choices", "Approve|Revise", "--release-group", "v1-train",
                ],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(p_upd.returncode, 0, p_upd.stderr)
            row = json.loads(p_upd.stdout)
            self.assertEqual(row["title"], "Legacy task")
            self.assertEqual(row["handoff"], "Ready for QA")
            self.assertEqual(row["release_group"], "v1-train")

            # Verify meta table exists and works
            conn = sqlite3.connect(v1_db)
            cols = {r[1] for r in conn.execute("PRAGMA table_info('tasks')").fetchall()}
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            conn.close()
            for expected in ("handoff", "preview_url", "media_paths", "choices", "release_group"):
                self.assertIn(expected, cols)
            self.assertIn("meta", tables)

    def test_02_sqlite_invariants(self) -> None:
        self.run_coord("init")
        self.run_coord("add", "--id", "T-1", "--workstream", "Web", "--title", "Deployable change", "--requires-deploy", "--status", "working")

        # Merged != Done: cannot mark done without --deployed when requires_deploy=1
        bad_done = self.run_coord("update", "T-1", "--status", "done", expect_ok=False)
        self.assertEqual(bad_done.returncode, 2)

        # Canceled requires non-empty cancel_reason
        bad_cancel = self.run_coord("update", "T-1", "--status", "canceled", expect_ok=False)
        self.assertEqual(bad_cancel.returncode, 2)
        self.run_coord("update", "T-1", "--status", "canceled", "--cancel-reason", "Superseded by T-2")

        # DELETE trigger blocks silent drops
        db_path = os.path.join(self.root, ".t3-project", "coord.db")
        conn = sqlite3.connect(db_path)
        with self.assertRaises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM tasks WHERE id = 'T-1'")
        conn.close()

    def test_03_quiet_work_note_validation(self) -> None:
        self.run_coord("init")
        for spam in ("", "   ", "ok", "got it!", "ACK", "thanks.", "on it", "Roger!", "will do", "acknowledged"):
            res = self.run_coord("note", "--author", "worker-1", "--message", spam, expect_ok=False)
            self.assertNotEqual(res.returncode, 0, f"Expected spam note {spam!r} to be rejected")
            self.assertIn("Quiet-work", res.stderr)

        for topic, msg in (
            ("friction", "CI cache miss slows builds by 4m"),
            ("pitfall", "Avoid mutating shared config in parallel tests"),
            ("reuse", "Use parse_choices helper for option chips"),
        ):
            res = self.run_coord("--json", "note", "--author", "worker-1", "--topic", topic, "--message", msg)
            row = json.loads(res.stdout)
            self.assertEqual(row["topic"], topic)
            self.assertEqual(row["message"], msg)

    def test_04_tasks_ui_rollup_and_sanitization(self) -> None:
        self.run_coord("init")
        self.run_coord("add", "--id", "T-1", "--workstream", "Core", "--title", "T-1 Pick layout (#42) a1b2c3d", "--status", "waiting", "--stage", "waiting on your design choice for the header navigation bar and footer links")
        self.run_coord("add", "--id", "T-2", "--workstream", "Core", "--title", "Build sync worker", "--status", "working", "--stage", "implementing")
        self.run_coord("add", "--id", "T-3", "--workstream", "Core", "--title", "Review API schema", "--status", "ready", "--stage", "ready for review")
        # 15 merged items in Core -> collapse to 1 rollup row
        for i in range(4, 19):
            self.run_coord("add", "--id", f"T-{i}", "--workstream", "Core", "--title", f"Merged slice {i}", "--status", "merged", "--requires-deploy", "--stage", "awaiting deploy")
        # 1 single merged item in Mobile -> stays individual
        self.run_coord("add", "--id", "T-19", "--workstream", "Mobile", "--title", "Fix login sheet", "--status", "merged", "--requires-deploy", "--stage", "awaiting deploy")

        res = self.run_coord("tasks-ui")
        items = json.loads(res.stdout)
        self.assertLessEqual(len(items), 12)
        titles = [it["title"] for it in items]

        # Ordering: waiting -> working -> ready -> merged rollup -> single merged
        self.assertTrue(titles[0].startswith("Core: Pick layout —"))
        self.assertEqual(items[0]["status"], "pending")
        # Stage truncated cleanly to <= 60 chars
        stage_part = titles[0].split(" — ", 1)[1]
        self.assertLessEqual(len(stage_part), 60)
        # Zero internal IDs, PR numbers, or SHAs leaked
        for t in titles:
            self.assertNotRegex(t, r"\bT-\d+\b")
            self.assertNotIn("#42", t)
            self.assertNotIn("a1b2c3d", t)

        self.assertIn("Core: Build sync worker — implementing", titles[1])
        self.assertIn("Core: Review API schema — ready for review", titles[2])
        self.assertIn("Core: 15 merged changes — waiting to deploy", titles[3])
        self.assertEqual(items[3]["status"], "in_progress")
        self.assertIn("Mobile: Fix login sheet — awaiting deploy", titles[4])

    def test_05_render_board_headings_rollups_and_fields(self) -> None:
        self.run_coord("init")
        self.run_coord("workstream", "--name", "Platform", "--goal", "Harden CLI", "--next", "Ship v2")
        self.run_coord(
            "add", "--id", "T-1", "--workstream", "Platform", "--title", "Approve color palette",
            "--status", "waiting", "--stage", "needs decision", "--details", "Dark vs light",
            "--preview-url", "https://example.test/palette", "--choices", "Approve|Revise|Park",
        )
        self.run_coord(
            "add", "--id", "T-2", "--workstream", "Platform", "--title", "Wire migrations",
            "--status", "working", "--stage", "coding", "--handoff", "Schema columns added; tests next",
        )
        self.run_coord(
            "add", "--id", "T-3", "--workstream", "Platform", "--title", "Add inbox HTML",
            "--status", "ready", "--stage", "review", "--verification", "unittest ok",
            "--handoff", "Verified XSS escaping",
        )
        for i in range(10, 16):
            self.run_coord(
                "add", "--id", f"T-{i}", "--workstream", "Platform", "--title", f"Merged fix {i}",
                "--status", "merged", "--requires-deploy", "--verification", "ci green", "--stage", "deploy tonight",
            )
        self.run_coord("note", "--author", "worker-a", "--topic", "pitfall", "--message", "Keep SQLite WAL enabled")

        with open(os.path.join(self.root, ".t3-project", "board.md"), encoding="utf-8") as bf:
            board_md = bf.read()
        expected_headings = [
            "## Workstreams (Sub-Projects)",
            "## Waiting on You",
            "## Working (Active Ownership & Deployment)",
            "## Ready for Review (Not Done Yet)",
            "## Merged (Awaiting Deploy — Not Done Yet)",
            "## Queued (Sequenced / Pull Pool)",
            "## Open Gaps",
            "## Active Hardware / Hotspot Locks",
            "## Canceled / Deferred (Explicit Exit Only)",
            "## Done (Fully Verified & Shipped — Latest 15 in View; Full History in coord.db)",
            "## Recent Blackboard (Announcements & Sibling Notes)",
        ]
        for h in expected_headings:
            self.assertIn(h, board_md)

        # Waiting on You includes preview_url and Options
        self.assertIn("Preview: https://example.test/palette", board_md)
        self.assertIn("Options: Approve / Revise / Park", board_md)
        # Working and Ready surface handoff
        self.assertIn("Handoff: Schema columns added; tests next", board_md)
        self.assertIn("Handoff: Verified XSS escaping", board_md)
        # 6 merged items rolled up into one Release-Train row
        self.assertIn("T-10..T-15 (6 items)", board_md)
        self.assertIn("Release train: Platform (6 merged items)", board_md)

    def test_06_inbox_json_text_and_html_security(self) -> None:
        self.run_coord("init")
        img_path = os.path.join(self.root, "shot.png")
        with open(img_path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")

        self.run_coord(
            "add", "--id", "T-1", "--workstream", "UI", "--title", "T-1 Approve <script>alert(1)</script> header",
            "--status", "waiting", "--stage", "needs tap", "--details", "Check <b>contrast</b>",
            "--preview-url", "https://example.test/header", "--media", img_path, "--choices", "Ship|Tweak",
        )
        self.run_coord(
            "add", "--id", "T-2", "--workstream", "UI", "--title", "Review unsafe link",
            "--status", "ready", "--stage", "review", "--preview-url", "javascript:alert(1)",
        )
        for i in range(3, 8):
            self.run_coord("add", "--id", f"T-{i}", "--workstream", "UI", "--title", f"Merged UI {i}", "--status", "merged", "--requires-deploy")

        html_out = os.path.join(self.root, "inbox.html")
        res_json = self.run_coord("inbox", "--json", "--html", html_out, "--title", "Demo <Inbox>")
        payload = json.loads(res_json.stdout)
        self.assertEqual(len(payload["decisions"]), 2)
        self.assertEqual(payload["decisions"][0]["choices"], ["Ship", "Tweak"])
        # Ready task defaults to Approve/Revise/Park when choices unset
        self.assertEqual(payload["decisions"][1]["choices"], ["Approve", "Revise", "Park"])
        self.assertEqual(payload["release_trains"][0]["count"], 5)
        self.assertTrue(os.path.isfile(html_out))

        with open(html_out, encoding="utf-8") as hf:
            html_text = hf.read()
        self.assertNotIn("<script>alert(1)</script>", html_text)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_text)
        self.assertNotIn("javascript:alert(1)", html_text)
        self.assertIn("https://example.test/header", html_text)
        self.assertIn(f'<img class="media-img" src="{os.path.abspath(img_path)}"', html_text)
        self.assertIn("Release Trains Awaiting Deploy", html_text)
        self.assertIn("progress-fill", html_text)

        # Plain text inbox has no internal IDs in headline lines
        res_txt = self.run_coord("inbox")
        self.assertIn("**Options:** Ship / Tweak", res_txt.stdout)
        self.assertNotRegex(res_txt.stdout, r"\*\*\[UI\] T-1\b")

    def test_07_digest_activity_gate_meta_and_looper(self) -> None:
        self.run_coord("init")
        # Empty repo -> idle on --only-if-active, but on-demand text prints all 3 clean fallback sections
        idle_res = self.run_coord("digest", "--only-if-active", "--json")
        self.assertEqual(json.loads(idle_res.stdout), {"emit": False, "reason": "idle"})
        idle_txt = self.run_coord("digest", "--only-if-active")
        self.assertIn("IDLE:", idle_txt.stdout)
        on_demand_idle = self.run_coord("digest")
        self.assertIn("Moved:", on_demand_idle.stdout)
        self.assertIn("Nothing moved since the last update.", on_demand_idle.stdout)
        self.assertIn("#1 Slowdown & Fix:", on_demand_idle.stdout)
        self.assertIn("None right now.", on_demand_idle.stdout)
        self.assertIn("Needs your tap:", on_demand_idle.stdout)
        self.assertIn("Nothing waiting on you.", on_demand_idle.stdout)

        # Add active work + 2 friction notes + stuck working task (>2h)
        self.run_coord("add", "--id", "T-1", "--workstream", "Core", "--title", "Active build", "--status", "working", "--stage", "coding")
        self.run_coord("note", "--author", "w1", "--topic", "friction", "--message", "Flaky fixture setup")
        self.run_coord("note", "--author", "w2", "--topic", "friction", "--message", "Slow test runner")

        # Backdate T-1 updated_at by 3 hours to exercise stuck-working detection
        db_path = os.path.join(self.root, ".t3-project", "coord.db")
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE tasks SET updated_at = '2026-01-01T00:00:00Z' WHERE id = 'T-1'")
        conn.commit()
        conn.close()

        act_res = self.run_coord("digest", "--only-if-active", "--json", "--mark-sent", "--mark-meta", "--mark-looper")
        d = json.loads(act_res.stdout)
        self.assertTrue(d["emit"])
        self.assertTrue(d["is_active"])
        self.assertTrue(d["meta_check_due"])
        self.assertEqual(len(d["meta_prompts"]), 3)
        self.assertTrue(d["looper_recommended"])
        kinds = {s["kind"] for s in d["friction_signals"]}
        self.assertIn("friction_note", kinds)
        self.assertIn("stuck_working", kinds)

        # Finish T-1, mark sent, then verify next --only-if-active check is idle
        self.run_coord("land", "T-1", "--author", "w1", "--status", "done", "--handoff", "All green")
        self.run_coord("digest", "--mark-sent", "--mark-meta", "--mark-looper", "--json")
        idle_again = self.run_coord("digest", "--only-if-active", "--json")
        self.assertEqual(json.loads(idle_again.stdout), {"emit": False, "reason": "idle"})

    def test_08_context_handoffs_and_status_fields(self) -> None:
        self.run_coord("init")
        self.run_coord("add", "--id", "T-1", "--workstream", "API", "--title", "Add endpoint", "--status", "working", "--handoff", "Route mounted; add rate limit next")
        self.run_coord("add", "--id", "T-2", "--workstream", "API", "--title", "Merged endpoint", "--status", "merged", "--requires-deploy")
        self.run_coord("note", "--author", "w1", "--topic", "friction", "--message", "Port collision on parallel runs")

        ctx_json = json.loads(self.run_coord("context", "--json").stdout)
        self.assertEqual(len(ctx_json["active_handoffs"]), 1)
        self.assertEqual(ctx_json["active_handoffs"][0]["handoff"], "Route mounted; add rate limit next")
        ctx_txt = self.run_coord("context").stdout
        self.assertIn("Active Handoffs:", ctx_txt)
        self.assertIn("Route mounted; add rate limit next", ctx_txt)

        st_json = json.loads(self.run_coord("status", "--json").stdout)
        self.assertEqual(st_json["friction_count"], 1)
        self.assertFalse(st_json["looper_recommended"])
        self.assertEqual(len(st_json["release_trains"]), 1)
        self.assertEqual(st_json["release_trains"][0]["count"], 1)
        self.assertNotIn("Looper: recommended", self.run_coord("status").stdout)

        # Reaching friction threshold (2) triggers looper_recommended in both JSON and text status
        self.run_coord("note", "--author", "w2", "--topic", "friction", "--message", "Flaky fixture teardown")
        st_json_hot = json.loads(self.run_coord("status", "--json").stdout)
        self.assertEqual(st_json_hot["friction_count"], 2)
        self.assertTrue(st_json_hot["looper_recommended"])
        self.assertIn("Looper: recommended", self.run_coord("status").stdout)

        # Cooldown via --mark-looper resets looper_recommended back to False
        self.run_coord("digest", "--mark-looper", "--json")
        st_json_cool = json.loads(self.run_coord("status", "--json").stdout)
        self.assertEqual(st_json_cool["friction_count"], 0)
        self.assertFalse(st_json_cool["looper_recommended"])

    def test_08b_brief_budget_and_health_thresholds(self) -> None:
        self.run_coord("init")
        t3_dir = os.path.join(self.root, ".t3-project")
        inst = os.path.join(t3_dir, "instructions.md")
        mem = os.path.join(t3_dir, "memory.md")

        def write_sizes(inst_n: int, mem_n: int) -> None:
            with open(inst, "wb") as f:
                f.write(b"i" * inst_n)
            with open(mem, "wb") as f:
                f.write(b"m" * mem_n)

        # ok boundary: 10240 bytes
        write_sizes(6000, 4240)
        h_ok = json.loads(self.run_coord("health", "--json").stdout)
        bb = h_ok["brief_budget"]
        self.assertEqual(bb["instructions_bytes"], 6000)
        self.assertEqual(bb["memory_bytes"], 4240)
        self.assertEqual(bb["combined_bytes"], 10240)
        self.assertEqual(bb["est_tokens"], round(10240 / 4))
        self.assertEqual(bb["status"], "ok")

        # warn boundary: 10241 bytes and 16384 bytes
        for total in (10241, 16384):
            write_sizes(total - 2000, 2000)
            h_warn = json.loads(self.run_coord("health", "--json").stdout)
            self.assertEqual(h_warn["brief_budget"]["status"], "warn")
            self.assertEqual(h_warn["brief_budget"]["combined_bytes"], total)
            self.assertEqual(h_warn["brief_budget"]["est_tokens"], round(total / 4))
            txt_warn = self.run_coord("health").stdout.lower()
            self.assertIn("warn", txt_warn)
            self.assertIn("archive.md", txt_warn)

        # bloat boundary: 16385 bytes -> verified across health, status, and digest --json
        write_sizes(10000, 6385)
        h_bloat = json.loads(self.run_coord("health", "--json").stdout)
        self.assertEqual(h_bloat["brief_budget"]["status"], "bloat")
        self.assertEqual(h_bloat["brief_budget"]["combined_bytes"], 16385)
        self.assertEqual(h_bloat["brief_budget"]["est_tokens"], round(16385 / 4))
        txt_bloat = self.run_coord("health").stdout.lower()
        self.assertIn("bloat", txt_bloat)
        self.assertIn("prune", txt_bloat)

        st = json.loads(self.run_coord("status", "--json").stdout)
        self.assertEqual(st["brief_budget"], h_bloat["brief_budget"])
        dg = json.loads(self.run_coord("digest", "--json").stdout)
        self.assertEqual(dg["brief_budget"], h_bloat["brief_budget"])

    def test_08c_land_media_validation_and_surfacing(self) -> None:
        self.run_coord("init")
        self.run_coord("add", "--id", "T-1", "--workstream", "UI", "--title", "Polish header", "--status", "working")
        self.run_coord("add", "--id", "T-2", "--workstream", "UI", "--title", "Polish footer", "--status", "working")
        self.run_coord("add", "--id", "T-3", "--workstream", "API", "--title", "Backend tweak", "--status", "working")

        # 1) Missing file path -> fails cleanly with non-zero exit code
        missing_path = os.path.join(self.root, "deleted-shot.png")
        bad_missing = self.run_coord(
            "land", "T-1", "--author", "w1", "--media", missing_path, "--status", "ready",
            expect_ok=False,
        )
        self.assertNotEqual(bad_missing.returncode, 0)
        self.assertIn("does not exist", bad_missing.stderr)

        # 2) Empty directory -> fails cleanly with non-zero exit code
        empty_dir = os.path.join(self.root, "empty-shots")
        os.makedirs(empty_dir, exist_ok=True)
        bad_empty = self.run_coord(
            "land", "T-1", "--author", "w1", "--media", empty_dir, "--status", "ready",
            expect_ok=False,
        )
        self.assertNotEqual(bad_empty.returncode, 0)
        self.assertIn("no image/artifact files", bad_empty.stderr)

        # 3) Real PNG file (relative to --root) -> succeeds and surfaces in context & status
        shots_dir = os.path.join(self.root, "shots")
        os.makedirs(shots_dir, exist_ok=True)
        png_path = os.path.join(shots_dir, "header.png")
        with open(png_path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n")

        land_file = json.loads(
            self.run_coord(
                "--json", "land", "T-1", "--author", "w1",
                "--media", os.path.join("shots", "header.png"),
                "--handoff", "Header aligned at 1280px",
                "--status", "ready",
            ).stdout
        )
        self.assertTrue(land_file["ok"])
        self.assertEqual(land_file["media_paths"], [os.path.abspath(png_path)])

        # 4) Non-empty directory containing a PNG -> succeeds
        land_dir = json.loads(
            self.run_coord(
                "--json", "land", "T-2", "--author", "w2",
                "--media", shots_dir,
                "--status", "ready",
            ).stdout
        )
        self.assertTrue(land_dir["ok"])
        self.assertEqual(land_dir["media_paths"], [os.path.abspath(shots_dir)])

        # 5) Omitting --media remains fully compatible
        land_nomedia = json.loads(
            self.run_coord("--json", "land", "T-3", "--author", "w3", "--status", "ready").stdout
        )
        self.assertTrue(land_nomedia["ok"])
        self.assertEqual(land_nomedia["media_paths"], [])

        # Verify media_paths surface in coord.py context (JSON and text)
        ctx_json = json.loads(self.run_coord("context", "--json").stdout)
        handoffs_by_id = {h["id"]: h for h in ctx_json["active_handoffs"]}
        self.assertEqual(handoffs_by_id["T-1"]["media_paths"], [os.path.abspath(png_path)])
        self.assertEqual(handoffs_by_id["T-2"]["media_paths"], [os.path.abspath(shots_dir)])
        ctx_txt = self.run_coord("context").stdout
        self.assertIn(os.path.abspath(png_path), ctx_txt)
        self.assertIn(os.path.abspath(shots_dir), ctx_txt)

        # Verify media_paths surface in coord.py status (JSON and text)
        st_json = json.loads(self.run_coord("status", "--json").stdout)
        open_by_id = {t["id"]: t for t in st_json["open_tasks"]}
        self.assertEqual(open_by_id["T-1"]["media_paths"], [os.path.abspath(png_path)])
        self.assertEqual(open_by_id["T-2"]["media_paths"], [os.path.abspath(shots_dir)])
        st_txt = self.run_coord("status").stdout
        self.assertIn(os.path.abspath(png_path), st_txt)
        self.assertIn(os.path.abspath(shots_dir), st_txt)


HOOKS_DIR = os.path.join(REPO_ROOT, "project-coordinator", "hooks")
FAST_WRAPPER = os.path.join(HOOKS_DIR, "fast-wrapper.sh")


class HooksE2ETestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = self.tmpdir.name
        # Initialize a clean coordinator repo fixture
        proc = subprocess.run(
            [sys.executable, COORD_PY, "--root", self.root, "init"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        with open(os.path.join(self.root, ".t3-project", "instructions.md"), "w", encoding="utf-8") as f:
            f.write("# Project Instructions\n\n## Goal\nShip clean v2 coordinator.\n\n- **Reporting style**: `pm-plain-english`\n")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def run_coord(self, *args: str) -> subprocess.CompletedProcess[str]:
        proc = subprocess.run(
            [sys.executable, COORD_PY, "--root", self.root, *args],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"coord.py {' '.join(args)} failed: {proc.stderr}")
        return proc

    def run_wrapper(
        self,
        payload: dict,
        arg: str | None = None,
        env_extra: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        cmd = ["/bin/sh", FAST_WRAPPER]
        if arg is not None:
            cmd.append(arg)
        env = os.environ.copy()
        env.pop("MIXTAPE_HOOK_EVENT", None)
        if env_extra:
            env.update(env_extra)
        return subprocess.run(
            cmd,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )

    def write_transcript(self, entries: list[dict]) -> str:
        path = os.path.join(self.root, "transcript.jsonl")
        with open(path, "w", encoding="utf-8") as f:
            for e in entries:
                f.write(json.dumps(e) + "\n")
        return path

    def test_09_fast_wrapper_legacy_and_event_dispatch(self) -> None:
        payload = {"hookEventName": "SessionStart", "cwd": self.root}
        # Legacy positional script name
        r_legacy = self.run_wrapper(payload, arg="drift-guard.py")
        self.assertEqual(r_legacy.returncode, 0, r_legacy.stderr)
        out_legacy = json.loads(r_legacy.stdout)
        self.assertIn("injectSteps", out_legacy)

        # Single-entrypoint event positional arg
        r_arg = self.run_wrapper(payload, arg="session-start")
        self.assertEqual(r_arg.returncode, 0, r_arg.stderr)
        self.assertEqual(json.loads(r_arg.stdout), out_legacy)

        # Single-entrypoint MIXTAPE_HOOK_EVENT env var
        r_env = self.run_wrapper(payload, env_extra={"MIXTAPE_HOOK_EVENT": "session-start"})
        self.assertEqual(r_env.returncode, 0, r_env.stderr)
        self.assertEqual(json.loads(r_env.stdout), out_legacy)

    def test_10_fast_wrapper_preinvocation_worktree_and_non_coord_sh_fast_exit(self) -> None:
        # Put a failing fake python3 first in PATH to prove Python is NEVER launched on fast-exit
        fake_bin = os.path.join(self.root, "fake-bin")
        os.makedirs(fake_bin, exist_ok=True)
        fake_py = os.path.join(fake_bin, "python3")
        with open(fake_py, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho 'PYTHON_SHOULD_NOT_RUN' >&2\nexit 99\n")
        os.chmod(fake_py, 0o755)
        env_fail_py = {"PATH": fake_bin + os.pathsep + os.environ.get("PATH", "")}

        # 1) Antigravity PreInvocation with invocationNum != 0 (both legacy and env-dispatch)
        pre_inv = {"hookEventName": "PreInvocation", "invocationNum": 3, "cwd": self.root}
        for arg, extra in (("cadence-refresh.py", {}), (None, {"MIXTAPE_HOOK_EVENT": "user-prompt"})):
            env = {**env_fail_py, **extra}
            r = self.run_wrapper(pre_inv, arg=arg, env_extra=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), "{}")
            self.assertNotIn("PYTHON_SHOULD_NOT_RUN", r.stderr)

        # 2) Git worktree path (/.t3/worktrees/foo)
        wt_dir = os.path.join(self.root, ".t3", "worktrees", "foo")
        os.makedirs(wt_dir, exist_ok=True)
        r_wt = self.run_wrapper(
            {"hookEventName": "PreToolUse", "cwd": wt_dir, "toolCall": {"name": "edit_file", "args": {}}},
            arg="pre-tool-use",
            env_extra=env_fail_py,
        )
        self.assertEqual(r_wt.returncode, 0, r_wt.stderr)
        self.assertEqual(r_wt.stdout.strip(), "{}")

        # 3) Non-coordinator directory (no .t3-project/)
        with tempfile.TemporaryDirectory() as plain_dir:
            r_plain = self.run_wrapper(
                {"hookEventName": "SessionStart", "cwd": plain_dir},
                arg="session-start",
                env_extra=env_fail_py,
            )
            self.assertEqual(r_plain.returncode, 0, r_plain.stderr)
            self.assertEqual(r_plain.stdout.strip(), "{}")

    def test_11_drift_guard_release_trains_and_friction(self) -> None:
        self.run_coord("add", "--id", "T-1", "--workstream", "Web", "--title", "Merged A", "--status", "merged", "--requires-deploy", "--release-group", "train-a")
        self.run_coord("add", "--id", "T-2", "--workstream", "Web", "--title", "Merged B", "--status", "merged", "--requires-deploy", "--release-group", "train-a")
        self.run_coord("add", "--id", "T-3", "--workstream", "Mobile", "--title", "Merged C", "--status", "merged", "--requires-deploy", "--release-group", "train-b")
        self.run_coord("note", "--author", "w1", "--topic", "friction", "--message", "Flaky browser startup")
        self.run_coord("note", "--author", "w2", "--topic", "friction", "--message", "Slow dependency install")

        r = self.run_wrapper({"hookEventName": "SessionStart", "cwd": self.root}, arg="session-start")
        self.assertEqual(r.returncode, 0, r.stderr)
        msg = json.loads(r.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Release trains: 2 (3 merged)", msg)
        self.assertIn("Friction signals: 2", msg)
        self.assertIn("Quiet-Work", msg)
        self.assertIn("Looper", msg)

        # Marking looper cooldown clears older friction signals from the drift snapshot
        self.run_coord("digest", "--mark-looper", "--json")
        r2 = self.run_wrapper({"hookEventName": "SessionStart", "cwd": self.root}, arg="session-start")
        msg2 = json.loads(r2.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertNotIn("Friction signals:", msg2)

    def test_12_stay_clean_guards_and_coord_commands(self) -> None:
        tr = self.write_transcript([{"type": "USER_INPUT", "content": "/project-coordinator start"}])

        # 1) Direct product edit -> denied
        r_edit = self.run_wrapper(
            {
                "hookEventName": "PreToolUse",
                "cwd": self.root,
                "transcriptPath": tr,
                "toolCall": {"name": "edit_file", "args": {"Path": os.path.join(self.root, "app.py")}},
            },
            arg="pre-tool-use",
        )
        self.assertEqual(json.loads(r_edit.stdout)["decision"], "deny")

        # 2) Hand-editing board.md while coord.db active -> denied
        r_board = self.run_wrapper(
            {
                "hookEventName": "PreToolUse",
                "cwd": self.root,
                "transcriptPath": tr,
                "toolCall": {"name": "edit_file", "args": {"Path": os.path.join(self.root, ".t3-project", "board.md")}},
            },
            arg="pre-tool-use",
        )
        self.assertEqual(json.loads(r_board.stdout)["decision"], "deny")

        # 3) coord.py digest & coord.py inbox -> allowed
        for sub in ("digest --only-if-active --json", "inbox --json"):
            r_cmd = self.run_wrapper(
                {
                    "hookEventName": "PreToolUse",
                    "cwd": self.root,
                    "transcriptPath": tr,
                    "toolCall": {"name": "run_command", "args": {"CommandLine": f"python3 coord.py {sub}"}},
                },
                arg="pre-tool-use",
            )
            self.assertEqual(json.loads(r_cmd.stdout), {})

        # 4) Tasks UI internal ID jargon -> denied
        r_jargon = self.run_wrapper(
            {
                "hookEventName": "PreToolUse",
                "cwd": self.root,
                "transcriptPath": tr,
                "toolCall": {"name": "update_steps", "args": {"steps": [{"title": "T-12 Fix login (#42)", "status": "in_progress"}]}},
            },
            arg="pre-tool-use",
        )
        self.assertEqual(json.loads(r_jargon.stdout)["decision"], "deny")

        # 5) Tasks UI Merged != Done violation -> denied
        r_premature = self.run_wrapper(
            {
                "hookEventName": "PreToolUse",
                "cwd": self.root,
                "transcriptPath": tr,
                "toolCall": {"name": "update_steps", "args": {"steps": [{"title": "Login polish — awaiting deploy", "status": "done"}]}},
            },
            arg="pre-tool-use",
        )
        self.assertEqual(json.loads(r_premature.stdout)["decision"], "deny")

        # 6) Clean Tasks UI -> allowed
        r_clean = self.run_wrapper(
            {
                "hookEventName": "PreToolUse",
                "cwd": self.root,
                "transcriptPath": tr,
                "toolCall": {"name": "update_steps", "args": {"steps": [{"title": "Login polish — waiting to deploy", "status": "in_progress"}]}},
            },
            arg="pre-tool-use",
        )
        self.assertEqual(json.loads(r_clean.stdout), {})

    def test_13_cadence_refresh_turn_20(self) -> None:
        # 18 prior turns -> next turn is 19 -> silent
        entries = [{"type": "USER_INPUT", "content": "/project-coordinator go"}] + [
            {"type": "USER_INPUT", "content": f"msg {i}"} for i in range(17)
        ]
        tr19 = self.write_transcript(entries)
        r19 = self.run_wrapper(
            {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr19},
            arg="user-prompt",
        )
        self.assertEqual(json.loads(r19.stdout), {})

        # 19 prior turns -> next turn is 20 -> fires refresh
        entries.append({"type": "USER_INPUT", "content": "msg 18"})
        tr20 = self.write_transcript(entries)
        r20 = self.run_wrapper(
            {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr20},
            arg="user-prompt",
        )
        msg = json.loads(r20.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Turn 20", msg)
        self.assertIn("Quiet-Work", msg)
        self.assertIn("Looper", msg)

    def test_14_task_sync_stop_enforcement(self) -> None:
        # Mutated coord.py without syncing Tasks UI -> Stop hook returns continue
        tr_unsynced = self.write_transcript([
            {"type": "USER_INPUT", "content": "/project-coordinator add task"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": "python3 coord.py add --workstream Web --title 'Fix nav'"}}]},
        ])
        r_block = self.run_wrapper(
            {"hookEventName": "Stop", "cwd": self.root, "transcriptPath": tr_unsynced, "terminationReason": "NO_TOOL_CALL"},
            arg="stop",
        )
        out_block = json.loads(r_block.stdout)
        self.assertEqual(out_block["decision"], "continue")
        self.assertIn("coord.py tasks-ui", out_block["reason"])

        # Synced Tasks UI afterward -> Stop hook allows
        tr_synced = self.write_transcript([
            {"type": "USER_INPUT", "content": "/project-coordinator add task"},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "run_command", "args": {"CommandLine": "python3 coord.py add --workstream Web --title 'Fix nav'"}}]},
            {"type": "PLANNER_RESPONSE", "tool_calls": [{"name": "update_steps", "args": {"steps": [{"title": "Fix nav — queued next", "status": "pending"}]}}]},
        ])
        r_ok = self.run_wrapper(
            {"hookEventName": "Stop", "cwd": self.root, "transcriptPath": tr_synced, "terminationReason": "NO_TOOL_CALL"},
            arg="stop",
        )
        self.assertEqual(json.loads(r_ok.stdout), {})

    def test_15_on_demand_update_digest_trigger_and_guards(self) -> None:
        # 1) Antigravity PreInvocation (invocationNum == 0) with wrapped boilerplate + <user_request>update digest</user_request> on non-20 turn
        tr3 = self.write_transcript([
            {"type": "USER_INPUT", "content": "/project-coordinator start"},
            {"type": "USER_INPUT", "content": "status check"},
        ])
        wrapped_input = (
            "<USER_REQUEST>\n"
            "<t3_code_instructions>ignore me</t3_code_instructions>\n"
            "<user_request>update digest</user_request>\n"
            "<runtime_info>runtime</runtime_info>\n"
            "</USER_REQUEST>"
        )
        r_ag = self.run_wrapper(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "cwd": self.root,
                "transcriptPath": tr3,
                "lastUserInput": wrapped_input,
            },
            arg="user-prompt",
        )
        self.assertEqual(r_ag.returncode, 0, r_ag.stderr)
        ag_msg = json.loads(r_ag.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("On-Demand Update Digest", ag_msg)
        self.assertIn("Moved", ag_msg)
        self.assertIn("#1 Slowdown & Fix", ag_msg)
        self.assertIn("Needs Your Tap", ag_msg)
        self.assertIn("--mark-sent", ag_msg)
        self.assertNotIn("Periodic Alignment Refresh", ag_msg)

        # 2) Antigravity PreInvocation (invocationNum == 3) with "update digest" still pure-sh fast-exits (no Python)
        fake_bin = os.path.join(self.root, "fake-bin-digest")
        os.makedirs(fake_bin, exist_ok=True)
        fake_py = os.path.join(fake_bin, "python3")
        with open(fake_py, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\necho 'PYTHON_SHOULD_NOT_RUN' >&2\nexit 99\n")
        os.chmod(fake_py, 0o755)
        env_fail_py = {"PATH": fake_bin + os.pathsep + os.environ.get("PATH", "")}
        r_fast = self.run_wrapper(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 3,
                "cwd": self.root,
                "transcriptPath": tr3,
                "lastUserInput": "update digest",
            },
            arg="user-prompt",
            env_extra=env_fail_py,
        )
        self.assertEqual(r_fast.returncode, 0, r_fast.stderr)
        self.assertEqual(r_fast.stdout.strip(), "{}")
        self.assertNotIn("PYTHON_SHOULD_NOT_RUN", r_fast.stderr)

        # 3) Claude Code UserPromptSubmit ("can I get an update digest?") emits hookSpecificOutput.additionalContext
        r_claude = self.run_wrapper(
            {
                "cwd": self.root,
                "transcript_path": tr3,
                "prompt": "can I get an update digest?",
            },
            arg="user-prompt",
        )
        self.assertEqual(r_claude.returncode, 0, r_claude.stderr)
        claude_out = json.loads(r_claude.stdout)
        self.assertIn("hookSpecificOutput", claude_out)
        self.assertIn("On-Demand Update Digest", claude_out["hookSpecificOutput"]["additionalContext"])

        # 4) Boilerplate / citation false-trigger protection: "update digest" ONLY in boilerplate or citations does NOT fire
        for decoy in (
            "<t3_code_instructions>Mention update digest here</t3_code_instructions><user_request>ship the fix</user_request>",
            "<user_request>ship the fix<assistant_citations>quoted digest update</assistant_citations></user_request>",
        ):
            r_decoy = self.run_wrapper(
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 0,
                    "cwd": self.root,
                    "transcriptPath": tr3,
                    "lastUserInput": decoy,
                },
                arg="user-prompt",
            )
            self.assertEqual(json.loads(r_decoy.stdout), {}, f"False trigger on decoy: {decoy}")

        # 5) Bare "update digest" on turn-1 session with empty transcript still triggers
        empty_tr = self.write_transcript([])
        r_bare = self.run_wrapper(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "cwd": self.root,
                "transcriptPath": empty_tr,
                "lastUserInput": "  Digest Update! ",
            },
            arg="user-prompt",
        )
        self.assertIn("On-Demand Update Digest", json.loads(r_bare.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"])

        # 6) Non-digest prompt on turn 3 stays silent
        r_silent = self.run_wrapper(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "cwd": self.root,
                "transcriptPath": tr3,
                "lastUserInput": "ship the navbar tweak",
            },
            arg="user-prompt",
        )
        self.assertEqual(json.loads(r_silent.stdout), {})

        # 7) Turn 20 + "update digest" combines both notices cleanly in one message
        entries20 = [{"type": "USER_INPUT", "content": "/project-coordinator go"}] + [
            {"type": "USER_INPUT", "content": f"msg {i}"} for i in range(18)
        ]
        tr20 = self.write_transcript(entries20)
        r_both = self.run_wrapper(
            {
                "hookEventName": "PreInvocation",
                "invocationNum": 0,
                "cwd": self.root,
                "transcriptPath": tr20,
                "lastUserInput": "update digest",
            },
            arg="user-prompt",
        )
        both_msg = json.loads(r_both.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("On-Demand Update Digest", both_msg)
        self.assertIn("Turn 20", both_msg)
        self.assertIn("update digest", both_msg)

    def _run_hook_direct(
        self,
        script_name: str,
        payload: dict,
        env_extra: dict[str, str] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], float]:
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, os.path.join(HOOKS_DIR, script_name)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            env=env,
            timeout=15,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc, elapsed_ms

    def test_16_large_5mib_transcript_bounded_reads_no_rotation_nags(self) -> None:
        tr = os.path.join(self.root, "large-5mib.jsonl")
        pad = "x" * 2048
        with open(tr, "w", encoding="utf-8") as f:
            f.write(json.dumps({"type": "USER_INPUT", "content": "/project-coordinator start"}) + "\n")
            for i in range(2500):
                f.write(json.dumps({"type": "PLANNER_RESPONSE", "text": pad, "idx": i}) + "\n")
            f.write(json.dumps({"type": "USER_INPUT", "content": "status check"}) + "\n")
            f.write(
                json.dumps({
                    "type": "PLANNER_RESPONSE",
                    "tool_calls": [
                        {"name": "run_command", "args": {"CommandLine": "python3 coord.py add --workstream Core --title 'Ship'"}},
                        {"name": "update_steps", "args": {"steps": [{"title": "Ship — queued next", "status": "pending"}]}},
                    ],
                })
                + "\n"
            )
        self.assertGreaterEqual(os.path.getsize(tr), 5 * 1024 * 1024)

        with tempfile.TemporaryDirectory() as isolated_tmp:
            base_env = {"TMPDIR": isolated_tmp}

            # 1) stay-clean.py: bounded read detects coordinator session and denies product edit in <200ms
            r_sc, ms_sc = self._run_hook_direct(
                "stay-clean.py",
                {
                    "hookEventName": "PreToolUse",
                    "cwd": self.root,
                    "transcriptPath": tr,
                    "toolCall": {"name": "edit_file", "args": {"Path": os.path.join(self.root, "app.py")}},
                },
                env_extra=base_env,
            )
            self.assertEqual(json.loads(r_sc.stdout)["decision"], "deny")
            self.assertLess(ms_sc, 200.0, f"stay-clean.py too slow on 5 MiB transcript: {ms_sc:.1f}ms")

            # 2) cadence-refresh.py: <200ms on 5 MiB transcript, NO thread-rotation nag
            r_cr, ms_cr = self._run_hook_direct(
                "cadence-refresh.py",
                {
                    "hookEventName": "PreInvocation",
                    "invocationNum": 0,
                    "cwd": self.root,
                    "transcriptPath": tr,
                    "lastUserInput": "status check",
                },
                env_extra=base_env,
            )
            self.assertEqual(json.loads(r_cr.stdout), {})
            self.assertLess(ms_cr, 200.0, f"cadence-refresh.py too slow on 5 MiB transcript: {ms_cr:.1f}ms")

            # 3) task-sync.py: <200ms on 5 MiB transcript, NO context-rotation popup
            r_ts, ms_ts = self._run_hook_direct(
                "task-sync.py",
                {
                    "hookEventName": "Stop",
                    "cwd": self.root,
                    "transcriptPath": tr,
                    "terminationReason": "NO_TOOL_CALL",
                },
                env_extra=base_env,
            )
            self.assertEqual(json.loads(r_ts.stdout), {})
            self.assertLess(ms_ts, 200.0, f"task-sync.py too slow on 5 MiB transcript: {ms_ts:.1f}ms")

    def test_17_cadence_refresh_incremental_turn_cache(self) -> None:
        entries = [{"type": "USER_INPUT", "content": "/project-coordinator go"}] + [
            {"type": "USER_INPUT", "content": f"msg {i}"} for i in range(16)
        ]
        tr = self.write_transcript(entries)  # 17 turns
        cache_key = hashlib.sha256(os.path.realpath(tr).encode("utf-8")).hexdigest()[:16]

        with tempfile.TemporaryDirectory() as isolated_tmp:
            env = {"TMPDIR": isolated_tmp}
            cpath = os.path.join(isolated_tmp, f"coord-turn-cache-{cache_key}.json")

            # Cold scan: 17 turns -> next turn 18 (silent) and cache populated
            r1, _ = self._run_hook_direct(
                "cadence-refresh.py",
                {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr},
                env_extra=env,
            )
            self.assertEqual(json.loads(r1.stdout), {})
            self.assertTrue(os.path.isfile(cpath))
            with open(cpath, "r", encoding="utf-8") as cf:
                c1 = json.load(cf)
            self.assertEqual(c1["turns"], 17)
            self.assertEqual(c1["byte_offset"], os.path.getsize(tr))
            self.assertEqual(c1["inode"], os.stat(tr).st_ino)

            # Append 2 more turns (now 19 -> next turn 20): incremental scan updates cache & fires Turn 20
            with open(tr, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "USER_INPUT", "content": "msg 16"}) + "\n")
                f.write(json.dumps({"type": "USER_INPUT", "content": "msg 17"}) + "\n")
            r2, _ = self._run_hook_direct(
                "cadence-refresh.py",
                {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr},
                env_extra=env,
            )
            msg2 = json.loads(r2.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Turn 20", msg2)
            with open(cpath, "r", encoding="utf-8") as cf:
                c2 = json.load(cf)
            self.assertEqual(c2["turns"], 19)
            self.assertEqual(c2["byte_offset"], os.path.getsize(tr))

            # Truncate/shrink file back to 5 turns: streaming fallback resets cache accurately
            with open(tr, "w", encoding="utf-8") as f:
                f.write(json.dumps({"type": "USER_INPUT", "content": "/project-coordinator go"}) + "\n")
                for i in range(4):
                    f.write(json.dumps({"type": "USER_INPUT", "content": f"short {i}"}) + "\n")
            r3, _ = self._run_hook_direct(
                "cadence-refresh.py",
                {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr},
                env_extra=env,
            )
            self.assertEqual(json.loads(r3.stdout), {})
            with open(cpath, "r", encoding="utf-8") as cf:
                c3 = json.load(cf)
            self.assertEqual(c3["turns"], 5)
            self.assertEqual(c3["byte_offset"], os.path.getsize(tr))



    def test_18_non_negotiables_and_post_compaction_refresh(self) -> None:
        inst = os.path.join(self.root, ".t3-project", "instructions.md")
        with open(inst, "w", encoding="utf-8") as f:
            f.write(
                "# Project Instructions\n\n"
                "## Non-Negotiables (Always Enforce)\n"
                "1. Always verify against the real live instance.\n"
                "2. Swarm broad multi-surface audits.\n\n"
                "## Goal\nShip clean software.\n"
            )
        r_dg, _ = self._run_hook_direct(
            "drift-guard.py",
            {"hookEventName": "SessionStart", "cwd": self.root},
        )
        dg_msg = json.loads(r_dg.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Project Non-Negotiables:", dg_msg)
        self.assertIn("Always verify against the real live instance.", dg_msg)

        tr = self.write_transcript([
            {"type": "USER_INPUT", "content": "/project-coordinator start"},
            {"type": "USER_INPUT", "content": "msg 1"},
            {"type": "USER_INPUT", "content": "msg 2"},
        ])
        with tempfile.TemporaryDirectory() as isolated_tmp:
            env = {"TMPDIR": isolated_tmp}
            r_pre, _ = self._run_hook_direct(
                "cadence-refresh.py",
                {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr},
                env_extra=env,
            )
            self.assertEqual(json.loads(r_pre.stdout), {})

            with open(tr, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "COMPACTION", "summary": "compacted history"}) + "\n")
                f.write(json.dumps({"type": "USER_INPUT", "content": "msg 3"}) + "\n")

            r_post, _ = self._run_hook_direct(
                "cadence-refresh.py",
                {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr},
                env_extra=env,
            )
            post_msg = json.loads(r_post.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Post-Compaction Ground-Truth Reset", post_msg)
            self.assertIn("Always verify against the real live instance.", post_msg)

            with open(tr, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "USER_INPUT", "content": "msg 4"}) + "\n")
            r_quiet, _ = self._run_hook_direct(
                "cadence-refresh.py",
                {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr},
                env_extra=env,
            )
            self.assertEqual(json.loads(r_quiet.stdout), {})

    def test_19_cadence_refresh_turn_10_and_brief_bloat_warning(self) -> None:
        mem = os.path.join(self.root, ".t3-project", "memory.md")
        with open(mem, "w", encoding="utf-8") as f:
            f.write("# Memory\n" + ("x" * 12000) + "\n")
        entries = [{"type": "USER_INPUT", "content": "/project-coordinator go"}] + [
            {"type": "USER_INPUT", "content": f"msg {i}"} for i in range(8)
        ]
        tr10 = self.write_transcript(entries)
        with tempfile.TemporaryDirectory() as isolated_tmp:
            r10, _ = self._run_hook_direct(
                "cadence-refresh.py",
                {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr10},
                env_extra={"TMPDIR": isolated_tmp},
            )
            msg = json.loads(r10.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Turn 10", msg)
            self.assertIn("Brief Bloat Warning", msg)


    def test_20_lossless_post_compaction_horizon_reset_and_false_positive_guard(self) -> None:
        inst = os.path.join(self.root, ".t3-project", "instructions.md")
        mem = os.path.join(self.root, ".t3-project", "memory.md")
        with open(inst, "w", encoding="utf-8") as f:
            f.write(
                "# Project Instructions\n\n"
                "## Non-Negotiables (Always Enforce)\n"
                "1. Never skip real-device proof.\n\n"
                "## Goal & Delivery\n"
                "- **Goal:** Build reliable ultra-long-horizon coordinator.\n"
            )
        with open(mem, "w", encoding="utf-8") as f:
            f.write("# Project Memory\n- Architecture invariant: SQLite WAL is single source of truth.\n")

        self.run_coord("workstream", "--name", "Core Engine", "--goal", "Zero-decay orchestration", "--next", "Ship horizon anchor")
        self.run_coord("add", "--id", "T-10", "--workstream", "Core Engine", "--title", "Pending decision on API", "--status", "waiting")
        self.run_coord("add", "--id", "T-11", "--workstream", "Core Engine", "--title", "Queued backlog item", "--status", "queued", "--blocked-by", "T-10")
        self.run_coord("note", "--author", "worker", "--topic", "pitfall", "--message", "Never parse full transcripts on every turn.")
        self.run_coord("lock", "shared-device", "--owner", "worker-1", "--task", "T-10")

        # Tool output merely mentioning CONTEXT_SUMMARY must NOT false-positive as a compaction
        tr = self.write_transcript([
            {"type": "USER_INPUT", "content": "/project-coordinator start"},
            {"type": "GENERIC", "content": "grep matched CONTEXT_SUMMARY in a source file"},
            {"type": "USER_INPUT", "content": "msg 2"},
        ])
        with tempfile.TemporaryDirectory() as isolated_tmp:
            env = {"TMPDIR": isolated_tmp}
            r_no_fp, _ = self._run_hook_direct(
                "cadence-refresh.py",
                {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr},
                env_extra=env,
            )
            self.assertEqual(json.loads(r_no_fp.stdout), {})

            # Real Antigravity CHECKPOINT compaction triggers full lossless disk Ground-Truth Reset
            with open(tr, "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "CHECKPOINT", "source": "SYSTEM", "content": "compacted"}) + "\n")
                f.write(json.dumps({"type": "USER_INPUT", "content": "continue"}) + "\n")

            r_reset, _ = self._run_hook_direct(
                "cadence-refresh.py",
                {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr},
                env_extra=env,
            )
            msg = json.loads(r_reset.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Post-Compaction Ground-Truth Reset", msg)
            self.assertIn("Build reliable ultra-long-horizon coordinator", msg)
            self.assertIn("Never skip real-device proof.", msg)
            self.assertIn("SQLite WAL is single source of truth.", msg)
            self.assertIn("Core Engine", msg)
            self.assertIn("Ship horizon anchor", msg)
            self.assertIn("T-10", msg)
            self.assertIn("T-11", msg)
            self.assertIn("shared-device (worker-1)", msg)
            self.assertIn("Never parse full transcripts on every turn.", msg)
            self.assertIn("Anti-telephone-game rule", msg)
            self.assertIn("NEVER ask or suggest starting a fresh Coordinator thread", msg)
            self.assertNotIn("Context-Rotation", msg)

    def test_21_ephemeral_note_auto_cleanup_and_prune(self) -> None:
        self.run_coord("workstream", "--name", "Active Stream", "--goal", "Live work", "--next", "Ship feature")
        self.run_coord("workstream", "--name", "Old Stream", "--goal", "Finished work", "--next", "Done")
        self.run_coord("add", "--id", "T-100", "--workstream", "Active Stream", "--title", "In flight", "--status", "working")
        self.run_coord("add", "--id", "T-101", "--workstream", "Old Stream", "--title", "Completed item", "--status", "working")

        # Sibling sub-agents post both ephemeral throwaway topics and durable pitfall/contract notes
        self.run_coord("note", "--author", "w1", "--task", "T-100", "--topic", "pr-100-sync", "--message", "Rebased API branch onto main")
        self.run_coord("note", "--author", "w2", "--task", "T-101", "--topic", "rev-101-status", "--message", "Ready for final check")
        self.run_coord("note", "--author", "w2", "--task", "T-101", "--topic", "pitfall", "--message", "Always isolate runtime socket dir")
        self.run_coord("note", "--author", "w3", "--topic", "throwaway-ping", "--message", "Unlinked temporary coordination note")
        for i in range(7):
            self.run_coord("announce", "--message", f"Announcement #{i}")

        # Completing T-101 auto-deletes its ephemeral note while keeping its durable pitfall note AND T-100's active ephemeral note
        self.run_coord("update", "T-101", "--status", "done", "--stage", "live")
        ctx_after_done = json.loads(self.run_coord("context", "--json").stdout)
        topics_after = {(n["task_id"], n["topic"]) for n in ctx_after_done["notes"]}
        self.assertNotIn(("T-101", "rev-101-status"), topics_after)
        self.assertIn(("T-101", "pitfall"), topics_after)
        self.assertIn(("T-100", "pr-100-sync"), topics_after)

        # Prune archives Old Stream (0 open tasks), prunes unlinked ephemeral note with --keep-hours 0, trims announcements to 5
        pr = json.loads(self.run_coord("prune", "--keep-hours", "0", "--keep-announce", "5", "--json").stdout)
        self.assertEqual(pr["archived_workstreams"], ["Old Stream"])
        self.assertEqual(pr["pruned_ephemeral_notes"], 1)
        self.assertEqual(pr["pruned_announcements"], 2)
        self.assertTrue(os.path.isfile(os.path.join(self.root, ".t3-project", "archive.md")))

        # Active task ephemeral note + durable pitfall still intact; board.md omits archived Old Stream
        ctx_final = json.loads(self.run_coord("context", "--json").stdout)
        topics_final = {(n["task_id"], n["topic"]) for n in ctx_final["notes"]}
        self.assertIn(("T-100", "pr-100-sync"), topics_final)
        self.assertIn(("T-101", "pitfall"), topics_final)
        self.assertNotIn(("", "throwaway-ping"), topics_final)
        self.assertEqual(len(ctx_final["announce"]), 5)
        with open(os.path.join(self.root, ".t3-project", "board.md"), "r", encoding="utf-8") as bf:
            board_txt = bf.read()
        ws_sec = board_txt.split("## Waiting on You")[0]
        self.assertIn("Active Stream", ws_sec)
        self.assertNotIn("| Old Stream |", ws_sec)

    def test_22_active_workstream_horizon_filtering_and_hygiene_trigger(self) -> None:
        # Seed 10 finished workstreams sorted alphabetically BEFORE "Zeta Active"
        for i in range(10):
            ws = f"Alpha Done {i:02d}"
            self.run_coord("workstream", "--name", ws, "--goal", f"Old goal {i}", "--next", "Old")
            self.run_coord("add", "--id", f"T-D{i}", "--workstream", ws, "--title", f"Done {i}", "--status", "done")
        self.run_coord("workstream", "--name", "Zeta Active", "--goal", "Current north star", "--next", "Ship Zeta")
        self.run_coord("add", "--id", "T-Z1", "--workstream", "Zeta Active", "--title", "Build Zeta", "--status", "working")

        # Before prune: health/digest flags hygiene_recommended due to >= 5 idle workstreams
        dg1 = json.loads(self.run_coord("digest", "--json").stdout)
        self.assertTrue(dg1["hygiene_recommended"])
        self.assertTrue(any("idle workstreams" in r for r in dg1["hygiene_reasons"]))

        # Even before prune, Horizon Refresh prioritizes Zeta Active (which has open tasks) over the 10 alphabetical finished ones!
        tr = self.write_transcript([
            {"type": "USER_INPUT", "content": "/project-coordinator start"},
            {"type": "CHECKPOINT", "source": "SYSTEM", "content": "compacted"},
            {"type": "USER_INPUT", "content": "continue"},
        ])
        with tempfile.TemporaryDirectory() as isolated_tmp:
            r_cr, _ = self._run_hook_direct(
                "cadence-refresh.py",
                {"hookEventName": "PreInvocation", "invocationNum": 0, "cwd": self.root, "transcriptPath": tr},
                env_extra={"TMPDIR": isolated_tmp},
            )
            msg = json.loads(r_cr.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Zeta Active", msg)
            self.assertIn("Ship Zeta", msg)

        # After prune + --mark-hygiene, archived streams disappear from Horizon Refresh & hygiene_recommended clears
        self.run_coord("prune", "--keep-hours", "0")
        self.run_coord("digest", "--mark-hygiene")
        dg2 = json.loads(self.run_coord("digest", "--json").stdout)
        self.assertFalse(dg2["hygiene_recommended"])

        r_dg, _ = self._run_hook_direct("drift-guard.py", {"hookEventName": "SessionStart", "cwd": self.root})
        dg_msg = json.loads(r_dg.stdout)["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Zeta Active", dg_msg)
        self.assertNotIn("Alpha Done 00", dg_msg)

if __name__ == "__main__":
    unittest.main()
