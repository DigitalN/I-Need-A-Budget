# SPDX-License-Identifier: GPL-3.0-only
"""Backups: a complete copy of the budget at a quit after a change, kept four months (docs/adr/0004).

They go to `~/Documents/I Need A Budget Backups`, which iCloud Drive can back up off the
Mac. The live budget never moves there: it's written as you work (SQLite in WAL mode, so
three files), and a sync could catch it halfway. A backup is one complete file, made with
`VACUUM INTO` under a hidden name and renamed when it's done, so the folder never holds
half a copy under a backup's name.

- `at_quit`: every quit (main.py: the close button, ⌘Q, Restart now, quitting to install
  an update), but a backup only when the budget changed since the newest one (`changed`).
  Opening the app just to look would otherwise add a complete copy each time, and skipping
  loses nothing: the newest backup already holds the budget as it is. The log says so,
  naming that backup.
- `at_launch`: only when the budget changed since the newest backup (`changed`), which
  means the last session didn't quit normally (a crash, a power cut). It also moves the
  backups from the data folder's old `Backups/` (where they were until 1.3.1) over, once.
- `changed`: the budget's `digest` isn't the one `make` kept in meta, or the file `make`
  made (its name is in meta too) is in neither folder: the newest backup deleted by hand,
  so none holds the budget as it is until the next change. Moved by `move_old` under another
  name (a computer's tag added, a " (2)"), the name in meta follows it.
- The copy made before a database upgrade (db.py) goes to the same folder, under its own
  name, and is kept as long as the others.
- `prune` keeps every backup from the last four months. The newest from before today is
  never deleted for its age, so a long break can't empty the folder.

Backups are named with the date and time they were made: `budget-2026-11-08-14-32-05.db`,
`budget-before-upgrade-v7-to-v8-2026-11-08-14-32-05.db` (and the old daily
`budget-2026-10-12.db`, or `budget-2026-10-12 (2).db` after a name clash moving them over).
Only files named like that are ever deleted, with the side files SQLite leaves beside a
backup someone opened in place (`-wal`, `-shm`, `-journal`): they go with their backup, or
as soon as it's gone. Copies left half made go too: ours at once, the old daily backup's
(`budget-2026-10-12.tmp`) after four months.

If the folder can't be written (Documents access refused in System Settings), backups go
to the old `Backups/` in the data folder instead, and the next launch moves them over. That
is one line in the log each time, not a traceback.

With INAB_DATA_DIR set, main.py puts the folder inside that folder, so tests, the dev
preview and test copies never touch the real Documents. `Database` defaults to there too.

A backup keeps nothing about saves (meta `save`, budget_folder.py, is taken out of every copy):
restored, it's an old save, older than every computer's.

To restore one with a budget folder (1.5.0): quit the app on every computer, then copy the backup
into the budget folder as `Budget.inab`, replacing the one there. The first computer that opens the
budget asks about it (The budget in the folder is older than this one: Use it), and the others take
its answer. Without one:
quit the app, delete `budget.db-wal` and `budget.db-shm` in the data folder if they're there, and
copy the backup in as `budget.db`.

With a budget folder, backups from every computer share its `Backups/`: each computer's names
end with its own name and the start of its id (`db.backup_tag`, budget_folder.computer_tag:
`budget-2026-11-08-14-32-05 on Office PC 3f2a9c.db`), so two made in the same second never share
one, even on two computers with the same name. `prune` deletes only this computer's backups, and
copies left half made that are its own, or a day old. Backups moved in with no computer's name in
theirs (1.4's from Documents, ones made before a budget folder was chosen) are given the name of the
computer moving them (`move_old`'s `tag`): they're its own to prune.
"""

import calendar
import errno
import filecmp
import hashlib
import logging
import os
import re
import shutil
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path

log = logging.getLogger("inab")

