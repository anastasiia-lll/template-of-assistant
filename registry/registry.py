#!/usr/bin/env python3
"""The work registry — one object, `W<N>`, and nothing else.

The rules for people are in `registry/README.md`. What this docstring says is
why the shape is what it is.

**One object.** A card on the board, a deadline, a priority for today and a
"waiting on someone" line are not four kinds of thing. They are one work item
with four fields — `on_board`, `due`, `today`, `who` — that switch on and off
independently. Keeping them in separate lists means the same piece of work ends
up in several places under different numbers, and the copies drift apart.

**The registry is the source; the dashboard, the board and the handoff are
renders.** People who edit the board through its web UI would have their field
edits overwritten by the next render, so their input comes as comments and
issues instead. There is no two-way sync, by design.

**Storage is one JSONL file, read by a human in a diff.** No server, no schema
migration, no SQLite, no dependencies. One item per line so a diff shows exactly
which item changed.

    registry.py add --title "..." [--who X] [--due YYYY-MM-DD] [--source "..."]
                    --origin new-ask|reply-chain|detected|backlog|self|base-build|unknown
                    [--horizon long|normal] [--inferred]
    registry.py list [--status S] [--all]     open items; --all includes done
    registry.py today                         today's ranked items, in order
    registry.py due [DATE]                    due on or before DATE (default today)
    registry.py waiting                       what is waiting on other people
    registry.py show W12
    registry.py set W12 --status waiting --who "Партнер" --due 2026-09-01 --why external
    registry.py set W12 --due 2026-10-08 --why capacity --inferred   перенос строку з причиною
    registry.py set W12 --why capacity        виправити причину останнього переносу (знімає inferred)
    registry.py set W12 --origin detected     виправити походження (знімає inferred)
    registry.py set W12 --horizon long        запланована багатотижнева робота
    registry.py rank W12=1 W7=2 ...           set the day's order; clears the rest
    registry.py set W12 --standing 0.0        постійний пункт: над порядком дня, поза лімітом
    registry.py set W12 --no-standing         зняти «постійний»
    registry.py close W12 --force-standing    закрити постійний пункт (лише зі слів менеджера)
    registry.py note W12 "..."                append a dated note
    registry.py close W12 --note "..."        status=done, keeps the row
    registry.py doc W12 --where URL [--review]  attach a document; --review queues it
    registry.py review                        the manager's review/approval queue
    registry.py render [--id W12]             mirror `on_board` items onto the board
    registry.py dashboard [--echelon 10]      the dated block for 00-dashboard.md
    registry.py event --channel X --what "..." [--who Y] [--w W12]
    registry.py events [--w W12] [--since DATE]
    registry.py stats | snapshot | backfill   day counters (daily.jsonl)
    registry.py archive                       move done items to archive/YYYY-MM.jsonl

Configuration comes from `config/instance.json` (env `INSTANCE_CONFIG` overrides
the path): the manager's short name, the timezone, and the optional GitHub
Projects board. The store lives next to this file (env `REGISTRY_DIR` overrides
the directory). Dates are local to the configured timezone (default
Europe/Kyiv); `today`/`tomorrow` are accepted wherever a date is.

**Three optional fields** answer three questions: is the system producing more
work than it closes, which work is meant to be long, and which deadlines move for
lack of time. Old rows without them load and render unchanged; absent means
"not recorded".

- `origin` — why the item exists: new-ask, reply-chain (induced by an exchange
  that just happened), detected (the agent surfaced something older that would
  have gone silent), backlog (re-recorded old work, triage carry-over,
  duplicates), self, base-build (work on the system itself), unknown.
  `origin_inferred: true` when an agent set it from context.
- `horizon` — "long" for planned multi-week work with a planned end; absent =
  normal. `horizon_inferred: true` likewise.
- `due_history` — append-only list of due moves [{when, from, to, why, inferred?}],
  why in external | capacity | correction | merge | unknown. Changing an existing
  due date without `--why` is refused (scripts pass `--why unknown` or set
  REGISTRY_WHY_DEFAULT=unknown). Setting a first due date is not a move.
  "capacity" is a health signal; "external" is not.

Inferred values are never silent: add/set print them, e.g.
`W12 строк 05.10 → 08.10 · why: capacity (inferred)`, so the manager corrects
in one word. An explicit word (the same flag without `--inferred`) overrides and
clears it. `status: done` is NEVER set by inference — only on the manager's
word, the same rule the board follows.

**Standing items.** Optional field `standing`, a number from 0 up to but not
including 1 (0.0, 0.1, 0.2…). A standing item is daily and never closes; it is
shown above the day's order in every render, in order of `standing`, and is not
part of the order: it never has `today`, `rank` neither sets nor clears
`standing` and refuses to rank such an item, and the cap of ten counts ranked
items only. It cannot be `waiting`, and `close` refuses it without
`--force-standing`. Old rows without the field are ordinary items.
"""

import argparse
import contextlib
import fcntl
import json
import os
import pathlib
import sys
import tempfile
import time
from datetime import date, datetime, timedelta

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent


def die(msg, code=1):
    print(msg, file=sys.stderr)
    sys.exit(code)


# --------------------------------------------------------------------------
# configuration — read once, at import
#
# Nothing in this file names a person or a board. The manager's short name, the
# timezone and the board IDs all come from config/instance.json. A missing file
# is not an error: the defaults are a neutral name, Europe/Kyiv, board off.


def _unset(v):
    """Empty, or still the template's `{{PLACEHOLDER}}`."""
    if v is None:
        return True
    if isinstance(v, str):
        s = v.strip()
        return not s or (s.startswith("{{") and s.endswith("}}"))
    return False


def load_config():
    path = pathlib.Path(os.environ.get("INSTANCE_CONFIG") or REPO / "config" / "instance.json")
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        die(f"не вдалося прочитати конфіг {path}: {e}")
    return cfg if isinstance(cfg, dict) else {}


CONFIG = load_config()


def _section(name):
    v = CONFIG.get(name)
    return v if isinstance(v, dict) else {}


