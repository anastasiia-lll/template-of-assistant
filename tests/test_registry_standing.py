"""Standing items: `standing` 0.0, 0.1… above the day's order.

Every test points the registry at a temporary directory (env REGISTRY_DIR) and a
temporary config (env INSTANCE_CONFIG) with synthetic data, so no real store is
ever read or written. Run from the repo root:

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

REPO = pathlib.Path(__file__).resolve().parents[1]
REGISTRY = REPO / "registry" / "registry.py"
PY = sys.executable
TODAY = datetime.date.today().isoformat()

# Invented board IDs: the render test runs against a stub `gh`, never a real board.
TEST_BOARD = {
    "enabled": True,
    "project_id": "PROJECT_TEST", "field_status": "FIELD_STATUS_TEST",
    "field_when": "FIELD_WHEN_TEST", "field_due": "FIELD_DUE_TEST",
    "status_options": {"new": "OPT_NEW", "open": "OPT_OPEN", "waiting": "OPT_WAITING", "done": "OPT_DONE"},
    "when_today": "OPT_WHEN_TODAY", "when_week": "OPT_WHEN_WEEK",
}


def item(k, **kw):
    """A row as rows look without the field: no `standing` key."""
    row = {"id": f"W{k}", "title": f"пункт {k}", "status": "open", "due": None, "today": None,
           "on_board": False, "who": None, "source": None, "notes": [], "board_item": None,
           "created": "2026-09-01"}
    row.update(kw)
    return row


class Sandbox(unittest.TestCase):
    board = {"enabled": False}

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="registry-standing-"))
        self.dir = self.tmp / "registry"
        self.dir.mkdir()
        self.config = self.tmp / "instance.json"
        self.write_config(self.board)
        self.env = dict(os.environ, REGISTRY_DIR=str(self.dir), INSTANCE_CONFIG=str(self.config))
        self.env.pop("REGISTRY_WHY_DEFAULT", None)
        self.store = self.dir / "items.jsonl"
        # W1..W14 ordinary; W20 review and W21 mail, ranked 4 and 5 before they become standing.
        rows = [item(k) for k in range(1, 15)]
        rows += [item(20, title="Вичитка чернеток", today=4), item(21, title="Пошта — щодня", today=5)]
        rows += [item(30, title="чекаємо на партнера", status="waiting", who="партнер")]
        self.write(rows)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_config(self, board):
        self.config.write_text(json.dumps({"manager": {"name": "{{MANAGER_NAME}}",
                                                       "short": "{{MANAGER_SHORT}}"},
                                           "timezone": "Europe/Kyiv", "board": board},
                                          ensure_ascii=False), encoding="utf-8")

    def write(self, rows):
        self.store.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                              encoding="utf-8")

    def reg(self, *args, env=None):
        return subprocess.run([PY, str(REGISTRY), *args], capture_output=True, text=True,
                              cwd=str(self.tmp), env=env or self.env)

    def ok(self, *args):
        r = self.reg(*args)
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        return r.stdout

    def row(self, wid):
        for line in self.store.read_text(encoding="utf-8").splitlines():
            r = json.loads(line)
            if r["id"] == wid:
                return r
        self.fail(f"{wid} not in store")

    def make_standing(self):
        self.ok("set", "W20", "--standing", "0.0")
        self.ok("set", "W21", "--standing", "0.1")


class TestOldRows(Sandbox):
    """Rows without the field behave exactly as before."""

    def test_today_and_rank_unchanged_without_standing(self):
        out = self.ok("rank", "W3=1", "W1=2", "W2=11")
        lines = [l for l in out.splitlines() if l.strip()]
        self.assertIn("W3 [open] день:1", lines[0])
        self.assertIn("W1 [open] день:2", lines[1])
        self.assertIn("W2 [open] день:11", lines[2])
        self.assertIn("чекаємо на інших (1)", lines[3])
        self.assertIsNone(self.row("W20")["today"])          # not named → cleared, as always
        self.assertNotIn("standing", self.row("W20"))         # the field is never added by rank
        self.assertNotIn("standing", self.row("W1"))

    def test_close_and_waiting_work_on_ordinary_items(self):
        self.ok("set", "W1", "--status", "waiting", "--who", "асистент")
        self.ok("close", "W2", "--note", "готово")
        self.assertEqual(self.row("W1")["status"], "waiting")
        self.assertEqual(self.row("W2")["status"], "done")
        self.assertNotIn("standing", self.row("W2"))

    def test_dashboard_without_standing_has_no_standing_block(self):
        self.ok("rank", "W1=1")
        out = self.ok("dashboard", "--date", TODAY)
        self.assertNotIn("Постійні", out)
        self.assertIn("### Ешелон 1", out)


class TestStanding(Sandbox):
    def test_set_standing_clears_today_and_shows_label(self):
        out = self.ok("set", "W20", "--standing", "0.0")
        self.assertIn("день:0.0", out)
        self.assertIn("знято місце 4", out)
        self.assertEqual(self.row("W20")["standing"], 0.0)
        self.assertIsNone(self.row("W20")["today"])
        self.assertIn("день:0.1", self.ok("set", "W21", "--standing", "0.1"))

    def test_today_prints_standing_first_then_order_then_waiting(self):
        self.make_standing()
        out = self.ok("rank", "W5=1", "W6=2", "W7=11")
        ids = [l.split("[")[0].split()[-1] for l in out.splitlines() if "[" in l]
        self.assertEqual(ids, ["W20", "W21", "W5", "W6", "W7", "W30"])
        self.assertIn("день:0.0", out.splitlines()[0])
        self.assertIn("день:0.1", out.splitlines()[1])

    def test_order_of_standing_is_by_number_not_by_id(self):
        self.ok("set", "W21", "--standing", "0.0")
        self.ok("set", "W20", "--standing", "0.1")
        out = self.ok("today")
        self.assertLess(out.index("W21"), out.index("W20"))

    def test_rank_does_not_clear_standing(self):
        self.make_standing()
        self.ok("rank", "W1=1")
        self.ok("rank", "W2=1", "W3=2")
        self.assertEqual(self.row("W20")["standing"], 0.0)
        self.assertEqual(self.row("W21")["standing"], 0.1)
        self.assertIsNone(self.row("W20")["today"])

    def test_rank_refuses_standing_item_and_changes_nothing(self):
        self.make_standing()
        self.ok("rank", "W1=1", "W2=2")
        r = self.reg("rank", "W3=1", "W20=2")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("постійний пункт", r.stderr)
        self.assertIn("--no-standing", r.stderr)
        self.assertEqual(self.row("W1")["today"], 1)           # the old order survived the refusal
        self.assertIsNone(self.row("W3")["today"])

    def test_waiting_refused(self):
        self.make_standing()
        r = self.reg("set", "W20", "--status", "waiting", "--who", "партнер")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("постійний пункт", r.stderr)
        self.assertEqual(self.row("W20")["status"], "open")
        self.assertIsNone(self.row("W20")["who"])

    def test_waiting_item_cannot_become_standing(self):
        r = self.reg("set", "W30", "--standing", "0.2")
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("standing", self.row("W30"))

    def test_close_refused_without_force(self):
        self.make_standing()
        r = self.reg("close", "W21", "--note", "x")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--force-standing", r.stderr)
        self.assertEqual(self.row("W21")["status"], "open")
        self.assertEqual(self.row("W21")["notes"], [])
        self.ok("close", "W21", "--force-standing", "--note", "пряме слово менеджера")
        self.assertEqual(self.row("W21")["status"], "done")
        self.assertNotIn("standing", self.row("W21"))

    def test_no_standing_makes_it_ordinary_again(self):
        self.make_standing()
        self.ok("set", "W20", "--no-standing")
        self.assertNotIn("standing", self.row("W20"))
        self.ok("rank", "W20=1")
        self.assertEqual(self.row("W20")["today"], 1)

    def test_bad_and_duplicate_numbers_refused(self):
        self.ok("set", "W20", "--standing", "0.0")
        for bad in ("1", "2.5", "-0.1", "abc"):
            r = self.reg("set", "W21", f"--standing={bad}")
            self.assertNotEqual(r.returncode, 0, bad)
        r = self.reg("set", "W21", "--standing", "0.0")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("W20", r.stderr)
        self.assertNotIn("standing", self.row("W21"))

    def test_note_still_works(self):
        self.make_standing()
        self.ok("note", "W20", "вичитка — так")
        self.assertEqual(len(self.row("W20")["notes"]), 1)
        self.assertEqual(self.row("W20")["standing"], 0.0)

    def test_standing_row_that_also_carries_today_is_shown_once(self):
        """A hand-made row with both fields is a standing item, not a ranked one."""
        rows = [item(k, today=k) for k in range(1, 11)]
        rows += [item(20, standing=0.0, today=4), item(21, standing=0.1)]
        self.write(rows)
        out = self.ok("today")
        self.assertIn("W20 [open] день:0.0", out)
        self.assertEqual(out.count("W20"), 1)


class TestRendersAndCounts(Sandbox):
    def full_day(self):
        """Ten ranked in echelon 1, two in echelon 2, two standing."""
        self.make_standing()
        pairs = [f"W{k}={k}" for k in range(1, 11)] + ["W11=11", "W12=12"]
        self.ok("rank", *pairs)

    def test_dashboard_sample(self):
        self.make_standing()
        self.ok("rank", "W1=1", "W2=2", "W3=11")
        out = self.ok("dashboard", "--date", "2026-10-10")
        lines = out.splitlines()
        self.assertEqual(lines[0], "## 📅 Сьогодні, 10.10 (сб)")
        i_st = lines.index("### Постійні — щодня, поза порядком дня і лімітом")
        i_e1 = lines.index("### Ешелон 1")
        i_e2 = lines.index("### Ешелон 2 — якщо буде час (без ліміту, без цілі)")
        self.assertLess(i_st, i_e1)
        self.assertLess(i_e1, i_e2)
        self.assertEqual(lines[i_st + 2], "0.0. [ ] **Вичитка чернеток**  ")
        self.assertEqual(lines[i_st + 3], "       W20")
        self.assertEqual(lines[i_st + 5], "0.1. [ ] **Пошта — щодня**  ")
        self.assertEqual(lines[i_st + 6], "       W21")
        self.assertEqual(lines[i_e1 + 2], "1. [ ] **пункт 1**  ")
        self.assertEqual(lines[i_e2 + 2], "11. [ ] **пункт 3**  ")
        self.assertIn("### ⌛ Чекаємо на інших", lines)
        # standing lines appear once, and only above echelon 1
        self.assertEqual(out.count("Вичитка чернеток"), 1)

    def test_snapshot_and_stats_count_ranked_only(self):
        self.full_day()
        daily = self.dir / "daily.jsonl"
        daily.write_text(json.dumps({"date": "2026-10-09", "open_end": 17, "added": 0, "closed": 0,
                                     "mine": 16, "waiting": 1, "overdue": 0, "ranked": 9}) + "\n",
                         encoding="utf-8")                      # an old row, no `standing`
        out = self.ok("snapshot")
        self.assertIn("порядок дня 12 · постійних 2", out)
        rows = [json.loads(l) for l in daily.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows[0], {"date": "2026-10-09", "open_end": 17, "added": 0, "closed": 0,
                                   "mine": 16, "waiting": 1, "overdue": 0, "ranked": 9})
        self.assertEqual(rows[-1]["ranked"], 12)
        self.assertEqual(rows[-1]["standing"], 2)
        st = json.loads(self.ok("stats", "--json"))
        self.assertEqual((st["ranked"], st["standing"]), (12, 2))

    def test_list_and_show_carry_the_field(self):
        self.make_standing()
        self.assertIn("день:0.0", self.ok("list"))
        self.assertEqual(json.loads(self.ok("show", "W21"))["standing"], 0.1)


class TestRenderWithBoard(Sandbox):
    board = TEST_BOARD

    def test_render_puts_standing_card_in_today(self):
        """`render` with a stub `gh`: PATH holds ONLY the stub, so no real board can be reached."""
        stub = self.tmp / "bin"
        stub.mkdir()
        log = self.tmp / "gh.log"
        gh = stub / "gh"
        gh.write_text("#!/bin/sh\nprintf '%s\\n' \"$*\" >> '" + str(log) + "'\n"
                      "echo '{\"data\":{\"addProjectV2DraftIssue\":{\"projectItem\":{\"id\":\"CARD_NEW\"}}}}'\n",
                      encoding="utf-8")
        gh.chmod(0o755)
        self.write([item(1, on_board=True, board_item="CARD_PLAIN"),
                    item(2, on_board=True, board_item="CARD_RANKED", today=1),
                    item(20, on_board=True, board_item="CARD_STANDING", standing=0.0),
                    item(21, on_board=True, due="2026-11-01")])
        env = {"PATH": str(stub), "HOME": str(self.tmp),
               "REGISTRY_DIR": str(self.dir), "INSTANCE_CONFIG": str(self.config)}
        r = self.reg("render", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = log.read_text(encoding="utf-8")
        b = self.board
        today_opt, week_opt, when_field = b["when_today"], b["when_week"], b["field_when"]

        def when_of(card):
            line = [l for l in calls.splitlines() if card in l and when_field in l]
            self.assertEqual(len(line), 1, calls)
            return today_opt if today_opt in line[0] else week_opt if week_opt in line[0] else None

        self.assertEqual(when_of("CARD_STANDING"), today_opt)
        self.assertEqual(when_of("CARD_RANKED"), today_opt)
        self.assertEqual(when_of("CARD_PLAIN"), week_opt)
        # a new card was created in the configured project and its id written back
        self.assertIn(f'projectId:"{b["project_id"]}",title:"W21 · пункт 21"', calls)
        self.assertEqual(self.row("W21")["board_item"], "CARD_NEW")
        self.assertIn(b["field_due"], calls)
        self.assertIn(b["status_options"]["open"], calls)


if __name__ == "__main__":
    unittest.main()
