"""registry.py: exclusive lock around read-modify-write, atomic replace.

Every test points the registry at a temporary directory (env REGISTRY_DIR) and a
temporary config (env INSTANCE_CONFIG), so no real store is ever read or written.
The only data is the invented fixture tests/fixtures/items.sample.jsonl and
synthetic rows. Run from the repo root:

    python3 -m unittest discover -s tests -v
"""

import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parents[1]
REGISTRY = pathlib.Path(os.environ.get("REGISTRY_UNDER_TEST",
                                      REPO / "registry" / "registry.py"))
FIXTURE = REPO / "tests" / "fixtures" / "items.sample.jsonl"
PY = sys.executable


def synthetic_items(n):
    out = []
    for k in range(1, n + 1):
        out.append({"id": f"W{k}", "title": f"пункт {k} — «тест»", "status": "open",
                    "due": None, "today": None, "on_board": False, "who": None,
                    "source": None, "notes": [], "board_item": None,
                    "created": "2026-09-01"})
    return out


def plain_format(items):
    """One JSON object per line, UTF-8, "\\n" line ends — what save() writes."""
    return "\n".join(json.dumps(i, ensure_ascii=False) for i in items) + "\n"


class RegistrySandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="registry-test-"))
        self.dir = self.tmp / "registry"
        self.dir.mkdir()
        self.config = self.tmp / "instance.json"
        self.config.write_text(json.dumps({"manager": {"short": "{{MANAGER_SHORT}}"},
                                           "timezone": "Europe/Kyiv",
                                           "board": {"enabled": False}}), encoding="utf-8")
        self.env = dict(os.environ, REGISTRY_DIR=str(self.dir), INSTANCE_CONFIG=str(self.config))
        self.env.pop("REGISTRY_WHY_DEFAULT", None)
        self.store = self.dir / "items.jsonl"
        self.store.write_text(plain_format(synthetic_items(5)), encoding="utf-8")
        os.chmod(self.store, 0o644)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def reg(self, *args, env=None, **kw):
        e = dict(self.env, **(env or {}))
        return subprocess.run([PY, str(REGISTRY), *args],
                              capture_output=True, text=True, env=e, cwd=str(self.tmp), **kw)

    def popen(self, *args):
        return subprocess.Popen([PY, str(REGISTRY), *args], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, cwd=str(self.tmp), env=self.env)

    def items(self):
        return [json.loads(l) for l in self.store.read_text(encoding="utf-8").splitlines() if l]


class TestFormatUnchanged(RegistrySandbox):
    def test_save_is_byte_identical_on_sample(self):
        """load() → save() on the invented sample gives the same bytes back."""
        shutil.copy2(FIXTURE, self.store)          # copy; the fixture is never opened for write
        before = self.store.read_bytes()
        code = ("import sys; sys.path.insert(0, %r); import registry as r; "
                "r.save(r.load())" % str(REGISTRY.parent))
        subprocess.run([PY, "-c", code], check=True, cwd=str(self.tmp), env=self.env)
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(FIXTURE.read_bytes(), before)

    def test_mode_is_preserved(self):
        self.assertEqual(self.reg("note", "W1", "x").returncode, 0)
        self.assertEqual(self.store.stat().st_mode & 0o777, 0o644)

    def test_no_temp_file_left_after_success(self):
        self.assertEqual(self.reg("note", "W1", "x").returncode, 0)
        self.assertEqual([p.name for p in self.dir.glob(".*.tmp")], [])


