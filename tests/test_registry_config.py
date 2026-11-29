"""registry.py reads everything instance-specific from config/instance.json.

The manager's short name, the timezone and the board come from the file named by
env INSTANCE_CONFIG; the store lives in env REGISTRY_DIR. Every test uses a
temporary directory and a temporary config, so no real data is read or written.
Run from the repo root:

    python3 -m unittest discover -s tests -v
"""

import datetime
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from zoneinfo import ZoneInfo

REPO = pathlib.Path(__file__).resolve().parents[1]
REGISTRY = REPO / "registry" / "registry.py"
FIXTURE = REPO / "tests" / "fixtures" / "items.sample.jsonl"
PY = sys.executable


class ConfigSandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="registry-config-"))
        self.dir = self.tmp / "store"
        self.dir.mkdir()
        self.store = self.dir / "items.jsonl"
        shutil.copy2(FIXTURE, self.store)
        self.config = self.tmp / "instance.json"
        # A stub `gh` that only logs: if anything reaches for the board, the log says so.
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.gh_log = self.tmp / "gh.log"
        gh = self.bin / "gh"
        gh.write_text("#!/bin/sh\nprintf '%s\\n' \"$*\" >> '" + str(self.gh_log) + "'\necho '{}'\n",
                      encoding="utf-8")
        gh.chmod(0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_config(self, **cfg):
        self.config.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")

    def reg(self, *args, config=True, extra=None):
        env = {"PATH": str(self.bin), "HOME": str(self.tmp), "REGISTRY_DIR": str(self.dir),
               "INSTANCE_CONFIG": str(self.config if config else self.tmp / "absent.json")}
        env.update(extra or {})
        return subprocess.run([PY, str(REGISTRY), *args], capture_output=True, text=True,
                              cwd=str(self.tmp), env=env)

    def ok(self, *args, **kw):
        r = self.reg(*args, **kw)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r.stdout

    def row(self, wid):
        for line in self.store.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r["id"] == wid:
                return r
        self.fail(f"{wid} not in store")

    def gh_called(self):
        return self.gh_log.exists() and self.gh_log.read_text(encoding="utf-8").strip() != ""


class TestManagerName(ConfigSandbox):
    def test_missing_config_uses_neutral_name(self):
        self.ok("doc", "W4", "--where", "docs/agenda.md", "--review", config=False)
        self.assertEqual(self.row("W4")["who"], "менеджер — вичитка")
        r = self.reg("set", "W4", "--status", "done", config=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("зі слів менеджера", r.stderr)

    def test_placeholder_is_treated_as_unset(self):
        self.write_config(manager={"name": "{{MANAGER_NAME}}", "short": "{{MANAGER_SHORT}}"})
        self.ok("doc", "W4", "--where", "docs/agenda.md", "--review")
        self.assertEqual(self.row("W4")["who"], "менеджер — вичитка")
        self.assertNotIn("{{", self.reg("set", "W4", "--status", "done").stderr)

    def test_configured_short_name_is_used(self):
        self.write_config(manager={"name": "Тест Тестович", "short": "Тест"})
        self.ok("doc", "W4", "--where", "docs/agenda.md", "--review", "порядок денний")
        self.assertEqual(self.row("W4")["who"], "Тест — вичитка")
        self.assertEqual(self.row("W4")["status"], "open")
        # an item already on the manager keeps its `who`
        self.ok("set", "W7", "--who", "Тест — підпис")
        self.ok("doc", "W7", "--where", "docs/plan.md", "--review")
        self.assertEqual(self.row("W7")["who"], "Тест — підпис")
        r = self.reg("set", "W4", "--status", "done")
        self.assertIn("менеджера (Тест)", r.stderr)
        r = self.reg("rank", "W3=1")                         # W3 is waiting in the sample
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("на менеджері (Тест)", r.stderr)
        out = self.ok("dashboard", "--date", "2026-09-05")
        self.assertIn("РІШЕННЯ менеджера (Тест)", out)

    def test_review_queue_lists_queued_items(self):
        out = self.ok("review", config=False)
        self.assertIn("W5", out)                             # W5 is queued in the sample
        self.assertIn("docs/report-v1.md", out)
        self.ok("set", "W5", "--reviewed", config=False)
        self.assertNotIn("W5", self.ok("review", config=False))


class TestBoardSwitch(ConfigSandbox):
    def test_render_with_board_disabled_says_so_and_exits_zero(self):
        self.write_config(board={"enabled": False})
        before = self.store.read_bytes()
        r = self.reg("render")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("дошку вимкнено в config/instance.json", r.stdout)
        self.assertFalse(self.gh_called())
        self.assertEqual(self.store.read_bytes(), before)

    def test_render_with_missing_config_is_disabled(self):
        r = self.reg("render", config=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("дошку вимкнено", r.stdout)
        self.assertFalse(self.gh_called())

    def test_enabled_but_incomplete_board_fails_and_writes_nothing(self):
        self.write_config(board={"enabled": True, "project_id": "PROJECT_TEST"})
        before = self.store.read_bytes()
        r = self.reg("render")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("field_status", r.stderr)
        self.assertFalse(self.gh_called())
        self.assertEqual(self.store.read_bytes(), before)

    def test_archive_with_board_disabled_never_calls_the_board(self):
        self.write_config(board={"enabled": False})
        self.ok("set", "W5", "--on-board")
        self.ok("close", "W5")
        out = self.ok("archive")
        self.assertIn("2 закритих пунктів", out)             # W6 (sample) and W5
        self.assertFalse(self.gh_called())
        ids = {json.loads(l)["id"] for l in self.store.read_text(encoding="utf-8").splitlines()}
        self.assertNotIn("W5", ids)
        self.assertNotIn("W6", ids)
        archived = [json.loads(l) for f in (self.dir / "archive").glob("*.jsonl")
                    for l in f.read_text(encoding="utf-8").splitlines()]
        self.assertEqual({a["id"] for a in archived}, {"W5", "W6"})


class TestRules(ConfigSandbox):
    def test_due_move_needs_why(self):
        r = self.reg("set", "W1", "--due", "2026-09-09", config=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--why", r.stderr)
        self.assertEqual(self.row("W1")["due"], "2026-09-05")
        out = self.ok("set", "W1", "--due", "2026-09-09", "--why", "capacity", "--inferred", config=False)
        self.assertIn("why: capacity (inferred)", out)
        h = self.row("W1")["due_history"]
        self.assertEqual((h[-1]["from"], h[-1]["to"], h[-1]["why"], h[-1]["inferred"]),
                         ("2026-09-05", "2026-09-09", "capacity", True))
        self.ok("set", "W1", "--why", "external", config=False)  # the manager's word clears inferred
        self.assertNotIn("inferred", self.row("W1")["due_history"][-1])
        # first due date is not a move
        self.ok("set", "W4", "--due", "2026-09-20", config=False)
        self.assertNotIn("due_history", self.row("W4"))
        # scripts may set a default reason
        self.ok("set", "W1", "--due", "2026-09-12", config=False, extra={"REGISTRY_WHY_DEFAULT": "unknown"})
        self.assertEqual(self.row("W1")["due_history"][-1]["why"], "unknown")

    def test_done_only_through_close(self):
        r = self.reg("set", "W1", "--status", "done", config=False)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.row("W1")["status"], "open")
        self.ok("close", "W1", "--note", "зроблено", config=False)
        self.assertEqual(self.row("W1")["status"], "done")
        self.assertIsNone(self.row("W1")["today"])

    def test_waiting_leaves_the_day_order(self):
        out = self.ok("set", "W7", "--status", "waiting", "--who", "асистент", config=False)
        self.assertIn("знято з порядку дня", out)
        self.assertIsNone(self.row("W7")["today"])
        out = self.ok("today", config=False)
        self.assertIn("чекаємо на інших", out)
        tail = out.split("чекаємо на інших")[1]
        self.assertIn("W7", tail)

    def test_add_without_origin_says_unknown(self):
        out = self.ok("add", "--title", "Підготувати тези виступу", config=False)
        self.assertIn("origin: unknown", out)
        self.assertIn("спитати менеджера", out)
        self.assertEqual(self.row("W8")["origin"], "unknown")
        self.ok("add", "--title", "Нагадати про звіт", "--who", "асистент", "--origin", "self",
                config=False)
        self.assertEqual(self.row("W9")["status"], "waiting")

    def test_events_log_is_append_only_and_filterable(self):
        self.ok("event", "--channel", "slack", "--what", "запит на бриф", "--who", "асистент",
                "--w", "W1", config=False)
        self.ok("event", "--channel", "gmail", "--what", "розсилка", config=False)
        out = self.ok("events", "--w", "W1", config=False)
        self.assertIn("запит на бриф", out)
        self.assertNotIn("розсилка", out)
        self.assertEqual(len((self.dir / "events.jsonl").read_text(encoding="utf-8").splitlines()), 2)


class TestStoreAndTimezone(ConfigSandbox):
    def test_registry_dir_is_honoured(self):
        self.ok("add", "--title", "Перевірити каталог сховища", config=False)
        self.assertEqual(self.row("W8")["title"], "Перевірити каталог сховища")
        self.assertTrue((self.dir / "items.jsonl.lock").exists())

    def test_dates_follow_configured_timezone(self):
        # UTC+14 and UTC-12 are always on different calendar dates.
        for zone in ("Pacific/Kiritimati", "Etc/GMT+12"):
            self.write_config(timezone=zone)
            self.ok("add", "--title", f"пункт у поясі {zone}")
        rows = [json.loads(l) for l in self.store.read_text(encoding="utf-8").splitlines()]
        east, west = rows[-2]["created"], rows[-1]["created"]
        self.assertNotEqual(east, west)
        self.assertEqual(east, datetime.datetime.now(ZoneInfo("Pacific/Kiritimati")).date().isoformat())
        self.assertEqual(west, datetime.datetime.now(ZoneInfo("Etc/GMT+12")).date().isoformat())

    def test_broken_config_fails_loudly(self):
        self.config.write_text("{not json", encoding="utf-8")
        r = self.reg("list")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("конфіг", r.stderr)


if __name__ == "__main__":
    unittest.main()