FOLDER_NAME = "I Need A Budget Backups"
OLD_FOLDER_NAME = "Backups"   # in the data folder, until 1.3.1
KEPT_MONTHS = 4
DIGEST_KEY = "backed_up"      # meta: `digest` of the budget when the last backup was made
FILE_KEY = "backed_up_to"     # meta: the name of the file that backup made
BACKUP_META = (DIGEST_KEY, FILE_KEY)  # what `make` keeps in meta: not the budget, so not in `digest`
SAVE_KEY = "save"             # meta: the save in the budget folder this budget is, or started from (budget_folder.py)
LANDED_KEY = "save_landed"    # meta: the save in the budget folder this computer's save is, or saves over
SAVE_META = (SAVE_KEY, LANDED_KEY)  # what budget_folder.py keeps: not in backups, nor in a save
NOT_A_CHANGE = BACKUP_META + SAVE_META  # what's kept about backups and saves isn't a change to the budget
NOT_A_CHANGE_COLUMNS = {  # nor what only shows the budget: a launch on a settled budget changes these alone
    ("transactions", "reason"),        # only text to show, never read back (the re-check writes it again)
    ("category_groups", "collapsed"),  # a group folded: how this computer shows the Budget page
}
NOT_THE_BUDGET = ("undo_log", "undo_groups", "undo_state")  # this session's undo, cleared at launch
SIDE_FILES = ("-wal", "-shm", "-journal")  # what SQLite leaves beside a database someone opened
HELD_TRIES = 40               # × HELD_WAIT: how long a file or folder Windows or a sync tool holds is waited for
HELD_WAIT = 0.25

_STAMP = "%Y-%m-%d-%H-%M-%S"
_MADE_AT = re.compile(
    r"budget-(?:before-upgrade-v\d+-to-v\d+-|not-kept-)?(\d{4}-\d{2}-\d{2})((?:-\d{2}){3})?(?: \(\d+\))?"
    r"(?P<on> on [^\\/]+?)?(?: \(\d+\))?\.db")
HALF_MADE_AFTER = 24 * 3600  # seconds: another computer's copy left half made this long is dropped
_HALF_MADE = re.compile(r"budget-(\d{4}-\d{2}-\d{2})\.tmp")  # by the daily backup, until 1.3.1


def _on(tag):
    return f" on {tag}" if tag else ""


def name(now, tag=None):
    """`tag`: the computer's (db.backup_tag), with a budget folder that every computer backs up into."""
    return f"budget-{now.strftime(_STAMP)}{_on(tag)}.db"


def upgrade_name(old_version, new_version, now, tag=None):
    return f"budget-before-upgrade-v{old_version}-to-v{new_version}-{now.strftime(_STAMP)}{_on(tag)}.db"


def not_kept_name(now, n=None, tag=None):
    """The budget you didn't keep when it was changed on two computers (budget_folder.py), or a sync
    tool's copy it put away; `n` for a second one made the same second (before the computer's name,
    so a computer called "PC (2)" is never taken for PC's second)."""
    return f"budget-not-kept-{now.strftime(_STAMP)}{f' ({n})' if n else ''}{_on(tag)}.db"


def made_at(filename):
    """When a backup called `filename` was made, or None for a file that isn't a backup."""
    match = _MADE_AT.fullmatch(filename)
    if not match:
        return None
    try:
        return datetime.strptime(match[1] + (match[2] or "-00-00-00"), _STAMP)
    except ValueError:
        return None


def _main_of(path):
    """The database a side file belongs to, or None for a file that isn't a side file."""
    for suffix in SIDE_FILES:
        if path.name.endswith(suffix):
            return path.with_name(path.name[:-len(suffix)])
    return None


def _partial(path):
    """A copy left half made (`_copy_into`, `_move`), or a side file of one."""
    name = (_main_of(path) or path).name
    return name.startswith(".") and name.endswith(".partial")


def found(folder):
    """The backups in `folder`, oldest first, as (when it was made, path)."""
    try:
        paths = list(Path(folder).iterdir())
    except OSError:
        return []
    return sorted((when, path) for path in paths if (when := made_at(path.name)) and path.is_file())