_short = _section("manager").get("short")
MANAGER = "менеджер" if _unset(_short) else str(_short).strip()
# The name itself is never declined: Ukrainian case endings of an arbitrary name
# cannot be generated safely, so the role word carries the case.
MGR_GEN = "менеджера" if MANAGER == "менеджер" else f"менеджера ({MANAGER})"
MGR_LOC = "на менеджері" if MANAGER == "менеджер" else f"на менеджері ({MANAGER})"


def _zone():
    name = CONFIG.get("timezone")
    name = "Europe/Kyiv" if _unset(name) else str(name).strip()
    try:
        from zoneinfo import ZoneInfo
    except ImportError:                       # very old Python: system local time
        return None
    for candidate in (name, "Europe/Kyiv"):
        try:
            return ZoneInfo(candidate)
        except Exception:
            continue
    return None


TZ = _zone()


def now_local():
    """Wall-clock time in the instance's timezone, naive (as stored in the file)."""
    return datetime.now(TZ).replace(tzinfo=None) if TZ else datetime.now()


def today_local():
    return now_local().date()


def stamp_now():
    return now_local().strftime("%Y-%m-%d %H:%M")


# --------------------------------------------------------------------------
# store

STORE_DIR = pathlib.Path(os.environ.get("REGISTRY_DIR") or HERE)
STORE = STORE_DIR / "items.jsonl"
EVENTS = STORE_DIR / "events.jsonl"
ARCHIVE = STORE_DIR / "archive"
DAILY = STORE_DIR / "daily.jsonl"
# One lock for every writer of this directory: items, archive, events, daily.
# Lives next to items.jsonl; never deleted (unlinking a lock file races).
LOCK = STORE_DIR / "items.jsonl.lock"
LOCK_WAIT = float(os.environ.get("REGISTRY_LOCK_WAIT", "300"))  # seconds

# The board is a RENDER of this file, never a second source. People who edit the
# board through the web UI have field edits overwritten by a render, by design —
# their input arrives as comments and issues instead. There is no two-way sync.
# Off unless config/instance.json → board.enabled is true.
BOARD_CFG = _section("board")
BOARD_ON = BOARD_CFG.get("enabled") is True
BOARD_OFF_MSG = "дошку вимкнено в config/instance.json (board.enabled = false) — нічого не зроблено"

STATUSES = ("new", "open", "waiting", "done")
ORIGINS = ("new-ask", "reply-chain", "detected", "backlog", "self", "base-build", "unknown")
HORIZONS = ("long", "normal")
WHYS = ("external", "capacity", "correction", "merge", "unknown")
DAY_CAP = 10   # echelon 1 = the day's order, up to ten; places 11+ are echelon 2


def board():
    """The board IDs from config. Called only when the board is enabled.

    An enabled board with a missing ID fails loudly before anything is written:
    a half-configured board would create cards it can never update.
    """
    opts = BOARD_CFG.get("status_options") if isinstance(BOARD_CFG.get("status_options"), dict) else {}
    b = {
        "project": BOARD_CFG.get("project_id"),
        "f_status": BOARD_CFG.get("field_status"),
        "f_when": BOARD_CFG.get("field_when"),
        "f_due": BOARD_CFG.get("field_due"),
        "when_today": BOARD_CFG.get("when_today"),
        "when_week": BOARD_CFG.get("when_week"),
        "status_opt": {s: opts.get(s) for s in STATUSES},
    }
    missing = [k for k in ("project_id", "field_status", "field_when", "when_today", "when_week")
               if _unset(BOARD_CFG.get(k))]
    missing += [f"status_options.{s}" for s in STATUSES if _unset(opts.get(s))]
    if missing:
        die("дошку ввімкнено, але в config/instance.json → board бракує: "
            + ", ".join(missing) + ". Нічого не записано.")
    if _unset(b["f_due"]):
        b["f_due"] = None            # optional: without it the deadline is not mirrored
    return b


def load():
    if not STORE.exists():
        return []
    out = []
    for line in STORE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            out.append(json.loads(line))
    return out


def save(items):
    STORE.parent.mkdir(parents=True, exist_ok=True)
    items = sorted(items, key=lambda i: num(i["id"]))
    atomic_write(STORE,
                 "\n".join(json.dumps(i, ensure_ascii=False) for i in items) + "\n")


# --------------------------------------------------------------------------
# concurrency
#
# Without a lock, two writers at once (two sessions, two agents) each load the
# whole file, change it in memory and write it back: the second save silently
# erases the first one's change. Without an atomic replace, a kill in the middle
# of a write leaves a truncated items.jsonl.
#
# So: every command that writes holds an exclusive flock on LOCK for its whole
# read-modify-write, and every rewrite goes to a temp file in the same
# directory, is fsynced, and replaces the original in one rename. A reader sees
# the old file or the new one, never half of either. The bytes written are plain
# UTF-8 with "\n" line ends.


def atomic_write(path, text):
    """Replace `path` with `text` in one rename; never leave it half-written."""
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8")
    try:
        mode = path.stat().st_mode & 0o777
    except FileNotFoundError:
        mode = 0o666 & ~_umask()
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)          # mkstemp makes 0600; keep the file's own mode
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    # The rename itself lives in the directory; make it durable too.
    with contextlib.suppress(OSError):
        dfd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)


def _umask():
    m = os.umask(0)
    os.umask(m)
    return m


@contextlib.contextmanager
def locked(wait=None):
    """Exclusive lock over the registry for one whole read-modify-write.

    Waits up to `wait` seconds (REGISTRY_LOCK_WAIT, default 300) and then fails
    loudly rather than hang an unattended run behind a stuck writer.
    """
    wait = LOCK_WAIT if wait is None else wait
    LOCK.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(LOCK), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    die(f"реєстр зайнятий іншим записом понад {wait:g} с "
                        f"({LOCK}) — нічого не записано, повтори пізніше")
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)                 # closing the descriptor releases the flock


# Commands that change a file in this directory. Everything else only reads,
# and atomic_write guarantees a reader a whole file without taking the lock.
WRITERS = {"add", "set", "rank", "note", "close", "doc", "archive",
           "event", "render", "snapshot", "backfill"}


def num(wid):
    return int(str(wid).lstrip("Ww"))


def wid(n):
    return f"W{n}"


def norm_id(s):
    s = str(s).strip()
    if not s:
        die("порожній ідентифікатор")
    try:
        return wid(num(s))
    except ValueError:
        die(f"{s!r} — не схоже на номер пункту (очікую W12 або 12)")