class TestConcurrentWriters(RegistrySandbox):
    N = 16

    def test_two_concurrent_writers_both_land(self):
        """Two `add` at the same instant: both items exist afterwards."""
        procs = [self.popen("add", "--title", f"паралельний {k}") for k in range(2)]
        for p in procs:
            _, err = p.communicate()
            self.assertEqual(p.returncode, 0, err)
        titles = [i["title"] for i in self.items()]
        self.assertIn("паралельний 0", titles)
        self.assertIn("паралельний 1", titles)
        ids = [i["id"] for i in self.items()]
        self.assertEqual(len(ids), len(set(ids)), "duplicate W ids")

    def test_many_concurrent_writers_none_lost(self):
        """16 writers mixing `add` and `note`: every one of them is in the file."""
        procs = []
        for k in range(self.N):
            args = (["add", "--title", f"A{k}"] if k % 2 == 0
                    else ["note", f"W{1 + k % 5}", f"N{k}"])
            procs.append(self.popen(*args))
        for p in procs:
            _, err = p.communicate()
            self.assertEqual(p.returncode, 0, err)
        items = self.items()
        titles = {i["title"] for i in items}
        notes = {n["text"] for i in items for n in i.get("notes", [])}
        for k in range(self.N):
            if k % 2 == 0:
                self.assertIn(f"A{k}", titles)
            else:
                self.assertIn(f"N{k}", notes)
        self.assertEqual(len(items), 5 + self.N // 2)

    def test_lock_wait_times_out_loudly(self):
        """A writer that cannot get the lock fails and changes nothing."""
        holder = subprocess.Popen(
            [PY, "-c", "import fcntl,os,sys,time; fd=os.open(sys.argv[1], os.O_RDWR|os.O_CREAT);"
                       "fcntl.flock(fd, fcntl.LOCK_EX); print('held', flush=True); time.sleep(30)",
             str(self.dir / "items.jsonl.lock")], stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            before = self.store.read_bytes()
            t0 = time.monotonic()
            r = self.reg("add", "--title", "blocked", env={"REGISTRY_LOCK_WAIT": "0.5"})
            self.assertNotEqual(r.returncode, 0)
            self.assertLess(time.monotonic() - t0, 10)
            self.assertIn("зайнятий", r.stderr)
            self.assertEqual(self.store.read_bytes(), before)
            # readers do not take the lock and are not blocked
            self.assertEqual(self.reg("list", env={"REGISTRY_LOCK_WAIT": "0.5"}).returncode, 0)
        finally:
            holder.kill()
            holder.communicate()


class TestAtomicReplace(RegistrySandbox):
    def test_kill_mid_write_leaves_old_file_intact(self):
        """SIGKILL after the temp file is half written: items.jsonl is untouched.

        The child makes the write slow (it patches os.fsync to announce itself
        and sleep), so the kill lands between "bytes written to temp" and
        "rename". A plain write_text, killed the same way, leaves a truncated file.
        """
        before = self.store.read_bytes()
        code = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
import registry as r
real_fsync = os.fsync
def slow_fsync(fd):
    print("in-fsync", flush=True)
    time.sleep(30)
    real_fsync(fd)
os.fsync = slow_fsync
items = r.load()
for i in range(2000):
    items.append(r.blank(100 + i, "x" * 200))
r.save(items)
"""
        child = subprocess.Popen([PY, "-c", code, str(REGISTRY.parent)], stdout=subprocess.PIPE,
                                 text=True, cwd=str(self.tmp), env=self.env)
        self.assertEqual(child.stdout.readline().strip(), "in-fsync")
        tmp = list(self.dir.glob(".items.jsonl.*.tmp"))
        self.assertEqual(len(tmp), 1, "temp file should exist in the same directory")
        self.assertGreater(tmp[0].stat().st_size, len(before))
        os.kill(child.pid, signal.SIGKILL)
        child.communicate()
        self.assertEqual(self.store.read_bytes(), before)
        self.assertEqual(len(self.items()), 5)          # still parses, nothing lost
        # and the next writer works normally over the leftover temp file
        self.assertEqual(self.reg("note", "W2", "after-kill").returncode, 0)
        self.assertIn("after-kill", {n["text"] for i in self.items() for n in i["notes"]})

    def test_plain_writer_truncates_when_killed(self):
        """Control: a plain write_text, killed mid-write, corrupts the file.

        Demonstrates the failure the atomic replace removes. The kill lands while
        the plain writer is still writing, so the file on disk is a prefix of the
        new content and no longer the old content.
        """
        code = r"""
import io, pathlib, sys, time
p = pathlib.Path(sys.argv[1])
text = "".join('{"id": "W%d", "title": "%s"}\n' % (k, "y" * 500) for k in range(20000))
with p.open("w", encoding="utf-8") as fh:        # what Path.write_text does
    half = len(text) // 2 + 7                    # mid-line, as a real kill would be
    fh.write(text[:half]); fh.flush()
    print("half-written", flush=True)
    time.sleep(30)
    fh.write(text[half:])
"""
        child = subprocess.Popen([PY, "-c", code, str(self.store)], stdout=subprocess.PIPE,
                                 text=True)
        self.assertEqual(child.stdout.readline().strip(), "half-written")
        os.kill(child.pid, signal.SIGKILL)
        child.communicate()
        lines = self.store.read_text(encoding="utf-8").splitlines()
        self.assertNotIn('"пункт 1', self.store.read_text(encoding="utf-8"))  # old content gone
        with self.assertRaises(json.JSONDecodeError):
            json.loads(lines[-1])                                           # torn last line


if __name__ == "__main__":
    unittest.main()