def _folders(db):
    """Where this database's backups are: the backups folder, then the old one in the data folder."""
    return [Path(db.backup_dir), db.path.parent / OLD_FOLDER_NAME]


# ── making one ──

def save(db, filename, source=None):
    """Copies the whole budget into a file called `filename` in the backups folder, complete or
    not at all, and returns its path. Falls back to the old folder in the data folder when the
    backups folder can't be written. `source`: a budget file that isn't open (another computer's
    save that wasn't kept) to copy instead."""
    folders = _folders(db)
    for i, folder in enumerate(folders):
        try:
            return _copy_into(db, folder, filename, source)
        except (OSError, sqlite3.Error) as e:
            if i == len(folders) - 1:
                raise
            log.warning("Couldn't save a backup in %s (%s); saving it in %s", folder, e, folders[i + 1])


def _copy_into(db, folder, filename, source=None):
    # A budget folder's Backups/ (budget_folder.py) is made only inside a budget folder that's there: one
    # that can't be reached is never made again by a backup (the backup goes to the data folder instead).
    folder.mkdir(parents=not getattr(db, "backups_in_budget_folder", False), exist_ok=True)
    target = _unused(folder, filename)  # two made in one second never share a name: one would replace the other
    partial = folder / f".{target.name}.partial"
    partial.unlink(missing_ok=True)
    try:
        if source is not None:
            shutil.copyfile(source, partial)
        else:
            with db.lock:
                db.conn.execute("VACUUM INTO ?", (str(partial),))  # one file, no -wal beside it
        _keep_no_save(partial)
        os.replace(partial, target)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return target


def _unused(folder, filename):
    """`filename` in `folder`, or the same with " (2)", " (3)"… before the computer's name when it's taken."""
    target = folder / filename
    stem, n = filename[:-len(".db")], 2
    head, on, tag = stem.partition(" on ")
    while target.exists():
        target = folder / (f"{head} ({n}){on}{tag}.db" if on else f"{stem} ({n}).db")
        n += 1
    return target


def _keep_no_save(path):
    """Takes what's kept about saves (budget_folder.py) out of a backup's copy: restored into the
    budget folder, it's an old save, which every computer's includes (so it asks)."""
    with closing(sqlite3.connect(str(path), isolation_level=None)) as c:
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "meta" not in tables:
            return
        if "undo_state" in tables:  # no undo trigger records this
            c.execute("UPDATE undo_state SET active = 0")
        c.execute(f"DELETE FROM meta WHERE key IN ({', '.join('?' * len(SAVE_META))})", SAVE_META)


def make(db, now=None):
    """A backup of the budget as it is now, remembering which file it is and what the budget
    looked like (`changed`)."""
    with db.lock:  # nothing changes between the copy and remembering it
        target = save(db, name(now or datetime.now(), getattr(db, "backup_tag", None)))
        # the file first: if this stops between the two, the worst is one more backup
        db.set_meta(FILE_KEY, target.name)
        db.set_meta(DIGEST_KEY, digest(db))
    log.info("Backed up the budget to %s", target)
    return target


def digest(db):
    """A fingerprint of everything in the budget: every table and its rows, but not this
    session's undo (cleared at each launch), what `make` keeps in meta about the last backup
    and budget_folder.py about the last save, or what only shows the budget (NOT_A_CHANGE_COLUMNS).
    It's what a change is: for a backup at quit, a save, and the budget folder's same contents."""
    with db.read() as c:
        return digest_of(c)


def digest_of(conn):
    """`digest` of the budget on an open connection: a budget file's, the same as its working copy's."""
    h = hashlib.sha256()
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite%' ORDER BY name")]
    for table in tables:
        if table in NOT_THE_BUDGET:
            continue
        rows = conn.execute(f'SELECT * FROM "{table}" ORDER BY rowid')
        names = [d[0] for d in rows.description]
        keep = [i for i, name in enumerate(names) if (table, name) not in NOT_A_CHANGE_COLUMNS]
        h.update(repr((table, [names[i] for i in keep])).encode())
        for row in rows:
            if table == "meta" and row[0] in NOT_A_CHANGE:
                continue
            h.update(repr(tuple(row[i] for i in keep)).encode())
    return h.hexdigest()