def parse_date(value):
    if value is None:
        return None
    v = value.strip().lower()
    if v in ("", "none", "-", "later", "пізніше"):
        return None
    if v in ("today", "сьогодні"):
        return today_local().isoformat()
    if v in ("tomorrow", "завтра"):
        return (today_local() + timedelta(days=1)).isoformat()
    try:
        date.fromisoformat(v)
    except ValueError:
        die(f"дата {value!r} не схожа на YYYY-MM-DD (або today / tomorrow)")
    return v


def find(items, ident):
    ident = norm_id(ident)
    for i in items:
        if i["id"] == ident:
            return i
    die(f"{ident} — такого пункту немає")


def blank(n, title):
    return {
        "id": wid(n),
        "title": title,
        "status": "new",
        "due": None,
        "today": None,
        "on_board": False,
        "who": None,
        "source": None,
        "notes": [],
        "board_item": None,
        "created": today_local().isoformat(),
    }


def overdue_mark(item, today=None):
    today = today or today_local().isoformat()
    if item.get("due") and item["status"] != "done":
        if item["due"] < today:
            return "🔴"
        if item["due"] == today:
            return "⚠️"
    return "  "


def is_standing(item):
    """A standing item. 0.0 is a value, so test for None, not truth."""
    return item.get("standing") is not None


def st_label(item):
    """0.0 → «0.0», 0.1 → «0.1», 0.25 → «0.25»: always at least one decimal."""
    t = f"{float(item['standing']):.2f}".rstrip("0")
    return t + "0" if t.endswith(".") else t


def standing_items(items):
    """Open standing items in order of `standing`. Shown above the day's order."""
    return sorted([i for i in items if is_standing(i) and i["status"] != "done"],
                  key=lambda i: (float(i["standing"]), num(i["id"])))


def ranked_items(items):
    """The day's order: what has `today`, is on the manager, and is not standing."""
    return sorted([i for i in items if i.get("today") and i["status"] not in ("done", "waiting")
                   and not is_standing(i)], key=lambda i: i["today"])


def waiting_items(items):
    return sorted([i for i in items if i["status"] == "waiting"],
                  key=lambda i: (i.get("who") or "яяя", num(i["id"])))


def parse_standing(value):
    try:
        v = float(str(value).replace(",", "."))
    except ValueError:
        die(f"--standing очікує число на кшталт 0.0 або 0.1, отримав {value!r}")
    if not (0 <= v < 1):
        die(f"--standing має бути від 0.0 до 0.99 (категорія над порядком дня, місця якого починаються з 1), "
            f"отримав {value!r}")
    return round(v, 2)


def fmt(item, today=None):
    parts = [f"{overdue_mark(item, today)} {item['id']:>5}"]
    parts.append(f"[{item['status']}]")
    if is_standing(item):
        parts.append(f"день:{st_label(item)}")
    elif item.get("today"):
        parts.append(f"день:{item['today']}")
    if item.get("due"):
        parts.append(item["due"])
    if item.get("who"):
        parts.append(f"← {item['who']}")
    if item.get("on_board"):
        parts.append("дошка")
    if item.get("review"):
        parts.append("📝 на вичитку")
    if item.get("horizon") == "long":
        parts.append("довге")
    return " ".join(parts) + f"  {item['title']}"


def ddmm(d):
    return f"{d[8:10]}.{d[5:7]}" if d else "—"


def tag(value, inferred):
    return f"{value} (inferred)" if inferred else value


def set_flagged(it, field, value, inferred):
    """Set origin/horizon; an explicit word clears the inferred flag."""
    it[field] = value
    if inferred:
        it[f"{field}_inferred"] = True
    else:
        it.pop(f"{field}_inferred", None)


# --------------------------------------------------------------------------


def cmd_add(args):
    items = load()
    n = max((num(i["id"]) for i in items), default=0) + 1
    it = blank(n, args.title)
    it["who"] = args.who
    it["due"] = parse_date(args.due)
    it["source"] = args.source
    it["on_board"] = bool(args.on_board)
    if args.status:
        it["status"] = args.status
    elif args.who:
        it["status"] = "waiting"
    # Origin is always written: without --origin it is "unknown", and that is
    # said out loud so the manager can name it in one word.
    set_flagged(it, "origin", args.origin or "unknown", args.inferred and bool(args.origin))
    if args.horizon:
        set_flagged(it, "horizon", args.horizon, args.inferred)
    items.append(it)
    save(items)
    print(fmt(it))
    extra = f"  ↳ origin: {tag(it['origin'], it.get('origin_inferred'))}"
    if it.get("horizon"):
        extra += f" · horizon: {tag(it['horizon'], it.get('horizon_inferred'))}"
    if it["origin"] == "unknown":
        extra += f" — походження не названо: спитати {MGR_GEN} одним словом"
    print(extra)
    return 0


def cmd_list(args):
    items = load()
    today = today_local().isoformat()
    rows = [i for i in items if args.all or i["status"] != "done"]
    if args.status:
        rows = [i for i in rows if i["status"] == args.status]
    rows.sort(key=lambda i: (i.get("due") or "9999", num(i["id"])))
    for i in rows:
        print(fmt(i, today))
    opened = len([i for i in items if i["status"] != "done"])
    late = len([i for i in items if i["status"] != "done"
                and i.get("due") and i["due"] < today])
    print(f"\n{len(rows)} показано · {opened} відкритих · {late} прострочених")
    return 0


def cmd_today(args):
    """The day's order, and it holds only what the ball is on the manager for.

    A `waiting` item is not work the manager can do today — the ball is with a
    named person — so ranking it among the things that will actually be touched
    makes the day look longer than it is and buries the real order. `waiting`
    prints as its own section, unranked, below the order.
    """
    all_open = [i for i in load() if i["status"] != "done"]
    mine = ranked_items(all_open)
    waiting = waiting_items(all_open)
    # Standing items first, above the day's order; they do not count toward the cap.
    for i in standing_items(all_open):
        print(fmt(i))
    for i in mine:
        print(fmt(i))
    if not mine:
        print("порядок дня не встановлено — /open-day його ще не писав")
    if waiting:
        print(f"\n— чекаємо на інших ({len(waiting)}), у порядок дня не входить —")
        for i in waiting:
            print(fmt(i))
    return 0


def cmd_due(args):
    when = parse_date(args.date or "today")
    items = [i for i in load()
             if i["status"] != "done" and i.get("due") and i["due"] <= when]
    items.sort(key=lambda i: i["due"])
    for i in items:
        print(fmt(i, when))
    print(f"\n{len(items)} на {when} або раніше")
    return 0


def cmd_waiting(args):
    items = [i for i in load() if i["status"] == "waiting"]
    items.sort(key=lambda i: (i.get("due") or "9999", num(i["id"])))
    for i in items:
        print(fmt(i))
    print(f"\n{len(items)} чекають на інших")
    return 0


def cmd_show(args):
    it = find(load(), args.id)
    print(json.dumps(it, ensure_ascii=False, indent=2))
    return 0


def cmd_set(args):
    items = load()
    it = find(items, args.id)
    if args.status:
        if args.status not in STATUSES:
            die(f"статус має бути один із: {', '.join(STATUSES)}")
        if args.status == "done":
            die(f"`done` ставиться командою `close`, і тільки зі слів {MGR_GEN}")
        if args.status == "waiting" and is_standing(it) and not args.no_standing:
            die(f"{it['id']} — постійний пункт (день:{st_label(it)}), він щоденний і завжди {MGR_LOC}, "
                f"тож `waiting` йому не ставиться. Якщо він більше не постійний: "
                f"`set {it['id']} --no-standing`, потім статус.")
        it["status"] = args.status
        if args.status == "waiting" and it.get("today"):
            # The day's order is what is on the manager. The ball went to another
            # person, so the item moves to the waiting section.
            it["today"] = None
            print(f"  ↳ знято з порядку дня: {it['id']} тепер чекає на "
                  f"{args.who or it.get('who') or 'іншу людину'}")
    if args.who is not None:
        it["who"] = args.who or None
    said = []
    if args.due is not None:
        new_due = parse_date(args.due)
        old_due = it.get("due")
        if old_due and new_due != old_due:
            # A due move carries a reason: "capacity" is a health signal,
            # "external" is not. The history is append-only, never edited in place.
            why = args.why or os.environ.get("REGISTRY_WHY_DEFAULT")
            if not why:
                die(f"{it['id']}: строк {ddmm(old_due)} → {ddmm(new_due)} змінюється без причини. "
                    f"Додай --why {'|'.join(WHYS)} (і --inferred, якщо причина виведена з контексту, "
                    f"а не названа менеджером).")
            entry = {"when": stamp_now(), "from": old_due, "to": new_due, "why": why}
            if args.inferred and args.why:
                entry["inferred"] = True
            it.setdefault("due_history", []).append(entry)
            said.append(f"строк {ddmm(old_due)} → {ddmm(new_due)} · why: "
                        f"{tag(why, entry.get('inferred'))}")
        it["due"] = new_due
    elif args.why:
        # One word from the manager corrects the reason of the last move.
        hist = it.get("due_history") or []
        if not hist:
            die(f"{it['id']}: строк ще не переносили — нема чого пояснювати")
        hist[-1]["why"] = args.why
        if args.inferred:
            hist[-1]["inferred"] = True
        else:
            hist[-1].pop("inferred", None)
        said.append(f"причина переносу {ddmm(hist[-1]['from'])} → {ddmm(hist[-1]['to'])}: "
                    f"{tag(args.why, hist[-1].get('inferred'))}")
    if args.origin:
        set_flagged(it, "origin", args.origin, args.inferred)
        said.append(f"origin: {tag(args.origin, it.get('origin_inferred'))}")
    if args.horizon:
        if args.horizon == "normal":
            it.pop("horizon", None)
            it.pop("horizon_inferred", None)
        else:
            set_flagged(it, "horizon", args.horizon, args.inferred)
        said.append(f"horizon: {tag(args.horizon, it.get('horizon_inferred'))}")
    if args.title:
        it["title"] = args.title
    if args.source is not None:
        it["source"] = args.source or None
    if args.on_board is not None:
        it["on_board"] = args.on_board
    if args.reviewed:
        it["review"] = None
    if args.no_standing:
        if is_standing(it):
            said.append(f"більше не постійний (був день:{st_label(it)}); у порядок дня ставиться через `rank`")
        it.pop("standing", None)
    elif args.standing is not None:
        # Standing items live above the day's order (0.0, 0.1…), do not count
        # toward the cap of ten, and `rank` never touches them.
        v = parse_standing(args.standing)
        if it["status"] in ("waiting", "done"):
            die(f"{it['id']} у статусі {it['status']} — постійним може бути лише пункт, що {MGR_LOC}. "
                f"Спершу `set {it['id']} --status open`.")
        for o in items:
            if o is not it and is_standing(o) and o["status"] != "done" and float(o["standing"]) == v:
                die(f"місце {st_label(o)} уже займає постійний пункт {o['id']} — {o['title'][:60]}. "
                    f"Обери інше число або спершу `set {o['id']} --no-standing`.")
        it["standing"] = v
        said.append(f"постійний пункт, день:{st_label(it)} — над порядком дня, поза лімітом, `rank` не чіпає")
        if it.get("today"):
            said.append(f"знято місце {it['today']} у порядку дня")
            it["today"] = None
    save(items)
    print(fmt(it))
    for line in said:
        print(f"  ↳ {it['id']} {line}")
    return 0


def cmd_doc(args):
    """Attach a document to a work item. There is no separate document register —
    every document hangs off its W item. `--review` puts the item in the manager's
    review queue: status open, the ball with the manager, `review` set;
    `registry.py review` lists the queue. `set --reviewed` or `close` clears it."""
    items = load()
    it = find(items, args.id)
    now = stamp_now()
    doc = {"when": now, "kind": args.kind, "title": args.title or it["title"][:80], "where": args.where}
    if args.version:
        doc["version"] = args.version
    it.setdefault("docs", []).append(doc)
    if args.review:
        it["status"] = "open"
        it["review"] = {"since": now, "what": args.review if args.review is not True else doc["title"],
                        "where": args.where}
        if not (it.get("who") or "").startswith(MANAGER):
            it["who"] = f"{MANAGER} — вичитка"
    save(items)
    print(fmt(it))
    return 0