def changed(db):
    """Whether no backup holds the budget as it is: it changed since the newest backup was
    made, or that file is in neither folder any more (deleted by hand: the older ones don't
    hold what changed since), or none was made yet (a budget `make` has never backed up has
    no file in meta)."""
    newest = db.get_meta(FILE_KEY)
    # os.path, not Path.is_file(): that one raises in a folder that can't be read (Documents
    # access refused), and then nothing there can be seen to hold the budget
    if not newest or not any(os.path.isfile(folder / newest) for folder in _folders(db)):
        return True
    return db.get_meta(DIGEST_KEY) != digest(db)


# ── keeping them ──

def months_before(day, months):
    index = day.year * 12 + day.month - 1 - months
    year, month = index // 12, index % 12 + 1
    return day.replace(year=year, month=month, day=min(day.day, calendar.monthrange(year, month)[1]))


def prune(folder, today, tag=None, earlier=()):
    """Deletes the backups in `folder` from before the last four months, except the newest one
    from before `today`; the side files of any backup that's gone; and copies left half made. With
    a `tag` (a budget folder every computer backs up into), only this computer's backups are
    looked at, by their names (another computer's clock may be months out from this one's: the
    copies a question kept must never go by this one's), and another's half-made copy only once
    it's a day old; `earlier`: this computer's tags before (budget_folder.py remembers them), its own
    too. Returns the backups it deleted."""
    folder = Path(folder)
    try:
        files = [path for path in folder.iterdir() if path.is_file()]
    except OSError:  # not there, or can't be read (Documents access refused)
        return []
    cutoff = months_before(today, KEPT_MONTHS)
    for path in files:  # only one copy of the app runs: no copy is being made now
        old_daily = _HALF_MADE.fullmatch(path.name)
        ours = _ours_or_old(path, tag) or any(_ours_or_old(path, t) for t in earlier if t)
        if (_partial(path) and ours) or (old_daily and old_daily[1] < cutoff.isoformat()):
            path.unlink(missing_ok=True)
    backups = [(when, path) for when, path in found(folder)
               if tag is None or _is_ones(path.name, tag) or any(_is_ones(path.name, t) for t in earlier if t)]
    before_today = [path for when, path in backups if when.date() < today]
    spare = before_today[-1] if before_today else None
    gone = []
    for when, path in backups:
        if when.date() < cutoff and path != spare:
            path.unlink(missing_ok=True)
            gone.append(path)
    for path in files:  # side files of the backups just deleted, or of ones deleted by hand
        main = _main_of(path)
        if main and (made_at(main.name) or _HALF_MADE.fullmatch(main.name)) and not main.exists():
            path.unlink(missing_ok=True)
    if gone:
        log.info("Deleted %d backup%s from before %s", len(gone), "" if len(gone) == 1 else "s", cutoff)
    return gone


def _is_ones(name, tag):
    """Whether a backup's name says this computer (its `tag`) made it."""
    return name.endswith(f"{_on(tag)}.db") or re.search(rf"{re.escape(_on(tag))} \(\d+\)\.db$", name) is not None


def _ours_or_old(path, tag):
    """A copy left half made that this computer may delete: its own (its name ends with this
    computer's), or another's left a day."""
    if tag is None or (_main_of(path) or path).name.endswith(f"{_on(tag)}.db.partial"):
        return True
    try:
        return time.time() - path.stat().st_mtime > HALF_MADE_AFTER
    except OSError:
        return False