def cmd_review(args):
    """The manager's review/approval queue: items with `review` set, oldest first,
    with their latest documents."""
    q = sorted([i for i in load() if i.get("review") and i["status"] != "done"],
               key=lambda i: i["review"]["since"])
    print(f"На вичитку й погодження — {len(q)}. Відповідь по номерах: «1 надіслати, 2 правки: …, 3 ок».")
    for n, it in enumerate(q, 1):
        r = it["review"]
        print(f"{n}. {it['id']} · {it['title'][:70]} — з {r['since'][:16]}: {r['what'][:80]}")
        for d in (it.get("docs") or [])[-3:]:
            v = f" v{d['version']}" if d.get("version") else ""
            print(f"     {d['kind']}{v}: {d['where']}")
    return 0


def cmd_rank(args):
    """Set the day's order. Everything not named loses `today` — that is the point:
    the ranking is rewritten whole each morning, never patched. The order is the
    manager's decision; this command only records it."""
    items = load()
    wanted = {}
    for pair in args.pairs:
        if "=" not in pair:
            die(f"очікую W12=1, отримав {pair!r}")
        k, v = pair.split("=", 1)
        try:
            wanted[norm_id(k)] = int(v)
        except ValueError:
            die(f"місце в порядку дня — ціле число, отримав {pair!r}")
    for k in wanted:
        it = find(items, k)
        if it["status"] == "waiting":
            die(f"{k} у статусі waiting — чекає на {it.get('who') or 'іншу людину'}. "
                f"Порядок дня тримає лише те, що {MGR_LOC}. "
                f"Спершу `set {k} --status open`, якщо мʼяч повернувся.")
        if is_standing(it):
            die(f"{k} — постійний пункт (день:{st_label(it)}): він стоїть над порядком дня щодня і не "
                f"ранжується. Прибери його з `rank`; нічого не змінено. Щоб зробити "
                f"його звичайним: `set {k} --no-standing`; щоб змінити місце серед постійних: "
                f"`set {k} --standing 0.2`.")
    for i in items:
        # `standing` is neither read nor written here: a standing item never has `today`.
        i["today"] = wanted.get(i["id"])
    save(items)
    return cmd_today(args)


def cmd_note(args):
    items = load()
    it = find(items, args.id)
    it.setdefault("notes", []).append({"when": stamp_now(), "text": args.text})
    save(items)
    print(fmt(it))
    return 0


def cmd_close(args):
    """status=done. Only on the manager's word — never by inference."""
    items = load()
    it = find(items, args.id)
    if is_standing(it):
        if not args.force_standing:
            die(f"{it['id']} — постійний пункт (день:{st_label(it)}): {it['title'][:70]}. Він щоденний і не "
                f"закривається; денний результат пишеться командою `note`. Нічого не змінено. Якщо є "
                f"пряме слово {MGR_GEN} закрити сам пункт: `close {it['id']} --force-standing`.")
        it.pop("standing", None)
    it["status"] = "done"
    it["today"] = None
    it["closed"] = today_local().isoformat()
    it["review"] = None
    if args.note:
        it.setdefault("notes", []).append({"when": stamp_now(), "text": args.note})
    save(items)
    print(fmt(it))
    return 0


def cmd_archive(args):
    """Move closed items out of the working file — but push `done` to the board first.

    The board is a render of this file, and archiving removes the row a render
    reads. An item archived before it is rendered leaves its card frozen in
    whatever state it had when the work closed ("in progress · today" for work
    that finished days ago), and the board then misleads everyone who reads it.

    Rendering here rather than relying on the operator to remember the order
    (`close` → `render` → `archive`) is deliberate: an ordering rule that lives
    only in someone's head is not a rule. With the board disabled in config,
    nothing is pushed.
    """
    items = load()
    done = [i for i in items if i["status"] == "done"]
    if not done:
        print("нічого архівувати")
        return 0

    # Push `done` before the row disappears. A card that cannot be reached is
    # reported, not silently skipped — the item still archives, because leaving
    # it open would make the next run try again forever.
    on_board = [i for i in done if i.get("on_board") and i.get("board_item")]
    if BOARD_ON and on_board and not getattr(args, "no_render", False):
        b = board()
        print(f"рендер {len(on_board)} закритих карток перед архівом…")
        for i in on_board:
            ok = gh_graphql(
                'mutation{updateProjectV2ItemFieldValue(input:{projectId:"%s",'
                'itemId:"%s",fieldId:"%s",value:{singleSelectOptionId:"%s"}})'
                '{projectV2Item{id}}}'
                % (b["project"], i["board_item"], b["f_status"], b["status_opt"]["done"]))
            gh_graphql(
                'mutation{updateProjectV2ItemFieldValue(input:{projectId:"%s",'
                'itemId:"%s",fieldId:"%s",value:{singleSelectOptionId:"%s"}})'
                '{projectV2Item{id}}}'
                % (b["project"], i["board_item"], b["f_when"], b["when_week"]))
            print(f"  {i['id']}  {'Готово' if ok else '✗ картку не оновлено'}")

    ARCHIVE.mkdir(parents=True, exist_ok=True)
    stamp = today_local().strftime("%Y-%m")
    path = ARCHIVE / f"{stamp}.jsonl"
    with path.open("a", encoding="utf-8") as fh:
        for i in done:
            fh.write(json.dumps(i, ensure_ascii=False) + "\n")
        fh.flush()
        os.fsync(fh.fileno())        # the archive copy is durable before the rows leave items.jsonl
    save([i for i in items if i["status"] != "done"])
    print(f"{len(done)} закритих пунктів → {path}")
    return 0


# --------------------------------------------------------------------------
# events — the other type, and the only other one
#
# A letter, a message, a calendar entry is an EVENT. It is immutable, it has a
# time, and it does NOT become a work item. It *produces* one through triage and
# stays in the log as that item's `source`. The item closes; the event never
# does, because it already happened.
#
# Append-only. Nothing here is edited or deleted, which is what makes it usable
# as evidence months later: «звідки цей пункт узявся» has an answer.


def load_events():
    if not EVENTS.exists():
        return []
    return [json.loads(l) for l in EVENTS.read_text(encoding="utf-8").splitlines()
            if l.strip()]