def move_old(old, new, sleep=time.sleep, tag=None, db=None):
    """Moves every file from the old backups folder into `new`, then removes the old folder
    (`remove_folder`: a sync tool may hold it for a moment once it's empty). Never into a folder
    inside the old one: whatever else is in it (a budget folder's Budget.inab) would go too.
    A backup takes along the side files beside it that hold anything (`_holds_something`);
    the others are dropped, like copies left half made. It can stop at any point and run again: a
    file leaves the old folder only once it's complete in the new one, and one already there
    isn't copied twice. `tag`: the computer moving them into a budget folder's Backups/, which
    every computer backs up into (db.backup_tag): a backup whose name has no computer's (1.4's in
    Documents, one made before a budget folder was chosen) is named by it as it moves, so it's that
    computer's to prune. `db`: the budget whose backups they are, when `new` is its backups folder:
    the newest one's name kept in meta follows it (`_follow`), or `changed` would find it in neither
    folder and the next quit would back up a budget it already holds. Returns how many moved."""
    old, new = Path(old), Path(new)
    if not old.is_dir() or (new.exists() and old.samefile(new)) or _inside(new, old):
        return 0
    new.mkdir(parents=True, exist_ok=True)
    newest = db.get_meta(FILE_KEY) if db is not None else None
    moved = 0
    for path in sorted(old.iterdir()):  # a backup comes before its side files
        if path.name == ".DS_Store" or (path.is_file() and _partial(path)):
            path.unlink(missing_ok=True)
            continue
        if not path.is_file():  # a folder, or a side file that went with its backup
            continue
        if _main_of(path) and not _holds_something(path):
            path.unlink()
            continue
        target = new / with_tag(path.name, tag)
        same = target.exists() and filecmp.cmp(path, target, shallow=False)  # moved before, stopped before deleting it here
        if target.exists() and not same:
            target = _free_name(target)
        _move_with_side_files(path, target)
        moved += not same
        if newest and path.name == newest and target.name != newest:
            _follow(db, newest, target.name)
    if moved:
        log.info("Moved %d backup%s from %s to %s", moved, "" if moved == 1 else "s", old, new)
    why = remove_folder(old, sleep)
    if why:
        log.warning("Left %s: %s", old, why)
    return moved


def _follow(db, name, new_name):
    """The newest backup (meta FILE_KEY: `name`) moved into the backups folder as `new_name` (named by this
    computer's tag, or " (2)" when another file there had its name): `changed` finds it by that name from
    now on, unless a file is still found by the old one, which `changed` was finding all along."""
    if not any(os.path.isfile(folder / name) for folder in _folders(db)):
        db.set_meta(FILE_KEY, new_name)


def with_tag(filename, tag):
    """A backup's name with a computer's `tag` in it, as `name` makes it (" (2)" stays before it), when
    it has none; any other name as it is."""
    match = _MADE_AT.fullmatch(filename)
    if not tag or not match or match["on"]:
        return filename
    return f"{filename[:-len('.db')]}{_on(tag)}.db"


def _inside(path, folder):
    try:
        return Path(path).resolve().is_relative_to(Path(folder).resolve())
    except OSError:
        return False


def remove_folder(folder, sleep=time.sleep, tries=HELD_TRIES, wait=HELD_WAIT):
    """Removes a folder a move emptied. On Windows a sync tool (OneDrive) or an antivirus that saw
    it emptied can hold it for a moment, so an empty one is tried again for a while, as a file is
    (budget_folder._replace); one with something still in it isn't. Returns None once it's gone (or
    was never there), else why it's left, for the log: what's still in it, or that it's empty but
    couldn't be removed, with the error."""
    for attempt in range(tries):
        try:
            os.rmdir(folder)
            return None
        except FileNotFoundError:
            return None
        except OSError as e:
            try:
                left = sorted(path.name for path in Path(folder).iterdir())
            except FileNotFoundError:
                return None
            except OSError:
                left = []  # can't be listed: tried again like an empty one
            if left:
                return _still_in_it(left)
            if attempt == tries - 1:
                return f"it's empty but couldn't be removed ({e})"
            sleep(wait)


def _still_in_it(left):
    """What a folder still has, for the log: up to three names, and how many more."""
    if len(left) == 1:
        return f"{left[0]} is still in it"
    if len(left) <= 3:
        return f"{', '.join(left[:-1])} and {left[-1]} are still in it"
    return f"{', '.join(left[:3])} and {len(left) - 3} more are still in it"


def _free_name(path):
    n = 2
    while (candidate := path.with_name(f"{path.stem} ({n}){path.suffix}")).exists():
        n += 1
    return candidate


def _holds_something(side):
    """Whether a side file holds anything: a -wal or -journal that isn't empty, or a -shm beside
    such a -wal. A -shm is only the -wal's index, rebuilt from it when it's needed, so without
    pages in the -wal it holds nothing, whatever its size."""
    if side.name.endswith("-shm"):
        side = side.with_name(side.name[:-len("-shm")] + "-wal")
    return side.is_file() and side.stat().st_size > 0


def _move_with_side_files(path, target):
    """Moves a backup with the side files beside it that hold anything, dropping the others.
    Side files go first: if this stops part way, the next try brings the backup to them, and
    if the backup itself can't be moved, they go back beside it."""
    sides = [path.with_name(path.name + suffix) for suffix in SIDE_FILES]
    keep = {side: _holds_something(side) for side in sides if side.is_file()}  # before an empty -wal goes
    moved = []
    try:
        for side, holds_something in keep.items():
            if not holds_something:
                side.unlink()
                continue
            there = target.with_name(target.name + side.name[len(path.name):])
            _put(side, there)
            moved.append((side, there))
        _put(path, target)
    except Exception:
        for side, there in moved:
            try:
                _move(there, side)
            except OSError:
                log.warning("Couldn't put %s back beside %s", there, path)
        raise


def _put(source, target):
    """Moves `source` to `target`, or only deletes it when the same file is already there."""
    if target.exists() and filecmp.cmp(source, target, shallow=False):
        source.unlink()
    else:
        _move(source, target)


def _move(source, target):
    try:
        os.rename(source, target)  # one step on the same disk
    except OSError as e:
        if e.errno != errno.EXDEV:
            raise
        partial = target.with_name(f".{target.name}.partial")
        shutil.copy2(source, partial)
        os.replace(partial, target)
        source.unlink()


# ── launch and quit ──

def at_launch(db, now=None):
    """Once the database is open, before anything else changes it: moves the old backups over,
    backs up if the budget changed since the newest backup, and deletes the old ones. Each step
    is tried even if one before it failed. Returns the backup made, if any."""
    now = now or datetime.now()
    _try("Moving the old backups", lambda: move_old(db.path.parent / OLD_FOLDER_NAME, db.backup_dir,
                                                    tag=getattr(db, "backup_tag", None), db=db))
    made = _try("Backing up at launch", lambda: make(db, now) if changed(db) else None)
    _prune_all(db, now)
    return made


def at_quit(db, now=None):
    """Every quit: a backup if the budget changed since the newest one (opening the app just to
    look makes none: that one already holds it), then old ones go, then budget.db is made whole
    on its own (the write-ahead log folded in and emptied), so a backup copied back while the app
    is closed isn't mixed with what the log still held. Each step is tried even if one before it
    failed. Returns the backup made, if any."""
    now = now or datetime.now()
    made = _try("Backing up at quit", lambda: _back_up_at_quit(db, now))
    _prune_all(db, now)
    try:
        with db.lock:
            db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        log.exception("Couldn't fold the write-ahead log into the database")
    return made


def _back_up_at_quit(db, now):
    if changed(db):
        return make(db, now)
    log.info("No backup made: the budget hasn't changed since %s", db.get_meta(FILE_KEY))
    return None


def _prune_all(db, now):
    for folder in _folders(db):
        _try("Deleting old backups", lambda: prune(folder, now.date(), getattr(db, "backup_tag", None),
                                                   getattr(db, "backup_earlier_tags", ())))


def _try(what, step):
    """Runs one step of launching or quitting, so the next is tried even if this one fails. A
    folder that can't be written (Documents access refused) is one line in the log, not a
    traceback at every launch: save() has already used the data folder instead."""
    try:
        return step()
    except PermissionError as e:
        log.warning("%s failed: %s", what, e)
    except Exception:
        log.exception("%s failed", what)
    return None