def cmd_event(args):
    ev = {
        "when": args.when or stamp_now(),
        "channel": args.channel,
        "who": args.who,
        "what": args.what,
        "w": norm_id(args.w) if args.w else None,
        "logged": stamp_now(),
    }
    EVENTS.parent.mkdir(parents=True, exist_ok=True)
    with EVENTS.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
    tail = f" → {ev['w']}" if ev["w"] else "  (шум — пункту не породила)"
    print(f"{ev['when']} | {ev['channel']} | {ev['who'] or '?'} | {ev['what'][:70]}{tail}")
    return 0


def cmd_events(args):
    evs = load_events()
    if args.w:
        target = norm_id(args.w)
        evs = [e for e in evs if e.get("w") == target]
    if args.since:
        since = parse_date(args.since)
        evs = [e for e in evs if e["when"][:10] >= since]
    for e in evs:
        tail = f" → {e['w']}" if e.get("w") else ""
        print(f"{e['when']} | {e['channel']:<14} | {(e.get('who') or '?')[:22]:<22} | "
              f"{e['what'][:80]}{tail}")
    print(f"\n{len(evs)} подій")
    return 0


# --------------------------------------------------------------------------
# render — the registry pushes to the board, the board never pushes back


def gh_graphql(query):
    import subprocess
    try:
        r = subprocess.run(["gh", "api", "graphql", "-f", f"query={query}"],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return None


def board_title(item):
    """`W12 · title` — the W number lives in the title because the board has no
    field for it, and without it nobody can tell which registry row a card is."""
    return f"{item['id']} · {item['title']}"[:250].replace('"', "'")


def cmd_render(args):
    """Mirror every `on_board` item onto the GitHub Projects board: title, status,
    when (today / this week), deadline.

    Off unless config/instance.json → board.enabled is true; then it prints that
    and exits 0 without touching anything.
    """
    if not BOARD_ON:
        print(BOARD_OFF_MSG)
        return 0
    b = board()
    items = load()
    # Closed items are rendered too, and that is the whole point: excluding them
    # leaves a card frozen in whatever state it had when the work was closed.
    # A render that cannot carry a closure is not a render.
    todo = [i for i in items if i.get("on_board")]
    if args.id:
        todo = [find(items, args.id)]
    if not todo:
        print("нічого рендерити — жоден пункт не позначено `on_board`")
        return 0
    for it in todo:
        if not it.get("board_item"):
            d = gh_graphql(
                'mutation{addProjectV2DraftIssue(input:{projectId:"%s",title:"%s"})'
                '{projectItem{id}}}' % (b["project"], board_title(it)))
            if not d or not (d.get("data") or {}).get("addProjectV2DraftIssue"):
                print(f"{it['id']}  ✗ картку не створено")
                continue
            it["board_item"] = d["data"]["addProjectV2DraftIssue"]["projectItem"]["id"]
        bid = it["board_item"]
        gh_graphql('mutation{updateProjectV2ItemFieldValue(input:{projectId:"%s",'
                   'itemId:"%s",fieldId:"%s",value:{singleSelectOptionId:"%s"}})'
                   '{projectV2Item{id}}}'
                   % (b["project"], bid, b["f_status"], b["status_opt"][it["status"]]))
        gh_graphql('mutation{updateProjectV2ItemFieldValue(input:{projectId:"%s",'
                   'itemId:"%s",fieldId:"%s",value:{singleSelectOptionId:"%s"}})'
                   '{projectV2Item{id}}}'
                   % (b["project"], bid, b["f_when"],
                      b["when_today"] if (it.get("today") or is_standing(it)) and it["status"] != "done"
                      else b["when_week"]))
        if it.get("due") and b["f_due"]:
            gh_graphql('mutation{updateProjectV2ItemFieldValue(input:{projectId:"%s",'
                       'itemId:"%s",fieldId:"%s",value:{date:"%s"}})'
                       '{projectV2Item{id}}}' % (b["project"], bid, b["f_due"], it["due"]))
        print(f"{it['id']}  →  {bid}  {it['title'][:60]}")
    save(items)
    return 0


# --------------------------------------------------------------------------
# dashboard — the second render, and the one a human reads


def cmd_dashboard(args):
    """Print the dated priority block for `00-dashboard.md`, straight from `today`.

    Typing the dashboard by hand while the same list also goes into the registry
    makes the two drift within a day. Rendering removes the second typing. What
    is NOT rendered is everything else in that file — the calendar, what closed
    today, notes for the assistant — because those are prose a person writes,
    not fields.

    Order is `today`, ascending, and it is never re-sorted here: the ranking is
    the manager's decision and this command only prints it.
    """
    all_open = [i for i in load() if i["status"] != "done"]
    items = ranked_items(all_open)
    standing = standing_items(all_open)
    waiting = waiting_items(all_open)
    if not items:
        print("порядок дня не встановлено — нічого рендерити")
        return 1
    when = parse_date(args.date or "today")
    d = date.fromisoformat(when)
    wd = ["пн", "вт", "ср", "чт", "пт", "сб", "нд"][d.weekday()]
    # Echelon 1 = the day's order (up to DAY_CAP); echelon 2 = places past the cut,
    # no cap and no target: "if there is time".
    cut = args.echelon or DAY_CAP
    print(f"## 📅 Сьогодні, {d.day:02d}.{d.month:02d} ({wd})")
    print(f"<!-- Рендер `registry.py dashboard`. Порядок — РІШЕННЯ {MGR_GEN}, не пропозиція.")
    print("     Руками тут нічого не правити: наступний рендер затре. Правити реєстр. -->")
    print()
    if standing:
        # Standing items: 0.0, 0.1… above the day's order, outside the cap and the
        # echelons. The blank line between them stops markdown merging two lines.
        print("### Постійні — щодня, поза порядком дня і лімітом")
        print()
        for i in standing:
            mark = "🔴 " if overdue_mark(i, when) == "🔴" else ""
            bits = []
            if i.get("due"):
                bits.append(f"дедлайн {i['due']}")
            bits.append(i["id"])
            print(f"{st_label(i)}. [ ] {mark}**{i['title']}**  \n       " + " · ".join(bits))
            print()
    print("### Ешелон 1")
    print()
    ech2 = False
    for i in items:
        if i["today"] > cut and not ech2:
            print()
            print("### Ешелон 2 — якщо буде час (без ліміту, без цілі)")
            print()
            ech2 = True
        mark = "🔴 " if overdue_mark(i, when) == "🔴" else ""
        line = f"{i['today']}. [ ] {mark}**{i['title']}**"
        bits = []
        if i.get("due"):
            bits.append(f"дедлайн {i['due']}")
        if i.get("who"):
            bits.append(f"чекаємо: {i['who']}")
        bits.append(i["id"])
        print(line + "  \n       " + " · ".join(bits))
    if waiting:
        print()
        print("### ⌛ Чекаємо на інших")
        print()
        print("<!-- Не ранжується й не входить у порядок дня: мʼяч у названої людини. -->")
        print()
        for n, i in enumerate(waiting, 1):
            mark = "🔴 " if overdue_mark(i, when) == "🔴" else ""
            bits = []
            if i.get("due"):
                bits.append(f"дедлайн {i['due']}")
            bits.append(f"чекаємо: {i.get('who') or '—'}")
            bits.append(i["id"])
            print(f"{n}. {mark}**{i['title']}**  \n       " + " · ".join(bits))
    return 0


# --------------------------------------------------------------------------
# day counters


def cmd_stats(args):
    """How many were open this morning, how many now, how many added and closed today.

    One line that shows whether the day unloads the registry or adds to it. No
    morning snapshot is needed: `created` and `closed` are dates, so the morning
    state is counted back from the current one.

        morning = open_now - added_today + closed_today
    """
    when = parse_date(args.date or "today")
    alive = load()
    every = alive + load_archive()
    now_open = len([i for i in alive if i["status"] != "done"])
    added = len([i for i in every if i.get("created") == when])
    closed = len([i for i in every if i.get("closed") == when])
    morning = now_open - added + closed
    waiting = len([i for i in alive if i["status"] == "waiting"])
    mine = len([i for i in alive if i["status"] not in ("done", "waiting")])
    if args.json:
        print(json.dumps({"date": when, "morning": morning, "now": now_open,
                          "added": added, "closed": closed,
                          "mine": mine, "waiting": waiting,
                          "ranked": len(ranked_items(alive)),
                          "standing": len(standing_items(alive))}, ensure_ascii=False))
        return 0
    delta = now_open - morning
    sign = f"+{delta}" if delta > 0 else str(delta)
    print(f"вранці було:      {morning}")
    print(f"зараз відкрито:   {now_open}  ({sign} за день)")
    print(f"заведено сьогодні: {added}")
    print(f"закрито сьогодні:  {closed}")
    print(f"з них {MGR_LOC}: {mine} · чекають на інших: {waiting}")
    print(f"порядок дня:      {len(ranked_items(alive))} · постійних (поза порядком): "
          f"{len(standing_items(alive))}")
    return 0


def load_archive(month=None):
    """Archived items. Without an argument — **all** months.

    Reading only the month of the requested date would be wrong: `archive` moves
    an item into the file of the month it is archived in, not the month it was
    closed in. An item closed on the last day of a month and archived on the
    first of the next lives in the next month's file.
    """
    out = []
    if not ARCHIVE.exists():
        return out
    names = [f"{month}.jsonl"] if month else sorted(x.name for x in ARCHIVE.glob("*.jsonl"))
    for n in names:
        f = ARCHIVE / n
        if f.exists():
            out += [json.loads(l) for l in f.read_text(encoding="utf-8").splitlines() if l.strip()]
    return out


def day_counts(every, when):
    """Open at the end of day `when`, and how many were added and closed that day."""
    open_end = len([i for i in every
                    if (i.get("created") or "0000") <= when
                    and (not i.get("closed") or i["closed"] > when)])
    added = len([i for i in every if i.get("created") == when])
    closed = len([i for i in every if i.get("closed") == when])
    return open_end, added, closed


def cmd_snapshot(args):
    """One row per day in `daily.jsonl`. Written by `/close-day`.

    The `stats` formula can only recover open / added / closed backwards: that is
    all that is left in the data. The open/waiting split and the size of the
    day's order are state that is overwritten in place and cannot be recovered
    later. Hence a snapshot, not just the arithmetic.

    Idempotent: a second run on the same day replaces the row instead of adding one.
    """
    when = parse_date(args.date or "today")
    alive = load()
    every = alive + load_archive()
    open_end, added, closed = day_counts(every, when)
    row = {
        "date": when,
        "open_end": open_end,
        "added": added,
        "closed": closed,
        "mine": len([i for i in alive if i["status"] not in ("done", "waiting")]),
        "waiting": len([i for i in alive if i["status"] == "waiting"]),
        "overdue": len([i for i in alive
                        if i["status"] != "done" and i.get("due") and i["due"] <= when]),
        # The size of the day's order counts ranked items only; standing ones
        # (0.0, 0.1…) are counted separately. Older rows may lack `standing`.
        "ranked": len(ranked_items(alive)),
        "standing": len(standing_items(alive)),
    }
    rows = []
    if DAILY.exists():
        rows = [json.loads(l) for l in DAILY.read_text(encoding="utf-8").splitlines() if l.strip()]
    rows = [r for r in rows if r["date"] != when] + [row]
    rows.sort(key=lambda r: r["date"])
    atomic_write(DAILY, "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    prev = [r for r in rows if r["date"] < when]
    morning = prev[-1]["open_end"] if prev else open_end - added + closed
    d = open_end - morning
    print(f"{when}: вранці {morning} → {open_end} ({d:+d}) · "
          f"заведено {added} · закрито {closed} · "
          f"{MGR_LOC} {row['mine']} · чекає {row['waiting']} · прострочено {row['overdue']} · "
          f"порядок дня {row['ranked']} · постійних {row['standing']}")
    return 0


def cmd_backfill(args):
    """Rebuild `daily.jsonl` for the whole history from `created` and `closed`.

    Only what really is in the data is rebuilt: `open_end`, `added`, `closed`.
    `mine`, `waiting`, `ranked` and `overdue` stay `null` — status and the day's
    order are overwritten in place, have no history, and must not be invented.
    Existing rows are not touched: backfill fills gaps, it does not rewrite.
    """
    every = load() + load_archive()
    dates = sorted({i["created"] for i in every if i.get("created")})
    if not dates:
        die("жодного пункту з `created` — нічого відновлювати")
    start, end = dates[0], parse_date("today")
    have = {}
    if DAILY.exists():
        have = {r["date"]: r for r in
                (json.loads(l) for l in DAILY.read_text(encoding="utf-8").splitlines() if l.strip())}
    d = date.fromisoformat(start)
    last = date.fromisoformat(end)
    made = 0
    while d <= last:
        w = d.isoformat()
        if w not in have:
            open_end, added, closed = day_counts(every, w)
            if open_end or added or closed:
                have[w] = {"date": w, "open_end": open_end, "added": added, "closed": closed,
                           "mine": None, "waiting": None, "overdue": None, "ranked": None,
                           "standing": None, "backfilled": True}
                made += 1
        d += timedelta(days=1)
    rows = sorted(have.values(), key=lambda r: r["date"])
    atomic_write(DAILY, "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    print(f"відновлено {made} днів, {start} → {end}; усього рядків {len(rows)}")
    print("mine / waiting / ranked / overdue у відновлених днях — порожні, і це навмисно")
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add"); a.set_defaults(fn=cmd_add)
    a.add_argument("--title", required=True)
    a.add_argument("--who"); a.add_argument("--due"); a.add_argument("--source")
    a.add_argument("--status", choices=[s for s in STATUSES if s != "done"])
    a.add_argument("--on-board", action="store_true")
    a.add_argument("--origin", choices=ORIGINS, help="звідки пункт")
    a.add_argument("--horizon", choices=HORIZONS)
    a.add_argument("--inferred", action="store_true",
                   help="origin/horizon виведено з контексту, а не слово менеджера")

    a = sub.add_parser("snapshot"); a.set_defaults(fn=cmd_snapshot)
    a.add_argument("--date")

    a = sub.add_parser("backfill"); a.set_defaults(fn=cmd_backfill)

    a = sub.add_parser("stats"); a.set_defaults(fn=cmd_stats)
    a.add_argument("--date"); a.add_argument("--json", action="store_true")

    a = sub.add_parser("list"); a.set_defaults(fn=cmd_list)
    a.add_argument("--status", choices=STATUSES)
    a.add_argument("--all", action="store_true")

    sub.add_parser("today").set_defaults(fn=cmd_today)

    a = sub.add_parser("due"); a.set_defaults(fn=cmd_due)
    a.add_argument("date", nargs="?")

    sub.add_parser("waiting").set_defaults(fn=cmd_waiting)

    a = sub.add_parser("show"); a.set_defaults(fn=cmd_show); a.add_argument("id")

    a = sub.add_parser("set"); a.set_defaults(fn=cmd_set); a.add_argument("id")
    a.add_argument("--status"); a.add_argument("--who"); a.add_argument("--due")
    a.add_argument("--title"); a.add_argument("--source")
    a.add_argument("--on-board", dest="on_board", action="store_true", default=None)
    a.add_argument("--off-board", dest="on_board", action="store_false")
    a.add_argument("--reviewed", action="store_true", help="зняти з черги вичитки")
    g = a.add_mutually_exclusive_group()
    g.add_argument("--standing", metavar="0.N",
                   help="постійний пункт: місце над порядком дня (0.0, 0.1…), поза лімітом")
    g.add_argument("--no-standing", dest="no_standing", action="store_true",
                   help="зняти «постійний»; пункт стає звичайним")
    a.add_argument("--why", choices=WHYS, help="причина переносу строку; без --due — виправити останню")
    a.add_argument("--origin", choices=ORIGINS)
    a.add_argument("--horizon", choices=HORIZONS)
    a.add_argument("--inferred", action="store_true",
                   help="значення виведено з контексту; слово менеджера — без цього прапорця")

    a = sub.add_parser("rank"); a.set_defaults(fn=cmd_rank)
    a.add_argument("pairs", nargs="+")

    a = sub.add_parser("note"); a.set_defaults(fn=cmd_note)
    a.add_argument("id"); a.add_argument("text")

    a = sub.add_parser("doc"); a.set_defaults(fn=cmd_doc)
    a.add_argument("id"); a.add_argument("--where", required=True, help="шлях або посилання на документ")
    a.add_argument("--kind", default="draft", choices=["draft", "brief", "report", "review", "deck", "paper", "final"])
    a.add_argument("--title"); a.add_argument("--version")
    a.add_argument("--review", nargs="?", const=True,
                   help="поставити в чергу на вичитку менеджеру (опц. що саме)")

    sub.add_parser("review").set_defaults(fn=cmd_review)

    a = sub.add_parser("close"); a.set_defaults(fn=cmd_close)
    a.add_argument("id"); a.add_argument("--note")
    a.add_argument("--force-standing", dest="force_standing", action="store_true",
                   help="закрити постійний пункт — лише з прямих слів менеджера")

    a = sub.add_parser("event"); a.set_defaults(fn=cmd_event)
    a.add_argument("--channel", required=True,
                   help="slack | gmail | calendar | whatsapp | signal | session | …")
    a.add_argument("--what", required=True)
    a.add_argument("--who"); a.add_argument("--when")
    a.add_argument("--w", help="пункт, який ця подія породила; порожньо = шум")

    a = sub.add_parser("events"); a.set_defaults(fn=cmd_events)
    a.add_argument("--w"); a.add_argument("--since")

    a = sub.add_parser("render"); a.set_defaults(fn=cmd_render)
    a.add_argument("--id", help="один пункт замість усіх `on_board`")

    a = sub.add_parser("dashboard"); a.set_defaults(fn=cmd_dashboard)
    a.add_argument("--date"); a.add_argument("--echelon", type=int,
                   help=f"номер, після якого починається ешелон 2 (типово {DAY_CAP})")

    ar = sub.add_parser("archive")
    ar.add_argument("--no-render", action="store_true",
                    help="не оновлювати картки на дошці перед архівом")
    ar.set_defaults(fn=cmd_archive)

    args = p.parse_args()
    if args.cmd == "render" and not BOARD_ON:
        # Nothing to write and nothing to lock: the board is off.
        sys.exit(cmd_render(args))
    if args.cmd in WRITERS:
        with locked():
            rc = args.fn(args)
        sys.exit(rc)
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
