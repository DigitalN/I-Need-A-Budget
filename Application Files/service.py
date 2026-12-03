# SPDX-License-Identifier: GPL-3.0-only
"""Everything the page can ask for, in one place.

The page calls `window.pywebview.api.call(name, args)`; main.Api passes that to
`BudgetService.dispatch()`, which only runs methods marked `@exposed`. The dev
preview (scripts/preview.py) and the tests drive the same class, so whatever works
there works in the app.

Results are plain JSON-able values. Problems the user can fix raise UserError; the
page shows its message.
"""

import json
import logging
import math
import os
import re
import shutil
import sys
import threading
from collections import Counter
from contextlib import nullcontext
from datetime import date, datetime
from pathlib import Path

import banks
import budget_folder
import csvlayout
import figures
import importer
import ledger
import setup_file
import subscriptions
import transfers
from errors import UserError
from figures import Figures
from inbox import Inbox
from payees import ADJUSTMENT, TRANSFER_OR_BANK_ENTRY_HINTS, describe, transaction_hint
from settings import BUDGET_DEFAULTS, DASHBOARD_MONTHS, budget_settings, move_into_budget, save_budget_settings
from util import MAX_CENTS, add_months, first_day, last_day, money, month_name, month_of, months_between, parse_date, today

log = logging.getLogger("inab")

EXPOSED = {}

# The budget folder's requests: they don't share the budget with the others (budget_folder.Turns), since
# they take its lock and may take another computer's save themselves.
FOLDER_REQUESTS = {"budget_folder", "look_in_budget_folder", "move_budget_folder", "open_budget_folder",
                   "keep_this_budget", "keep_other_budget", "save_budget_again"}
# The requests that open the system's file dialog (_choose_files) take their turn only once it's closed. It
# waits on the window's thread, where a log-off or shutdown backs up and saves, which waits for the requests
# under way: with a turn held across the dialog, neither could happen while it was open.
CHOOSING_REQUESTS = {"choose_and_import", "learn_actual_file"}


def exposed(fn):
    EXPOSED[fn.__name__] = fn
    return fn


# Where the files shipped with the app are: the PyInstaller bundle when frozen, else this folder (main._app_files_dir).
APP_FILES = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
# meta: a setup file's months' figures, kept from when it goes in until Start budgeting (issue #212).
BROUGHT_OVER = "brought_over"

# What a group made by hand starts with, to rename (numbered if it's taken).
NEW_CATEGORY_NAME = "New Spending Category"
# Why setting up can't finish without one (finish_onboarding; onboarding's Continue says it too).
NEED_A_CATEGORY = "Add at least one category to continue."

STARTER_CATEGORIES = [
    ("Bills", ["Rent / Mortgage", "Utilities", "Phone & Internet", "Insurance", "Subscriptions"]),
    ("Everyday", ["Groceries", "Eating Out", "Transportation", "Household", "Fun Money"]),
    ("Saving", ["Emergency Fund"]),
]


def _balance_sign(kind, cents, in_favour=False):
    """A balance as the app keeps it. For a card or line of credit the amount typed is what you
    owe (kept negative), or what you're owed with `in_favour` (an overpaid card, kept positive)."""
    if not ledger.is_debt(kind):
        return cents
    return abs(cents) if in_favour else -abs(cents)




def _amount(value, what="amount"):
    """An amount of money as whole cents, or a UserError: not a number, or beyond what the app holds."""
    try:
        if isinstance(value, bool) or (isinstance(value, float) and not math.isfinite(value)):
            raise ValueError
        cents = int(float(value.strip())) if isinstance(value, str) else int(value)
    except (TypeError, ValueError, OverflowError):
        raise UserError(f"That isn't an {what}.") from None
    if abs(cents) > MAX_CENTS:
        raise UserError("That's more than the app can hold: $1,000,000,000.00 is the most.")
    return cents


def _rate(value):
    """An interest rate in percent, or a UserError."""
    try:
        if isinstance(value, bool):
            raise ValueError
        rate = float(value.strip() if isinstance(value, str) else value)
    except (TypeError, ValueError, OverflowError):
        raise UserError("That isn't a rate.") from None
    if not math.isfinite(rate) or not 0 <= rate <= 100:
        raise UserError("That isn't a rate: type it like 20.99.")
    return rate


def _month(value):
    """A month from the page ('2026-10'), or a UserError: 01 to 12, not whatever text arrives."""
    if not (isinstance(value, str) and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value)):
        raise UserError("That isn't a month: pick one from the list.")
    return value


def _date(value):
    """A date from the page ('2026-10-05'), or a UserError."""
    try:
        if not (isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)):
            raise ValueError
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise UserError("That isn't a date: use year-month-day, like 2026-10-05.") from None


def _folder_path(value):
    """A folder from the window (its folder dialog's), or a UserError."""
    if not (isinstance(value, str) and value.strip() and Path(value.strip()).expanduser().is_absolute()):
        raise UserError("That isn't a folder: choose one.")
    return Path(value.strip()).expanduser()


def _rows(cursor):
    return [dict(r) for r in cursor]


# What a table's rows are called in "That … no longer exists.".
_WHAT = {"categories": "category", "category_groups": "group", "accounts": "account", "transactions": "transaction",
         "subscriptions": "recurring charge", "payees": "payee", "imports": "import"}


def _existing(c, table, row_id, columns="id"):
    """The row a change is aimed at, or a UserError when it's gone (an undo took it away while a
    pop-over still showed it, say): the change then changes nothing and has no Undo (issue #139)."""
    row = c.execute(f"SELECT {columns} FROM {table} WHERE id = ?", (row_id,)).fetchone()
    if row is None:
        raise UserError(f"That {_WHAT[table]} no longer exists.")
    return row


class BudgetService:
    def __init__(self, db, settings, data_dir, hooks=None, computer_name=None):
        """`computer_name`: this computer's name in saves and notes in the budget folder, a string (by
        default the system's: budget_folder.this_computer), not main.py's computer.this()."""
        self.db = db
        self.settings = settings
        self.data_dir = Path(data_dir)
        self.hooks = hooks or {}          # window features: choose_files, reveal, updates, app_info
        self.turns = budget_folder.Turns()  # requests share the budget; taking another computer's save waits for them
        # The budget folder is written to settings.json before anything is done in a new one (on_folder): a
        # crash part way through Move… or Open… relaunches on the folder being moved to or opened.
        self.folder = budget_folder.BudgetFolder(db, self.data_dir, settings.get()["budget_folder"] or None,
                                                 computer_name=computer_name, app_version=self._app_info().get("version"),
                                                 turns=self.turns, on_folder=self._keep_folder)
        self._seen_files = {}             # Downloads watcher: path → (mtime, size) already looked at
        self._file_status = {}            # path → ((mtime, size), what it needs or None): see _needs()
        self._status_round = 0            # bumped whenever _file_status is cleared: a need worked out before isn't kept
        self._setup_unread = None         # the setup file that wasn't JSON at the last look: (mtime, size)
        self._trashing = None             # the thread moving Set up with AI to the Trash (_trash_setup_folder)
        self._told_refused = set()        # files in another currency the watcher has toasted about (sha256): once a session
        move_into_budget(db, settings)    # a budget from before 1.4.1: Overspending and Usual's months (issue #153)

    # ── plumbing ──

    def dispatch(self, name, args=None):
        """`step` in the answer to a change (a write with an undo label) or an undo: the undo step
        it made, so the Undo in its toast reverses exactly that step; None when it made none (it
        changed nothing, it was an undo, or an import cleared undo), so its toast has no Undo (issue
        #139: the step ⌘Z would undo next was then something else you did). A read, or a change
        that isn't an undo step (a note saved as it's typed), has no `step`. Every request but the
        budget folder's shares the budget (self.turns): another computer's save is never taken between
        one's read and its write. The file dialog's take their turn themselves, once it's closed
        (CHOOSING_REQUESTS)."""
        fn = EXPOSED.get(name)
        if fn is None:
            return {"ok": False, "error": f"Unknown request: {name}"}
        with nullcontext() if name in FOLDER_REQUESTS or name in CHOOSING_REQUESTS else self.turns.shared():
            return self._run(name, fn, args)

    def _run(self, name, fn, args):
        try:
            self.db.begin_request()
            if isinstance(args, dict):
                result = fn(self, **args)
            else:
                result = fn(self, *(args or []))
            out = {"ok": True, "result": result}
            made = self.db.steps_made()
            if made is not None:
                out["step"] = made[-1] if made else None
            return out
        except (UserError, importer.ImportError_, csvlayout.LayoutError) as e:  # messages for the person
            return {"ok": False, "error": str(e)}
        except Exception as e:  # anything else is a bug: logged, and no raw Python on the page
            log.exception("%s failed", name)
            return {"ok": False, "error": f"Something went wrong ({type(e).__name__}). Details are in the log."}

    def today(self):
        return os.environ.get("INAB_TODAY") or today()

    def current_month(self):
        return month_of(self.today())

    def budget_start(self):
        return self.db.get_meta("budget_start")

    # ── app state ──

    @exposed
    def bootstrap(self):
        return {
            "onboarded": self.db.get_meta("onboarded") == "1",
            "today": self.today(), "current_month": self.current_month(), "budget_start": self.budget_start(),
            "settings": self.get_settings(), "app": self._app_info(), "counts": self.counts(),
            "undo": self.db.undo_label(),
        }

    def _app_info(self):
        info = self.hooks.get("app_info")
        return info() if info else {"version": "dev", "data_dir": str(self.data_dir)}

    @exposed
    def counts(self):
        with self.db.read() as c:
            review = c.execute("SELECT COUNT(*) FROM transactions WHERE status = 'review'").fetchone()[0]
            no_balance = c.execute("SELECT COUNT(*) FROM accounts WHERE anchor_date IS NULL AND closed = 0").fetchone()[0]
        pending = len(self.pending_files()) if self.db.get_meta("onboarded") == "1" else 0
        return {"inbox": review + pending, "accounts_without_balance": no_balance, "undo": self.db.undo_label()}

    @exposed
    def undo_step(self):
        """What ⌘Z would undo: {'step', 'label', 'big', 'undoes'}, or None. For a big step the page
        asks first ("Undo Add account Savings? Savings is deleted.")."""
        return self.db.undo_step()

    @exposed
    def undo(self, step=None):
        """Undoes the last step, or exactly `step`: the one ⌘Z asked about, or a toast's (see
        dispatch). One that's gone, or that can't be undone any more, says so."""
        label = self.db.undo(None if step is None else int(step))
        if label is None:
            raise UserError("Nothing to undo.")
        return {"undone": label, "undo": self.db.undo_label(), "counts": self.counts()}

    # ── files ──

    def _archive(self, path):
        """Moves an imported file out of Downloads into Imported Files: the budget folder's, or this
        data folder's while there's none or it can't be reached (budget_folder.imports_dir)."""
        path = Path(path)
        places = list(dict.fromkeys([self.folder.imports_dir(), self.data_dir / budget_folder.IMPORTED_FILES]))
        for i, imported in enumerate(places):
            folder = imported / datetime.now().strftime("%Y-%m")
            target = folder / f"{datetime.now().strftime('%Y-%m-%d %H%M%S')} {path.name}"
            try:
                folder.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(target))
                return str(target)
            except OSError as e:
                log.warning("Couldn't move %s to %s: %s", path, target, e)
                if not path.exists() or i == len(places) - 1:
                    return None

    def _describe_file(self, path):
        path = Path(path)
        item = {"path": str(path), "filename": path.name}
        try:
            with self.db.read() as c:
                parsed = self._parse_fitting(c, path)[0]
                needs = self._needs(c, path, parsed)
        except importer.NeedsSetup:
            needs, parsed = "layout", None
        except importer.OtherCurrency as e:  # listed, not to import: onboarding says why (issue #76)
            return {**item, "format": None, "error": str(e), "refused": True}
        except (importer.ImportError_, OSError) as e:
            return {**item, "format": None, "error": str(e)}
        except Exception as e:  # one odd file must not stop the others being listed
            log.warning("Couldn't read %s: %s", path.name, e, exc_info=True)
            return {**item, "format": None, "error": "Couldn't read this file. Details are in the log."}
        if needs:
            return {**item, "format": "csv", "needs_setup": needs, **self._csv_summary(path)}
        item.update(format=parsed.format)
        if parsed.format in importer.LEARNT_FORMATS:
            with self.db.read() as c:
                brings, useful = self._export_brings(c, parsed)
            item.update(rows=len(parsed.actual_rows), brings=brings, already_imported=not useful,
                        account_name="YNAB export" if parsed.format == "ynab" else "Actual Budget export",
                        first_date=min((r["date"] for r in parsed.actual_rows), default=None),
                        last_date=max((r["date"] for r in parsed.actual_rows), default=None))
            return item
        names = []
        with self.db.read() as c:
            for part in parsed.parts:
                account_id = importer.find_account(c, part.account, part.rows, importer.fingerprints(part.rows))
                name = c.execute("SELECT name FROM accounts WHERE id = ?", (account_id,)).fetchone()["name"] \
                    if account_id else part.account.name
                names.append(f"{name} ••{part.account.last4}" if part.account.last4 and
                             part.account.kind == "credit_card" and part.account.last4 not in name else name)
            seen = c.execute("SELECT 1 FROM imports WHERE sha256 = ?", (importer.sha256_of(path),)).fetchone()
        item.update(rows=len(parsed.rows), account_name=", ".join(names), kind=parsed.parts[0].account.kind
                    if parsed.parts else None, first_date=parsed.first_date, last_date=parsed.last_date,
                    already_imported=bool(seen))
        return item

    def _needs(self, c, path, parsed):
        """What a parsed file needs before it can be imported: 'account' for a set-up CSV
        whose account the app doesn't know yet, 'new_account' for any other bank file with
        an account the app should ask about (see _accounts_to_ask), 'balance_sign' for one with
        a card balance whose sign it should ask about (see _balance_questions), else None."""
        if parsed.format in importer.LEARNT_FORMATS:
            return None
        if parsed.format != "csv":
            if self._accounts_to_ask(c, parsed):
                return "new_account"
            return "balance_sign" if self._balance_questions(c, parsed) else None
        part = parsed.parts[0]
        found = importer.find_account(c, part.account, part.rows, importer.fingerprints(part.rows))
        return None if found else "account"

    def _parse_fitting(self, c, path):
        """(the file as importer.parse reads it, with only the accounts that fit the budget's currency, [the parts
        left out]): see importer.fitting (issue #76). With no currency yet, the one most of the file's own accounts
        say. Raises importer.OtherCurrency for a file all in another currency, a set-up CSV's Currency column
        included, before it's set up or asked which account it's for."""
        currency = importer.budget_currency(c)
        try:
            parsed = importer.parse(path, c)
        except importer.NeedsSetup as e:
            if e.currency and currency and e.currency != currency:
                raise importer.OtherCurrency(e.currency, currency) from None
            raise
        return importer.fitting(c, parsed, currency)

    def _skipped_account(self, c, part):
        """How an account left out of a file for its currency is named in the file's toast: "RBC US Dollar ••5678"."""
        rows = importer._match_rows(part)
        found = importer.find_account(c, part.account, rows, importer.fingerprints(rows))
        row = c.execute("SELECT name FROM accounts WHERE id = ?", (found,)).fetchone() if found else None
        name = row["name"] if row else part.account.name
        last4 = part.account.last4
        return f"{name} ••{last4}" if last4 and last4 not in name else name

    def _accounts_to_ask(self, c, parsed, chosen=()):
        """The parts of a bank file whose account the app hasn't seen, when you already have
        an account it could be (a card for a card's file, a bank account for a bank
        account's): a new account, or one you have under a new number? Not while setting
        up the budget, when every account is new. `chosen`: part indexes already answered."""
        if self.db.get_meta("onboarded") != "1":
            return []
        kinds = {ledger.is_debt(r["kind"]) for r in c.execute("SELECT kind FROM accounts WHERE closed = 0")}
        out = []
        for i, part in enumerate(parsed.parts):
            if i in chosen or ledger.is_debt(part.account.kind) not in kinds:
                continue
            if not importer.find_account(c, part.account, part.rows, importer.fingerprints(part.rows)):
                out.append(i)
        return out

    def _balance_questions(self, c, parsed, chosen=None, answered=()):
        """The card balances in a bank file the app can't read the sign of (importer.balance_questions),
        except the parts in `answered`. Not while setting up the budget: a balance there is only the
        starting point, read as the file writes it."""
        if self.db.get_meta("onboarded") != "1":
            return []
        return [q for q in importer.balance_questions(c, parsed, chosen) if q["index"] not in answered]

    def _csv_summary(self, path):
        sniffed = csvlayout.sniff(importer.read_text(path))
        rows = []
        if sniffed:
            for r in sniffed["rows"]:
                try:
                    rows.append(parse_any_date(r[sniffed["guess"]["date_col"]]))
                except ValueError:
                    continue
        return {"rows": len(sniffed["rows"]) if sniffed else 0, "first_date": min(rows, default=None),
                "last_date": max(rows, default=None)}

    def _candidates(self, folder, exports=False):
        """The files in `folder` that may be bank files, and with `exports` zips that may be an old budgeting app's
        export (onboarding's list only: the watcher never looks inside a zip)."""
        folder = Path(folder)
        if not folder.is_dir():
            return []
        suffixes = importer.SUPPORTED_SUFFIXES | (importer.EXPORT_SUFFIXES if exports else set())
        out = []
        for path in sorted(folder.iterdir()):
            if path.suffix.lower() in suffixes and path.is_file() and not path.name.startswith("."):
                out.append(path)
        return out

    @exposed
    def scan_downloads(self):
        """Bank files, and YNAB's and Actual Budget's exports, sitting in Downloads (for first-run setup).
        `brought_over`: categories have come over from an old app (an export or a setup file), so 1. Files has no
        Back to "Coming from another budgeting app?", which isn't asked again."""
        found = []
        for path in self._candidates(self.settings.downloads_dir(), exports=True):
            item = self._describe_file(path)
            if item.get("format") or item.get("refused"):
                found.append(item)
        found = _one_row_per_export(found)
        found.sort(key=lambda i: (bool(i.get("refused")), i["format"] in importer.LEARNT_FORMATS, i.get("account_name") or "",
                                  i.get("first_date") or ""))
        kept = self.db.get_meta(BROUGHT_OVER)
        return {"folder": str(self.settings.downloads_dir()), "files": found, "brought_over": kept is not None,
                "brought_from": (json.loads(kept).get("from") if kept else None)}

    @exposed
    def import_files(self, paths, archive=True, replace=None):
        """Imports bank files and learns from old apps' exports. Files from Downloads are moved into the app's
        Imported Files folder afterwards. `replace`: the answer to "Use YNAB's categories?" (see _import_files)."""
        return self._import_files(paths, archive, replace=replace)

    def _import_files(self, paths, archive=True, chosen=None, answers=None, ignored=(), replace=None):
        """`chosen`: {path: {part index: account id}} for accounts the person picked (a set-up CSV's
        goes into it whatever its rows: importer.parse). `answers`: {path: {part index: 'owed' or
        'favour'}} for card balances they said the sign of. `ignored`: files in Downloads you said
        not to import (the watcher's), which have no say in the budget's currency. `replace`: when an old app's export
        would bring categories over while setting up and the budget has categories of yours, True replaces yours with
        it, False only teaches payees; None imports nothing and answers `ask_replace` ({'source', 'paths'}) for the
        page to ask "Use YNAB's categories?" and import the same files again with the answer."""
        chosen = {str(Path(k)): v for k, v in (chosen or {}).items()}
        answers = {str(Path(k)): v for k, v in (answers or {}).items()}
        downloads = self.settings.downloads_dir().resolve()
        results, learnt, errors, needs_setup, skipped = [], None, [], [], []
        parsed_files, saying = [], []
        with self.db.read() as c:
            budget = importer.budget_currency(c)
        for p in paths:
            path = Path(p)
            try:
                with self.db.read() as c:
                    parsed_files.append((path, importer.parse(path, c, chosen.get(str(path), {}).get(0))))
            except importer.NeedsSetup as e:
                if e.currency and budget and e.currency != budget:  # a set-up CSV's Currency column (issue #76)
                    errors.append(_refused(path, importer.OtherCurrency(e.currency, budget)))
                elif e.currency and budget is None:
                    saying.append((path, e))  # checked once this import's currency is known
                else:
                    needs_setup.append({"path": str(path), "filename": path.name, "needs": e.what})
            except (importer.ImportError_, OSError) as e:
                errors.append({"filename": path.name, "error": str(e)})
            except Exception as e:  # one odd file must not stop the others
                log.warning("Couldn't read %s: %s", path.name, e, exc_info=True)
                errors.append({"filename": path.name, "error": "Couldn't read this file. Details are in the log."})
        # Old apps' exports first (a YNAB plan before its register), then bank files oldest first, so refunds and
        # transfers find what they belong to.
        parsed_files.sort(key=lambda pf: (pf[1].format not in importer.LEARNT_FORMATS, pf[1].kind != "ynab_plan",
                                          pf[1].first_date or ""))
        exports = [(path, parsed) for path, parsed in parsed_files if parsed.format in importer.LEARNT_FORMATS]
        if exports and replace is None:
            with self.db.read() as c:
                asking = self._bringing(c, _export_source(exports)) == "ask"
            if asking:  # nothing is imported until you say whether its categories replace yours
                return {"results": [], "learnt": None, "errors": errors, "needs_setup": [], "skipped": [],
                        "rechecked": 0, "counts": self.counts(),
                        "ask_replace": {"source": _export_source(exports), "paths": [str(Path(p)) for p in paths]}}
        # The budget's currency (issue #76): until a file says one, the one most of these files' accounts say, set
        # straight away, whether or not those files then wait on a question (decided on #76's review: held back for
        # them, a file of the few could set it for good while they waited). Declining them later leaves it set.
        # Then a file in another currency is refused, and in a file with several accounts the other currency's are left
        # out, before anything asks about them.
        ignored = {str(Path(p)) for p in ignored}
        if budget is None:
            with self.db.read() as c:
                decided = importer.majority_currency(c, [parsed for path, parsed in parsed_files
                                                         if str(path) not in ignored])
            if decided:
                with self.db.write(keep_undo=True) as c:  # no step's undo touches it: it's never undone
                    importer.set_budget_currency(c, decided)
                    budget = importer.budget_currency(c)
                log.info("The budget's currency is %s, from %s", budget,
                         ", ".join(path.name for path, parsed in parsed_files if str(path) not in ignored
                                   and any(part.currency == budget for part in parsed.parts)))
                self._clear_file_status()  # what files in Downloads need is looked at again (not _seen_files: no re-import)
        for path, e in saying:
            if budget and e.currency != budget:
                errors.append(_refused(path, importer.OtherCurrency(e.currency, budget)))
            else:
                needs_setup.append({"path": str(path), "filename": path.name, "needs": e.what})
        rechecked = 0
        if exports:
            learnt = self._bring_exports(exports, replace)
            rechecked += learnt.pop("rechecked")
        for path, parsed in parsed_files:
            in_downloads = path.resolve().parent == downloads
            if parsed.format in importer.LEARNT_FORMATS:
                continue
            if budget is None and str(path) in ignored and any(part.currency for part in parsed.parts):
                continue  # a file you said not to import never decides the currency: it waits until another does
            try:
                with self.db.read() as c:
                    kept, left_out = importer.fitting(c, parsed, budget)
                    left_out = [{"filename": path.name, "account": self._skipped_account(c, part),
                                 "currency": part.currency, "budget": budget} for part in left_out]
            except importer.OtherCurrency as e:
                errors.append(_refused(path, e))
                continue
            parsed = kept
            accounts = chosen.get(str(path), {})
            if parsed.format != "csv":
                with self.db.read() as c:
                    if self._accounts_to_ask(c, parsed, accounts):
                        needs_setup.append({"path": str(path), "filename": path.name, "needs": "new_account"})
                        continue
            with self.db.read() as c:
                if self._balance_questions(c, parsed, accounts, answers.get(str(path), {})):
                    needs_setup.append({"path": str(path), "filename": path.name, "needs": "balance_sign"})
                    continue
            try:
                file_results = self._import_one(path, parsed, archive and in_downloads, accounts, answers.get(str(path)))
            except importer.NeedsSetup as e:
                needs_setup.append({"path": str(path), "filename": path.name, "needs": e.what})
                continue
            results += file_results
            for note in left_out:  # in the file's toast and the log, not in Accounts → Imported files
                log.info("%s: %s skipped: it's in %s; your budget is in %s", note["filename"], note["account"],
                         note["currency"], note["budget"])
            skipped += left_out
        if results:
            rechecked += self.recheck()
        return {"results": results, "learnt": learnt, "errors": errors, "needs_setup": needs_setup,
                "skipped": skipped, "rechecked": rechecked, "counts": self.counts()}

    def _bringing(self, c, export=None):
        """What an old app's export (or a setup file) does with its categories now (issue #212's one rule): "yes",
        brings them, while setting up and the budget has no category of yours; "ask", while setting up with
        categories of yours (the starter set, ones you made, an earlier import's): "Use YNAB's categories?" replaces
        them or keeps them; "no" after setting up, when it only teaches payees. `export`: the app an export is from
        ("YNAB", "Actual Budget"): once categories have come over from that same app (meta `brought_over`'s `from`,
        an export's or a setup file's), its export only teaches, with no question (#212's validation). A setup file
        passes none: it always asks, as it may carry YNAB's targets."""
        onboarded = c.execute("SELECT value FROM meta WHERE key = 'onboarded'").fetchone()
        if onboarded and onboarded["value"] == "1":
            return "no"
        if export:
            kept = c.execute("SELECT value FROM meta WHERE key = ?", (BROUGHT_OVER,)).fetchone()
            if kept and _same_app(json.loads(kept["value"]).get("from"), export):
                return "no"
        return "ask" if _has_yours(c) else "yes"

    def _bring_exports(self, exports, replace=None):
        """Old budgeting apps' exports, as one undo step, a big one: while the one rule allows (_bringing), the first
        plan among them (YNAB's Plan.csv, Actual's db.sqlite) goes in as a setup file does (_bring_over, its figures
        kept for Start budgeting); then every one's transactions teach payees, and without a plan make the categories
        they name while the budget has none of yours. Never moved into Imported Files. Returns the import's
        `learnt`, with `brought` (the toast's "Brought over …", or None) and `rechecked`. `replace` True: the
        budget's categories of yours go first (_remove_yours), all in the same step; False: it only teaches."""
        names = ", ".join(path.name for path, _ in exports)
        source = _export_source(exports)
        with self.db.read() as c:
            state = self._bringing(c, source)
        replacing = state == "ask" and bool(replace)
        bringing = state == "yes" or replacing
        setup = next((parsed.setup for _, parsed in exports if parsed.setup), None) if bringing else None
        first = exports[0][1].format
        label = f"Bring over from {source}" if setup or replacing else ("Learn from YNAB" if first == "ynab" else "Learn from Actual")
        learnt = None
        with self.db.write(label) as c:
            if replacing:
                self._remove_yours(c)
            if setup:
                self._bring_over(c, setup)
            for path, parsed in exports:
                outcome = importer.learn_from_export(c, parsed, make=bringing)
                learnt = _add_learnt(learnt, {"filename": path.name, **outcome})
            made = learnt["categories_created"]
            if made and not c.execute("SELECT 1 FROM meta WHERE key = ?", (BROUGHT_OVER,)).fetchone():
                # The question isn't asked again, and a setup file is ignored: categories came over.
                c.execute("INSERT INTO meta (key, value) VALUES (?, ?)", (BROUGHT_OVER, json.dumps(
                    {"from": "YNAB" if first == "ynab" else "Actual Budget", "months": [], "categories": {}})))
            again = self._inbox(c).recheck()
            undoes = [f"The categories brought over from {setup.source} are deleted."] if setup else []
            if replacing:
                undoes = [f"{source}'s categories are deleted, and yours come back."]
            if learnt["examples"] and not replacing:
                undoes.append(f"What the app learnt from {names} is forgotten.")
            if made and not replacing:
                undoes.append("The category it made is deleted." if len(made) == 1
                              else f"The {len(made)} categories it made are deleted.")
            if again and not replacing:
                undoes.append(f"{_count(again, 'transaction')} it categorized {'goes' if again == 1 else 'go'} back "
                              f"to the Inbox.")
            self.db.big_step(" ".join(undoes))
        learnt["brought"] = setup_file.brought_over(setup) if setup else None
        if setup:
            log.info("%s (%s)", learnt["brought"], names)
        learnt["rechecked"] = again
        learnt["payees"] = len(learnt["payees"])  # "Learnt 12 payees from YNAB": each payee once, over every file
        learnt["source"] = source
        learnt["kept"] = state == "ask" and not replacing  # Keep mine: "Kept your categories · learnt …"
        return learnt

    def _export_brings(self, c, parsed):
        """What an old app's export brings, for onboarding's list: (words, whether it brings anything)."""
        source = parsed.setup.source if parsed.setup else ("YNAB" if parsed.format == "ynab" else "Actual Budget")
        bringing, rows = self._bringing(c, source) != "no", bool(parsed.actual_rows)
        if bringing and parsed.setup:
            return ("Brings your categories, amounts and payees over" if rows
                    else "Brings your categories and amounts over"), True
        if bringing and rows:
            return "Brings your categories and payees over", True
        if rows:
            return "Learns which payees go where", True
        return "Your categories are in already", False

    def _import_one(self, path, parsed, archive, accounts=None, answers=None):
        """One bank file, in one change without a label: an import clears undo (db.write), and
        Remove in Accounts → Imported files is what takes it back."""
        sha = importer.sha256_of(path)
        with self.db.write() as c:
            file_results = importer.import_parsed(c, parsed, path.name, sha, accounts=accounts, answers=answers)
            inbox = self._inbox(c)
            for result in file_results:
                arrived = inbox.arrive(result.new_ids)
                result.categorized, result.to_review = arrived.categorized, arrived.waiting
            # Every import into an account works its balance adjustment out again (ledger.balance_difference), and only
            # then are its notes worked out (issue #138): what a balance the file states for a day says against the
            # app's for that day, with this import in it, and what's waiting now.
            checked = [(result, inbox.check_balance(result.account_id, result.import_id)) for result in file_results]
            for result, (before, after, asks) in checked:
                notes = (result.balance_note, importer.stated_balance_note(c, result),
                         _adjustment_note(before, after, asks))
                result.balance_note = ". ".join(n for n in notes if n)
                c.execute("UPDATE imports SET balance_note = ? WHERE id = ?", (result.balance_note, result.import_id))
            if archive:
                archived = self._archive(path)
                for result in file_results:
                    c.execute("UPDATE imports SET archived_path = ? WHERE id = ?", (archived, result.import_id))
        for result in file_results:
            log.info("Imported %s into %s: %d new, %d already there, %d categorized, %d to review", path.name,
                     result.account_name, result.added, result.duplicates, result.categorized, result.to_review)
            if result.balance_note:
                log.info("%s: %s", path.name, result.balance_note)
        return [r.as_dict() for r in file_results]

    def _inbox(self, c):
        """The inbox (inbox.Inbox) on this db.read() or db.write()."""
        return Inbox(c, self.today())

    def read_imported_files(self):
        """Once, at the first launch after the upgrades to versions 12 and 13 (issues #148 and #169): this reads
        the files kept in Imported Files again to note every transaction each one has and the balance each states.
        A file that isn't kept there any more (or no longer is the file that was imported) counts only for what it
        recorded before. It changes no transaction, and runs before the window opens, so nothing you do can meet it.
        Returns how many transaction notes it added."""
        if self.db.get_meta("read_imported_files") is None:
            return 0
        with self.db.read() as c:
            imports = c.execute("SELECT * FROM imports WHERE account_id IS NOT NULL ORDER BY id").fetchall()
        added = read = 0
        for imp in imports:
            path = self._kept_file(imp)
            if path is None:
                continue
            try:
                with self.db.write(keep_undo=True) as c:  # notes only: no step's undo trips over them
                    added += importer.note_kept_file(c, imp, path)
                read += 1
            except Exception as e:  # one odd file must not stop the others: it counts as before
                log.warning("Couldn't read %s again: %s", imp["filename"], e)
        with self.db.write(keep_undo=True) as c:
            c.execute("DELETE FROM meta WHERE key = 'read_imported_files'")
        log.info("Read %d of %d imported files again: %d transactions they share noted", read, len(imports), added)
        return added

    def read_currency(self):
        """Once, at the first launch of 1.4.3 (issue #76): a budget from before then takes the currency most of its
        accounts' files kept in Imported Files say (each account once, as the currency of most of its files; a tie
        goes to the accounts with more transactions). None says one: no currency yet, and the next file that says one
        sets it. A copy whose files all say USD mustn't start refusing every download (ADR 0007). An account whose
        files say another currency gets a line in the log, nothing else: its next file is refused. A new budget has
        nothing to read (db.py marks it done). Runs before the window opens. Returns the currency, or None."""
        if self.db.get_meta("currency_read") is not None:
            return None
        with self.db.read() as c:
            imports = c.execute("SELECT * FROM imports WHERE account_id IS NOT NULL ORDER BY id").fetchall()
        said = {}  # account id → how many of its kept files say each currency
        for imp in imports:
            path = self._kept_file(imp)
            if path is None:
                continue
            try:
                with self.db.read() as c:
                    currency = importer.kept_file_currency(c, imp, path)
            except Exception as e:  # one odd file must not stop the others
                log.warning("Couldn't read %s again for its currency: %s", imp["filename"], e)
                continue
            if currency:
                said.setdefault(imp["account_id"], Counter())[currency] += 1
        with self.db.write(keep_undo=True) as c:  # meta only: no step's undo trips over it
            accounts = {}
            for account_id, counts in said.items():
                row = c.execute("SELECT name, (SELECT COUNT(*) FROM transactions WHERE account_id = a.id) AS held "
                                "FROM accounts a WHERE id = ?", (account_id,)).fetchone()
                if row is not None:
                    accounts[account_id] = (counts.most_common(1)[0][0], row["held"], row["name"])
            currency = importer.budget_currency(c) or importer.most_said((cur, n) for cur, n, _ in accounts.values())
            if currency:
                importer.set_budget_currency(c, currency)
            c.execute("INSERT INTO meta (key, value) VALUES ('currency_read', '1') "
                      "ON CONFLICT(key) DO UPDATE SET value = excluded.value")
        if currency:
            log.info("The budget's currency is %s, from the files kept in Imported Files", currency)
        else:
            log.info("No currency for the budget yet: none of the files kept in Imported Files says one")
        for account_currency, _, name in accounts.values():
            if account_currency != currency:
                log.info("%s: its files say %s; the budget is in %s. Its next file will be refused", name,
                         account_currency, currency)
        return currency

    def _kept_file(self, imp):
        """The file an import read, kept in Imported Files (where it was moved, or the same place in the budget
        folder, from any computer, or in this data folder), or None: one dropped from another folder was never
        kept, and one changed since isn't it."""
        if not imp["archived_path"]:
            return None
        for path in self.folder.kept_places(imp["archived_path"]):
            try:
                if path.is_file() and importer.sha256_of(path) == imp["sha256"]:
                    return path
            except OSError:
                continue
        return None

    @exposed
    def recheck(self, payee_ids=None):
        """The re-check: looks again at what's waiting in the inbox (all of it, or just these
        payees'), categorizing what the app is now sure of. Never what you decided."""
        with self.db.write() as c:
            return self._inbox(c).recheck(payee_ids)

    def watch_downloads(self):
        """Called every few seconds by the watcher: imports new bank files from Downloads
        (a CSV that needs setting up waits in the Inbox instead). Returns what
        import_files() did, or None if there was nothing new. It shares the budget as a request does."""
        with self.turns.shared():
            return self._watch_downloads()

    def _watch_downloads(self):
        s = self.settings.get()
        if not s["auto_import"] or self.db.get_meta("onboarded") != "1":
            return None
        ready = []
        for path in self._candidates(self.settings.downloads_dir()):
            try:
                st = path.stat()
            except OSError:
                continue
            signature = (st.st_mtime, st.st_size)
            if self._seen_files.get(str(path)) == signature:
                continue
            if datetime.now().timestamp() - st.st_mtime < 2:
                continue  # still being written
            self._seen_files[str(path)] = signature
            try:
                fmt = importer.detect(importer.read_text(path))
            except (importer.ImportError_, OSError):
                continue
            except Exception as e:  # logged by name (once per version of the file); the others still import
                log.warning("Couldn't look at %s in Downloads: %s", path.name, e, exc_info=True)
                continue
            if fmt in importer.BANK_FORMATS:
                ready.append(str(path))
        if not ready:
            return None
        with self.db.read() as c:
            ignored = {r["sha256"] for r in c.execute("SELECT sha256 FROM ignored_files")}
        outcome = self._import_files(ready, ignored=[p for p in ready if _sha_or_none(p) in ignored])
        outcome["needs_setup"] = [f for f in outcome["needs_setup"] if importer.sha256_of(f["path"]) not in ignored]
        # A file in another currency waits in the Inbox (pending_files), unless you said not to import it. Its toast
        # shows once a session: the currency never changes, so neither does what happens to it (the watcher looks at
        # files again after every set-up).
        errors = []
        for e in outcome["errors"]:
            if e.get("currency"):
                sha = _sha_or_none(e["path"])
                if sha in ignored or sha in self._told_refused:
                    continue
                self._told_refused.add(sha)
            errors.append(e)
        outcome["errors"] = errors
        outcome["auto"] = True  # the page offers to set files up rather than asking straight away
        refused = [e for e in outcome["errors"] if e.get("currency")]
        return outcome if outcome["results"] or outcome["needs_setup"] or refused else None

    @exposed
    def choose_and_import(self):
        """Onboarding's Choose…: the files chosen in the system's file dialog are imported, and moved into
        Imported Files."""
        paths = self._choose_files()
        if not paths:
            return None
        with self.turns.shared():
            return self.import_files(paths, archive=True)

    def _choose_files(self):
        """The files chosen in the system's file dialog (main.py's choose_files hook; none in the preview), never
        while sharing the budget: only from CHOOSING_REQUESTS, which take their turn once it's closed."""
        chooser = self.hooks.get("choose_files")
        if chooser is None:
            raise UserError("That only works in the app, not in the preview.")
        return list(chooser() or [])

    # ── CSVs that need setting up ──

    def pending_files(self):
        """Files in Downloads that look like bank transactions but need setting up (or an
        account) first, oldest first. Files you said not to import are left out."""
        out = []
        with self.db.read() as c:
            ignored = {r["sha256"] for r in c.execute("SELECT sha256 FROM ignored_files")}
        for path in self._candidates(self.settings.downloads_dir()):
            try:
                st = path.stat()
            except OSError:
                continue
            signature = (st.st_mtime, st.st_size)
            cached = self._file_status.get(str(path))
            if cached and cached[0] == signature:
                needs, sha = cached[1], cached[2]
            else:
                round_ = self._status_round
                needs, sha = self._file_needs(path), None
                try:
                    sha = importer.sha256_of(path)
                except OSError:
                    continue
                if self._status_round == round_:  # else what it needs may have changed while it was worked out
                    self._file_status[str(path)] = (signature, needs, sha)
            if needs and sha not in ignored:
                what, *codes = needs.split(":")  # 'currency:USD:CAD': in USD, and the budget's in CAD
                out.append({"path": str(path), "filename": path.name, "needs": what, "modified": st.st_mtime,
                            **(dict(zip(("currency", "budget"), codes)) if codes else {})})
        return sorted(out, key=lambda f: f["modified"])

    def _file_needs(self, path):
        """What a file in Downloads needs: see _needs, or 'currency:USD:CAD' for one in another currency than the
        budget's (issue #76), which waits in the Inbox with Don't import. None for one that needs nothing, or that
        the app can't read (#47: logged when it was tried, and skipped)."""
        try:
            text = importer.read_text(path)
            if importer.detect(text) not in importer.BANK_FORMATS:
                return None
            with self.db.read() as c:
                return self._needs(c, path, self._parse_fitting(c, path)[0])
        except importer.OtherCurrency as e:
            return f"currency:{e.currency}:{e.budget}"
        except importer.NeedsSetup as e:
            if e.what == "layout" and "fit" in str(e):
                log.info("%s no longer fits its saved layout: %s", path.name, e)
            return e.what
        except (importer.ImportError_, OSError, ValueError):
            return None
        except Exception as e:  # one odd file must not hide the others from the Inbox
            log.warning("Couldn't look at %s in Downloads: %s", path.name, e, exc_info=True)
            return None

    def _forget_file_status(self):
        """After a layout or account is set up, files waiting in Downloads are looked at again."""
        self._clear_file_status()
        self._seen_files = {}

    def _clear_file_status(self):
        """What files in Downloads need is worked out again: also a need being worked out right now (the watcher may
        set the budget's currency meanwhile) isn't kept."""
        self._file_status.clear()
        self._status_round += 1

    # ── bank files for an account the app hasn't seen ──

    @exposed
    def file_accounts(self, path):
        """For the "new account?" pop-up: each account in a bank file, whether the app
        knows it, and the accounts you have that it could be: every open one, the file's
        sort (card or bank account) first, since what a file says it is can be wrong."""
        path = Path(path)
        with self.db.read() as c:
            parsed = self._parse_fitting(c, path)[0]
            if parsed.format in (*importer.LEARNT_FORMATS, "csv"):
                raise UserError("That isn't a file the app asks this about.")
            accounts = [a for a in self._accounts(c) if not a["closed"]]
            asks_for_new = {q["index"] for q in importer.balance_questions(c, parsed)}
            parts = []
            for i, part in enumerate(parsed.parts):
                hint = part.account
                found = importer.find_account(c, hint, part.rows, importer.fingerprints(part.rows))
                # A card balance above zero whose sign isn't known (issue #126): asked in the same pop-up
                # as the account, for a new account and for the accounts that have no balance yet, so
                # declining leaves nothing behind. `balance` is the file's amount.
                balance = part.balance[1] if part.card_file and part.balance and part.balance[1] > 0 else None
                parts.append({
                    "index": i, "account_id": found, "name": importer.suggested_name(c, hint), "kind": hint.kind,
                    "kind_label": ledger.KIND_LABELS.get(hint.kind, hint.kind), "bank": hint.bank,
                    "last4": hint.last4, "rows": len(part.rows), "first_date": part.first_date,
                    "last_date": part.last_date, "balance": balance,
                    "asks_for_new": found is None and i in asks_for_new,
                    "choices": [{"id": a["id"], "name": a["name"],
                                 "asks": balance is not None and a["is_debt"] and any(
                                     q["index"] == i for q in importer.balance_questions(c, parsed, {i: a["id"]}))}
                                for a in sorted(accounts, key=lambda a: a["is_debt"] != ledger.is_debt(hint.kind))],
                })
        return {"path": str(path), "filename": path.name, "parts": parts}

    @exposed
    def set_file_accounts(self, path, choices):
        """Which account each new account in a bank file is, then imports it. `choices`:
        [{'index', 'account_id'}] for one you have (it remembers the file's account number,
        so the next file goes there on its own) or [{'index', 'name'}] for a new account. A card
        balance whose sign the app can't read comes with its choice, 'balance': 'owed' or 'favour'
        (file_accounts says which): none is created until that is answered."""
        path = Path(path)
        picked, answers, asked = {}, {}, set()
        with self.db.read() as c:
            parsed = self._parse_fitting(c, path)[0]
            for choice in choices or []:
                i = int(choice["index"])
                if not 0 <= i < len(parsed.parts):
                    continue
                asked.add(i)
                if choice.get("account_id"):
                    picked[i] = int(choice["account_id"])
                if choice.get("balance") in ("owed", "favour"):
                    answers[i] = choice["balance"]
            # Before anything is made: a question still open for what was chosen (a new account's
            # balance, or a card's that has none yet) is asked here, never after the account exists.
            unanswered = [q for q in self._balance_questions(c, parsed, picked, answers) if q["index"] in asked]
            if unanswered:
                q = unanswered[0]
                raise UserError(f"Is ${q['amount'] / 100:,.2f} what you owe on {q['name']}, or in your favour?")
        picked = {}
        with self.db.write() as c:
            parsed = self._parse_fitting(c, path)[0]
            for choice in choices or []:
                i = int(choice["index"])
                if not 0 <= i < len(parsed.parts):
                    continue
                hint = parsed.parts[i].account
                if choice.get("account_id"):
                    if not c.execute("SELECT 1 FROM accounts WHERE id = ?", (int(choice["account_id"]),)).fetchone():
                        raise UserError("That account no longer exists.")
                    picked[i] = int(choice["account_id"])
                else:
                    typed = str(choice.get("name") or "").strip()
                    name = _clean_name(typed) if typed else importer.suggested_name(c, hint)
                    if c.execute("SELECT 1 FROM accounts WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
                        raise UserError(f"There's already an account called {name}.")
                    picked[i] = importer.create_account_for(c, hint, name)
        self._forget_file_status()
        downloads = self.settings.downloads_dir().resolve()
        return self._import_files([str(path)], archive=path.resolve().parent == downloads, chosen={str(path): picked},
                                  answers={str(path): answers})

    @exposed
    def file_balance_question(self, path):
        """For the "is that what you owe?" pop-up: each card balance in a bank file whose sign the
        app can't read. [] once an earlier answer or balance has settled it."""
        path = Path(path)
        with self.db.read() as c:
            questions = self._balance_questions(c, self._parse_fitting(c, path)[0])
        return {"path": str(path), "filename": path.name, "questions": questions}

    @exposed
    def answer_balance(self, path, answer):
        """Whether a card balance in a bank file is what you owe ('owed') or in your favour
        ('favour'), then imports it. The account remembers the answer."""
        if answer not in ("owed", "favour"):
            raise UserError("Pick one: what you owe, or in your favour.")
        path = Path(path)
        with self.db.read() as c:
            questions = self._balance_questions(c, self._parse_fitting(c, path)[0])
        self._forget_file_status()
        downloads = self.settings.downloads_dir().resolve()
        return self._import_files([str(path)], archive=path.resolve().parent == downloads,
                                  answers={str(path): {q["index"]: answer for q in questions}})

    @exposed
    def csv_setup(self, path):
        """What the set-up pop-up shows for a CSV: its first rows, and the layout to start
        from (the saved one for files like it, else a guess)."""
        path = Path(path)
        sniffed = csvlayout.sniff(importer.read_text(path))
        if sniffed is None:
            raise UserError("This doesn't look like a bank file: no column of dates and amounts.")
        self._check_csv_currency(sniffed)
        with self.db.read() as c:
            saved = importer.saved_layout(c, sniffed)
            if saved:
                try:
                    csvlayout.read(importer.read_text(path), csvlayout.clean_layout(saved, sniffed["width"]))
                except ValueError:  # the bank changed its file: show the columns again
                    saved = None
            suggested_account = None
            if saved:
                try:  # not the account the name points to when the file doesn't look like it
                    part = self._parse_fitting(c, path)[0].parts[0]
                    suggested_account = importer.find_account(c, part.account, part.rows, importer.fingerprints(part.rows))
                except importer.ImportError_:
                    pass
        width = sniffed["width"]
        header = sniffed["header"] or [f"Column {i + 1}" for i in range(width)]
        layout = {k: v for k, v in (saved or sniffed["guess"]).items() if k != "id"}
        try:  # 1 when its balance goes down as money goes out, -1 when it goes up (a card's), else None
            balance = csvlayout.running_balance(importer.read_text(path), csvlayout.clean_layout(layout, width))
        except ValueError:
            balance = None
        return {"path": str(path), "filename": path.name, "header": header, "has_header": bool(sniffed["header"]),
                "sample": sniffed["rows"][:6], "rows": len(sniffed["rows"]), "layout": layout,
                "mostly_positive": sniffed["mostly_positive"], "balance_sign": balance and balance["sign"],
                "saved": saved is not None, "account_id": suggested_account,
                "suggested_name": importer.csv_account_name(path.name)}

    @exposed
    def csv_preview(self, path, layout):
        """The first transactions as the app would read them with this layout."""
        text = importer.read_text(path)
        sniffed = csvlayout.sniff(text)
        clean = csvlayout.clean_layout(layout, sniffed["width"])
        rows = csvlayout.read(text, clean)
        return {"rows": [{"date": d, "amount": a, "description": t} for d, a, t in rows[:5]], "total": len(rows),
                "first_date": min((r[0] for r in rows), default=None),
                "last_date": max((r[0] for r in rows), default=None)}

    @exposed
    def setup_csv(self, path, layout, account):
        """Saves how to read files like this one and which account this one is for, then
        imports it into that account, whatever its rows (issue #159: the next file with its
        name is checked as before). `account`: {'id'} for an existing account, or {'name',
        'kind', 'bank'}. A card's file (its balance goes up as money goes out) can't go into a
        cash account: refused before anything is written."""
        path = Path(path)
        text = importer.read_text(path)
        sniffed = csvlayout.sniff(text)
        if sniffed is None:
            raise UserError("This doesn't look like a bank file.")
        self._check_csv_currency(sniffed)  # before the layout or an account is saved
        clean = csvlayout.clean_layout(layout, sniffed["width"])
        csvlayout.read(text, clean)  # every row must fit
        balance = csvlayout.running_balance(text, clean)
        with self.db.write() as c:
            if account.get("id"):
                account_id = int(account["id"])
                acct = c.execute("SELECT kind FROM accounts WHERE id = ?", (account_id,)).fetchone()
                if acct is None:
                    raise UserError("That account no longer exists.")
                kind = acct["kind"]
            else:
                name, bank = _name_with_bank(account.get("name"), account.get("bank"))
                if c.execute("SELECT 1 FROM accounts WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
                    raise UserError("There's already an account with that name.")
                kind = account.get("kind")
                if kind not in ledger.ACCOUNT_KINDS:
                    raise UserError("Pick the type of account.")
            if balance is not None and balance["sign"] == -1 and not ledger.is_debt(kind):
                raise UserError("This file's balance goes up when money goes out, like a card's. Pick a card account.")
            layout_id = importer.save_layout(c, sniffed, layout)
            if not account.get("id"):
                account_id = ledger.create_account(c, name, kind, bank=bank)
            importer.remember_csv_account(c, layout_id, path.name, account_id)
        self._forget_file_status()
        downloads = self.settings.downloads_dir().resolve()
        return self._import_files([str(path)], archive=path.resolve().parent == downloads,
                                  chosen={str(path): {0: account_id}})

    def _check_csv_currency(self, sniffed):
        """A CSV whose Currency column says another currency than the budget's is refused before it's set up."""
        currency = csvlayout.currency(sniffed)
        with self.db.read() as c:
            budget = importer.budget_currency(c)
        if currency and budget and currency != budget:
            raise importer.OtherCurrency(currency, budget)

    @exposed
    def ignore_file(self, path):
        """Not a bank file (or not one to import): never ask about it again. No undo step's SQL
        touches the list of these, so it leaves undo as it is."""
        path = Path(path)
        with self.db.write(keep_undo=True) as c:
            c.execute("INSERT OR IGNORE INTO ignored_files (sha256, filename) VALUES (?, ?)",
                      (importer.sha256_of(path), path.name))
        return self.counts()

    @exposed
    def imports(self):
        """The newest imports. `rows_new` is how many of the file's transactions are under it now: what Remove
        import takes, or moves to another file that has them. A file takes in its "new" figure the ones it
        has when the file they were under is removed (issue #148), or when Merge into… finds the copy's file
        brought them first."""
        with self.db.read() as c:
            out = _rows(c.execute(
                "SELECT i.*, a.name AS account_name FROM imports i LEFT JOIN accounts a ON a.id = i.account_id "
                "ORDER BY i.id DESC LIMIT 50"))
            held = dict(c.execute("SELECT import_id, COUNT(*) FROM transactions WHERE import_id IS NOT NULL "
                                  "AND hint != ? GROUP BY import_id", (ADJUSTMENT,)).fetchall())
        for i in out:
            i["rows_new"] = held.get(i["id"], 0)
        return out

    @exposed
    def undo_import(self, import_id):
        """Deletes the transactions only this import's file has (and a balance adjustment it made). One
        that another imported file has too stays (issue #148), under the earliest of them, the way that
        file has it (_move_under): where it would be if this file had never come in, so the balance check
        counts it from that file. One whose place the file's row took (you added it by hand, or Check
        balance… did) goes back to what it was before that file came in (Inbox.put_back, issue #149). The
        other halves of the deleted ones' transfers are the app's to decide about again (Inbox.ask_again),
        and the account's balance adjustment is worked out again without it. `removed`, `stayed` and
        `restored` count them."""
        with self.db.write("Remove import") as c:
            imp = _existing(c, "imports", import_id, "*")
            rows = c.execute("SELECT * FROM transactions WHERE import_id = ?", (import_id,)).fetchall()
            nexts = {r["id"]: c.execute("SELECT * FROM import_rows WHERE transaction_id = ? AND import_id != ? "
                                        "ORDER BY import_id LIMIT 1", (r["id"], import_id)).fetchone() for r in rows}
            staying = [r for r in rows if nexts[r["id"]] is not None]
            remembered = {r[0] for r in c.execute("SELECT transaction_id FROM before_file f JOIN transactions t "
                                                  "ON t.id = f.transaction_id WHERE t.import_id = ?", (import_id,))}
            restored = [r["id"] for r in rows if nexts[r["id"]] is None and r["id"] in remembered]
            ids = {r["id"] for r in rows if nexts[r["id"]] is None and r["id"] not in remembered}
            others = [r["transfer_id"] for r in rows if r["id"] in ids and r["transfer_id"] and r["transfer_id"] not in ids]
            c.execute("DELETE FROM transactions WHERE import_id = ? AND id NOT IN "
                      "(SELECT transaction_id FROM import_rows WHERE import_id != ?) "
                      "AND id NOT IN (SELECT transaction_id FROM before_file)", (import_id, import_id))
            inbox = self._inbox(c)
            inbox.put_back(restored)
            # After the deletions, what they had is free to take. One that stays can want the fingerprint or bank ID
            # another gives up as it moves (two identical rows the files list in another order): again until none can.
            for _ in range(len(staying) + 1):
                moved = [self._move_under(c, c.execute("SELECT * FROM transactions WHERE id = ?", (r["id"],)).fetchone(),
                                          nexts[r["id"]]) for r in staying]
                if not any(moved):
                    break
            if imp["anchor_after_date"] is not None:
                self._take_back_balance(c, imp)
            # A balance adjustment from Check balance… made after this import now comes after the one before it:
            # the next import can be given this one's number, and a file's balance as new as it still takes it over.
            # So does one remembered from before a file's row took its place.
            for table in ("transactions", "before_file"):
                c.execute(f"UPDATE {table} SET after_import = (SELECT MAX(id) FROM imports WHERE account_id = ? "
                          "AND id < ? AND anchor_after_date IS NOT NULL) WHERE after_import = ?",
                          (imp["account_id"], import_id, import_id))
            c.execute("DELETE FROM imports WHERE id = ?", (import_id,))
            inbox.ask_again(others, "Its other half was removed with its import")
            if imp["account_id"] is not None:
                inbox.check_balance(imp["account_id"])
            name = imp["filename"]
            self.db.big_step(f"The import of {name} comes back." if not ids else
                             f"The transaction from {name} comes back." if len(ids) == 1 else
                             f"The {len(ids)} transactions from {name} come back.")
        return {"removed": len(ids), "stayed": len(staying), "restored": len(restored), "counts": self.counts()}

    def _move_under(self, c, txn, row):
        """A transaction another import's file has too goes under that import, the way its file has it: its
        date and the bank's wording (as one you added by hand does when a file brings it), and its
        fingerprint and bank ID where no other transaction in the account has them, so the next file of
        its kind finds it. What was decided about it stays: category, split, note, payee, transfer,
        recurring charge. Returns whether it changed anything."""
        def free(column):
            value = row[column]
            taken = value is not None and c.execute(
                f"SELECT 1 FROM transactions WHERE account_id = ? AND {column} = ? AND id != ?",
                (txn["account_id"], value, txn["id"])).fetchone()
            return value if value is not None and not taken else txn[column]
        hint = txn["hint"]
        if (row["raw_name"], row["raw_memo"]) != (txn["raw_name"], txn["raw_memo"]):
            kind = c.execute("SELECT kind FROM accounts WHERE id = ?", (txn["account_id"],)).fetchone()["kind"]
            hint = transaction_hint(describe(row["raw_name"], row["raw_memo"], kind))
        new = (row["import_id"], row["date"], row["raw_name"], row["raw_memo"], row["bank_type"], row["bank_category"],
               hint, free("fingerprint"), free("fitid"))
        columns = ("import_id", "date", "raw_name", "raw_memo", "bank_type", "bank_category", "hint", "fingerprint",
                   "fitid")
        if new == tuple(txn[k] for k in columns):
            return False
        c.execute(f"UPDATE transactions SET {', '.join(k + ' = ?' for k in columns)} WHERE id = ?", (*new, txn["id"]))
        return True

    def _take_back_balance(self, c, imp):
        """Settle the balance and its check again from the files still imported, as if the removed file had never
        come in (issues #151 and #169). A balance a later file or you set since is left alone. The newest file
        balance wins, on the same day the later download. A balance you typed that the removed file replaced was
        typed after every earlier file came in: only a file imported after the removed one with a balance as new
        replaces it (and a newer one that file's), as when they came in; with none, it comes back (decided on #169)."""
        account = imp["account_id"]
        before = (imp["anchor_before_date"], imp["anchor_before_balance"])
        after = (imp["anchor_after_date"], imp["anchor_after_balance"])
        current = c.execute("SELECT anchor_date, anchor_balance FROM accounts WHERE id = ?", (account,)).fetchone()
        later = c.execute("SELECT 1 FROM imports WHERE account_id = ? AND id > ? AND anchor_after_date IS ? "
                          "AND anchor_after_balance IS ?", (account, imp["id"], *after)).fetchone()
        replace = current is not None and (current["anchor_date"], current["anchor_balance"]) == after and not later
        acct = c.execute("SELECT check_from FROM accounts WHERE id = ?", (account,)).fetchone()
        starts = acct is not None and acct["check_from"] == imp["id"]
        # One from before version 8 didn't say where the balance it replaced came from: kept like a typed one.
        if before[0] is not None and imp["anchor_before_source"] in ("typed", None):
            if replace or starts:  # no balance typed since (Set balance… would have ended the check)
                running, source, chain = before, imp["anchor_before_source"], []
                for row in c.execute("SELECT id, file_balance_date, file_balance FROM imports WHERE account_id = ? "
                                     "AND id > ? AND file_balance_date >= ? ORDER BY id",
                                     (account, imp["id"], before[0])).fetchall():
                    if row["file_balance_date"] >= running[0]:
                        c.execute("UPDATE imports SET anchor_before_date = ?, anchor_before_balance = ?, "
                                  "anchor_before_source = ?, anchor_after_date = file_balance_date, "
                                  "anchor_after_balance = file_balance WHERE id = ?", (*running, source, row["id"]))
                        running, source = (row["file_balance_date"], row["file_balance"]), "file"
                        chain.append(row["id"])
                if replace:
                    c.execute("UPDATE accounts SET anchor_date = ?, anchor_balance = ?, anchor_source = ? WHERE id = ?",
                              (*running, source or "file", account))
                if starts:
                    c.execute("UPDATE accounts SET check_from = ? WHERE id = ?", (chain[0] if chain else None, account))
                return
        else:
            def takes_over(row):
                """This file's balance is the one the account's balance or check now goes through: it replaced what
                the removed file had replaced, when it never set the balance itself."""
                if row["anchor_after_date"] is None:
                    c.execute("UPDATE imports SET anchor_before_date = ?, anchor_before_balance = ?, "
                              "anchor_before_source = ? WHERE id = ?", (*before, imp["anchor_before_source"], row["id"]))
                c.execute("UPDATE imports SET anchor_after_date = file_balance_date, anchor_after_balance = file_balance "
                          "WHERE id = ?", (row["id"],))

            if replace:
                winner = c.execute("SELECT * FROM imports WHERE account_id = ? AND id != ? AND file_balance_date "
                                   "IS NOT NULL ORDER BY file_balance_date DESC, id DESC LIMIT 1",
                                   (account, imp["id"])).fetchone()
                c.execute("UPDATE accounts SET anchor_date = ?, anchor_balance = ?, anchor_source = ? WHERE id = ?",
                          (winner["file_balance_date"], winner["file_balance"], "file", account) if winner else
                          (None, None, None, account))
                if winner is not None:
                    takes_over(winner)
            if starts:
                source = c.execute("SELECT anchor_source FROM accounts WHERE id = ?", (account,)).fetchone()[0]
                row = source == "file" and c.execute(
                    "SELECT * FROM imports WHERE account_id = ? AND id != ? AND file_balance_date IS NOT NULL "
                    "ORDER BY id LIMIT 1", (account, imp["id"])).fetchone()
                if row:
                    takes_over(row)
                c.execute("UPDATE accounts SET check_from = ? WHERE id = ?", (row["id"] if row else None, account))
        # A later import that replaced this one's balance now remembers what this one had replaced.
        c.execute("UPDATE imports SET anchor_before_date = ?, anchor_before_balance = ?, anchor_before_source = ? "
                  "WHERE account_id = ? AND id != ? AND anchor_after_date IS NOT NULL AND anchor_before_date IS ? "
                  "AND anchor_before_balance IS ?", (*before, imp["anchor_before_source"], account, imp["id"], *after))

    # ── onboarding ──

    @exposed
    def onboarding_state(self):
        with self.db.read() as c:
            accounts = self._accounts(c)
            first = c.execute("SELECT MIN(date) FROM transactions").fetchone()[0]
            per_account = [r[0] for r in c.execute(
                "SELECT MIN(date) FROM transactions GROUP BY account_id")]
        current = self.current_month()
        earliest = month_of(first) if first else current
        suggested = max(month_of(d) for d in per_account) if per_account else current
        kept = self.db.get_meta(BROUGHT_OVER)
        kept = json.loads(kept) if kept else {}
        # Step 4's "YNAB's Assigned amounts go in from December 2026 on.": the old budget's months with figures, for
        # the first one at or after the start you pick (_assign_brought_over's F).
        return {"accounts": accounts, "months": months_between(earliest, current), "suggested_start": suggested,
                "today": self.today(), "current": current, "brought_from": kept.get("from"),
                "brought_months": kept.get("months", [])}

    @exposed
    def use_starter_categories(self):
        """Onboarding offers it while no group is yours. The app's own categories don't count: an
        imported file's interest makes Income, a fee Interest & Fees, before this step."""
        with self.db.write("Add starter categories") as c:
            if c.execute("SELECT 1 FROM category_groups WHERE role = 'normal'").fetchone():
                return self.categories()
            for i, (group, names) in enumerate(STARTER_CATEGORIES):
                gid = c.execute("INSERT INTO category_groups (name, sort) VALUES (?, ?)", (group, i + 1)).lastrowid
                for j, name in enumerate(names):
                    c.execute("INSERT INTO categories (group_id, name, sort) VALUES (?, ?, ?)", (gid, name, j + 1))
            ledger.income_category(c)
            self.db.big_step("The starter categories are deleted.")
        return self.categories()

    @exposed
    def finish_onboarding(self, start_month):
        """Not an undo step, and it leaves the steps before it: ⌘Z on the Dashboard can still undo
        the last thing done while setting up. The accounts made so far are onboarding's (meta
        `last_onboarding_account`, the newest of them): one added after the budget was set up can be
        new rather than missing its history (Figures.coverage, issue #83). Refused until a group of
        yours holds a category you can use: the Budget page's + is only on a row, so a budget with
        none had no way to make one."""
        with self.db.read() as c:
            if not c.execute("SELECT 1 FROM categories c JOIN category_groups g ON g.id = c.group_id "
                             "WHERE g.role = 'normal' AND c.hidden = 0").fetchone():
                raise UserError(NEED_A_CATEGORY)
        self._set_budget_start(start_month)
        self._assign_brought_over(_month(start_month))
        self._trash_setup_folder()  # once more: one the Trash refused, or the assistant wrote again after its file went in
        with self.db.write(keep_undo=True) as c:
            ledger.income_category(c)
            c.execute("INSERT INTO meta (key, value) VALUES ('last_onboarding_account', "
                      "(SELECT COALESCE(MAX(id), 0) FROM accounts)) ON CONFLICT(key) DO UPDATE SET value = excluded.value")
            # Files already in Downloads count as looked at; only new downloads auto-import.
        for path in self._candidates(self.settings.downloads_dir()):
            try:
                st = path.stat()
                self._seen_files[str(path)] = (st.st_mtime, st.st_size)
            except OSError:
                pass
        self.db.set_meta("onboarded", "1")
        return self.bootstrap()

    @exposed
    def set_budget_start(self, month):
        """Moves the budget's start (the Budget page's "Start the budget in…"): one undo step.
        Onboarding's own start (finish_onboarding) isn't a step of its own."""
        return self._set_budget_start(month, "Change budget start")

    def _set_budget_start(self, month, label=None):
        month = _month(month)
        with self.db.write(label, keep_undo=True) as c:
            old = c.execute("SELECT value FROM meta WHERE key = 'budget_start'").fetchone()
            c.execute("INSERT INTO meta (key, value) VALUES ('budget_start', ?) "
                      "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (month,))
            if label:
                self.db.big_step(f"The budget starts in {month_name(old['value'])} again." if old and old["value"]
                                 else "The budget has no start month again.")
        return month

    # ── setting up with an AI assistant (issue #212, docs/adr/0010) ──
    # Yes on "Coming from YNAB or Actual Budget?" makes Set up with AI in the budget folder, with the shipped
    # instructions. The assistant writes the setup file there; the page looks for it every few seconds while it waits,
    # and at a launch during setup. A good file goes in as one step (_bring_over), its months' figures kept in meta
    # until Start budgeting, and the folder goes to the Trash. Once setup's finished, or a file has gone in, a setup
    # file is ignored.

    def _setup_folder(self):
        folder = self.folder.folder
        return Path(folder) / setup_file.FOLDER_NAME if folder else None

    def _setup_state(self, state, **more):
        return {"state": state, "brought_over": self.db.get_meta(BROUGHT_OVER) is not None, **more}

    @exposed
    def setup_with_ai(self):
        """Yes: makes Set up with AI in the budget folder (or uses it again) and writes the instructions into it,
        {{FOLDER}} and {{TODAY}} filled in. Returns {'folder', 'prompt'}: what the page shows."""
        if self.db.get_meta("onboarded") == "1":
            raise UserError("Your budget is set up already: start a new budget to bring one over.")
        folder = self._setup_folder()
        if folder is None:
            raise UserError("Choose where your budget lives first.")
        try:
            template = (APP_FILES / setup_file.INSTRUCTIONS_NAME).read_text(encoding="utf-8")
            folder.mkdir(parents=True, exist_ok=True)
            (folder / setup_file.INSTRUCTIONS_NAME).write_text(
                setup_file.instructions(template, folder, self.today()), encoding="utf-8")
        except OSError as e:
            raise UserError(f"The {setup_file.FOLDER_NAME} folder can't be made: {e.strerror or e}.") from None
        log.info("Made %s for an AI assistant", folder)
        self._setup_unread = None
        return {"folder": str(folder), "prompt": setup_file.prompt(folder)}

    @exposed
    def look_for_setup_file(self, replace=None):
        """The page's look, every few seconds while it waits and once at a launch during setup. {'state', ...}:
        'finished' (set up already: ignored), 'none' (no Set up with AI folder), 'waiting' (the folder, and no file
        it can use yet: none, or JSON that may still be being written), 'problems' ('problems', 'copy': what Copy for
        your assistant copies), or 'taken' ('message', its toast). `brought_over`: a setup file went in already
        (the question isn't asked again, and another file is ignored). `file`: there's a setup file."""
        if self.db.get_meta("onboarded") == "1":
            return {"state": "finished", "brought_over": False}
        folder = self._setup_folder()
        if folder is None or not folder.is_dir():
            return self._setup_state("none")
        if self.db.get_meta(BROUGHT_OVER) is not None:
            return self._setup_state("waiting", file=False)
        path = folder / setup_file.FILE_NAME
        try:
            st = path.stat()
            data = path.read_bytes()
        except OSError:
            self._setup_unread = None
            return self._setup_state("waiting", file=False)
        try:
            setup, problems = setup_file.read(data)
        except setup_file.NotWritten as e:
            # It may still be being written: shown once it's the same at the next look.
            signature = (st.st_mtime, st.st_size)
            if self._setup_unread != signature:
                self._setup_unread = signature
                return self._setup_state("waiting", file=True)
            problems, setup = [str(e)], None  # the same file still: its problem stays until it changes (no flicker)
        else:
            self._setup_unread = None
        if setup is not None:
            with self.db.read() as c:
                problems = self._setup_problems(c, setup)
        if problems:
            return self._setup_state("problems", file=True, problems=problems,
                                     copy=setup_file.for_the_assistant(problems))
        with self.db.read() as c:
            asking = self._bringing(c) == "ask"
        if asking and replace is None:  # "Use your setup file's categories?": Keep mine is skip_setup_with_ai
            # `signature`: which file this is, so the page asks once about it ("not now" until it changes)
            return self._setup_state("replace", file=True, source=setup.source, signature=f"{st.st_mtime}:{st.st_size}")
        with self.db.write(f"Bring over from {setup.source}") as c:
            if asking:
                self._remove_yours(c)
            self._bring_over(c, setup)
            if asking:
                self._inbox(c).recheck()
            self.db.big_step(f"{setup.source}'s categories are deleted, and yours come back." if asking
                             else f"The categories brought over from {setup.source} are deleted.")
        message = setup_file.brought_over(setup)
        log.info("%s (%s)", message, setup_file.FILE_NAME)
        self._trash_setup_folder()
        return self._setup_state("taken", message=message)

    @exposed
    def skip_setup_with_ai(self):
        """Skip on Bring your budget over: Set up with AI goes to the Trash."""
        if self.db.get_meta("onboarded") != "1":
            self._trash_setup_folder()
        return True

    @exposed
    def open_setup_folder(self):
        """The Open beside the folder: the computer's open-a-folder."""
        folder = self._setup_folder()
        opener = self.hooks.get("open_folder")
        if folder is None or not folder.is_dir():
            raise UserError(f"The {setup_file.FOLDER_NAME} folder isn't there any more.")
        if opener is None:
            raise UserError("That only works in the app, not in the preview.")
        return opener(folder)

    @exposed
    def copy_text(self, text):
        """Copy on Bring your budget over when the page's own copy didn't: the computer's clipboard."""
        copier = self.hooks.get("copy_text")
        if copier is None:
            raise UserError("Couldn't copy it: select the text and copy it yourself.")
        try:
            copier(str(text))
        except OSError as e:
            log.warning("Couldn't copy to the clipboard: %s", e)
            raise UserError("Couldn't copy it: select the text and copy it yourself.") from None
        return True

    @exposed
    def start_over(self):
        """1. Files' Back once something has come over from an old app (an export or a setup file), when you say Start
        over: what came over is removed, as one big undo step, and setting up asks "Coming from another budgeting
        app?" again. Every category in your groups goes (any added since too), with its Budgeted, note and Assigned,
        and the groups left empty; the kept months (meta `brought_over`); and what YNAB's and Actual's exports taught.
        The app's own categories stay: Income, card payment categories, and Interest & Fees, which goes back to where
        the app keeps it. Transactions the app had filed in a removed category wait in the inbox again, the app's
        way, and the re-check runs. Accounts, imports and bank files stay. Only while setting up."""
        if self.db.get_meta("onboarded") == "1":
            raise UserError("Your budget is set up already.")
        kept = self.db.get_meta(BROUGHT_OVER)
        if kept is None:  # the page asks only once something has come over: never your own categories alone
            raise UserError("Nothing has come over from an old budget to start over from.")
        source = json.loads(kept).get("from") or "your old budget"
        with self.db.write("Start over") as c:
            self._remove_yours(c)
            self._inbox(c).recheck()
            self.db.big_step(f"What came over from {source} comes back.")
        log.info("Started over: what came over from %s is removed", source)
        return True

    def _remove_yours(self, c):
        """Start over's removal, inside the caller's step: every category in your groups, with its Budgeted, note
        and Assigned, and the groups left empty; the kept months (meta `brought_over`); what YNAB's and Actual's
        exports taught. The app's own categories stay, Interest & Fees back where the app keeps it; what the app had
        filed in a removed category waits in the inbox again."""
        interest = c.execute("SELECT value FROM meta WHERE key = 'interest_category_id'").fetchone()
        interest = int(interest["value"]) if interest else None
        yours = [r["id"] for r in c.execute(
            "SELECT c.id FROM categories c JOIN category_groups g ON g.id = c.group_id "
            "WHERE g.role = 'normal' AND c.debt_account_id IS NULL")]
        if interest in yours:  # the app's own: back where the app keeps it
            yours.remove(interest)
            group = ledger.debt_group(c)
            c.execute("UPDATE categories SET group_id = ?, sort = (SELECT COALESCE(MAX(sort), 0) + 1 FROM "
                      "categories WHERE group_id = ?) WHERE id = ?", (group, group, interest))
        marks = ",".join("?" * len(yours))
        filed = [r[0] for r in c.execute(
            f"SELECT id FROM transactions WHERE category_id IN ({marks}) UNION "
            f"SELECT transaction_id FROM splits WHERE category_id IN ({marks})", yours + yours)] if yours else []
        c.execute("DELETE FROM examples WHERE source IN ('ynab', 'actual')")
        if yours:
            c.execute(f"DELETE FROM examples WHERE category_id IN ({marks})", yours)
            c.execute(f"DELETE FROM budget WHERE category_id IN ({marks})", yours)
            c.execute(f"UPDATE subscriptions SET category_id = NULL WHERE category_id IN ({marks})", yours)
            c.execute(f"DELETE FROM splits WHERE category_id IN ({marks})", yours)
            c.execute(f"UPDATE transactions SET category_id = NULL WHERE category_id IN ({marks})", yours)
            c.execute(f"DELETE FROM categories WHERE id IN ({marks})", yours)
        c.execute("DELETE FROM category_groups WHERE role = 'normal' AND id NOT IN "
                  "(SELECT DISTINCT group_id FROM categories)")
        c.execute("DELETE FROM meta WHERE key = ?", (BROUGHT_OVER,))
        if filed:
            self._inbox(c).ask_again(filed, "Its category was removed with what came over")

    def _trash_setup_folder(self):
        """Set up with AI into the Trash (the Recycle Bin on Windows): computer.py's, through main.py's `trash`
        hook, on a thread of its own, outside the budget's turn (the folder isn't the budget): the system may take
        its time, and nothing holding the budget waits on it (a log-off's backup and save wait for the requests under
        way). When it can't, it's logged and the folder stays. Returns the thread, or None with no folder there."""
        folder = self._setup_folder()
        if folder is None or not folder.exists():
            return None
        self._trashing = threading.Thread(target=self._trash, args=(folder,), name="setup-folder-trash", daemon=True)
        self._trashing.start()
        return self._trashing

    def _trash(self, folder):
        try:
            trash = self.hooks.get("trash")
            if trash is None:
                raise OSError("only the app moves things to the Trash")
            trash(folder)
            log.info("Moved %s to the Trash", folder)
        except Exception as e:  # never stops setting up
            log.warning("Couldn't move %s to the Trash: %s", folder, e)

    def _setup_problems(self, c, setup):
        """What in a good setup file this budget can't take: a name its own groups or categories have (a card's
        payment category, a category in Income, a group of the app's renamed). Other names the budget has
        already are the ones used (_bring_over)."""
        problems = []
        groups = {r["name"].casefold(): r["name"] for r in c.execute(
            "SELECT name FROM category_groups WHERE role != 'normal'")}
        for g in setup.groups:
            if g.name.casefold() in groups:
                problems.append(f'Category group {g.name}: this budget has a category group of the app\'s own called '
                                f'"{groups[g.name.casefold()]}". Call the category group something else.')
        interest = c.execute("SELECT value FROM meta WHERE key = 'interest_category_id'").fetchone()
        interest = interest["value"] if interest else None
        for r in c.execute("SELECT c.id, c.name, c.debt_account_id, g.role FROM categories c "
                           "JOIN category_groups g ON g.id = c.group_id"):
            cat = next((x for x in setup.categories if x.name.casefold() == r["name"].casefold()), None)
            if cat is None or (r["role"] == "normal" and not r["debt_account_id"]) or str(r["id"]) == interest:
                continue
            problems.append(f'Leave out the category "{cat.name}": ' + (
                "it's the payment category of a card in this budget, which the app makes from the card's bank file."
                if r["debt_account_id"] else "this budget has it in Income."))
        return problems

    def _bring_over(self, c, setup):
        """A good setup file in: its groups and categories in its order, after any groups of yours (before
        the cards' group), each category's Budgeted and note; Interest & Fees becomes the app's own. A group
        or category of yours with the same name (in any capitalization) is the one used: a category moves into
        the file's group, shown, with the file's Budgeted and note. The months' figures are kept in meta
        (BROUGHT_OVER) until Start budgeting (_assign_brought_over). Inside the step's write."""
        order = [r["id"] for r in c.execute("SELECT id FROM category_groups WHERE role != 'income' ORDER BY sort, id")]
        roles = {r["id"]: r["role"] for r in c.execute("SELECT id, role FROM category_groups")}
        yours = [i for i, g in enumerate(order) if roles[g] == "normal"]
        at = yours[-1] + 1 if yours else 0
        groups = {r["name"].casefold(): r["id"] for r in c.execute(
            "SELECT id, name FROM category_groups WHERE role = 'normal'")}
        theirs = {r["name"].casefold() for r in c.execute("SELECT name FROM category_groups WHERE role != 'normal'")}
        interest = c.execute("SELECT value FROM meta WHERE key = 'interest_category_id'").fetchone()
        kept = {r["id"] for r in c.execute(  # the app's own, which an export's names step around (a setup file's are
            "SELECT c.id FROM categories c JOIN category_groups g ON g.id = c.group_id "  # refused: _setup_problems)
            "WHERE c.debt_account_id IS NOT NULL OR g.role != 'normal'")} - ({int(interest["value"])} if interest else set())
        figures = {}
        for g in setup.groups:
            gid = groups.get(g.name.casefold())
            if gid is None:
                name, n = g.name, 1
                while name.casefold() in theirs | set(groups):
                    n += 1
                    name = f"{g.name} {n}"
                gid = c.execute("INSERT INTO category_groups (name, sort) VALUES (?, 0)", (name,)).lastrowid
                groups[name.casefold()] = gid
                order.insert(at, gid)
                at += 1
            ids = [r["id"] for r in c.execute("SELECT id FROM categories WHERE group_id = ? ORDER BY sort, id", (gid,))]
            for cat in g.categories:
                found = next((r["id"] for r in c.execute("SELECT id, name FROM categories")
                              if r["name"].casefold() == cat.name.casefold()), None)
                if found in kept:
                    continue
                if found is None:
                    cid = c.execute("INSERT INTO categories (group_id, name, monthly_budget, note) VALUES (?, ?, ?, ?)",
                                    (gid, cat.name, cat.budgeted, cat.note)).lastrowid
                else:
                    cid = found
                    c.execute("UPDATE categories SET group_id = ?, hidden = 0, monthly_budget = ?, note = ? WHERE id = ?",
                              (gid, cat.budgeted, cat.note, cid))
                    if cid in ids:
                        ids.remove(cid)
                ids.append(cid)
                if cat.interest:
                    c.execute("INSERT INTO meta (key, value) VALUES ('interest_category_id', ?) "
                              "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (str(cid),))
                if cat.months:
                    figures[str(cid)] = {m: list(v) for m, v in cat.months.items()}
            for sort, i in enumerate(ids, start=1):
                c.execute("UPDATE categories SET sort = ? WHERE id = ?", (sort, i))
        for sort, gid in enumerate(order, start=1):
            c.execute("UPDATE category_groups SET sort = ? WHERE id = ?", (sort, gid))
        ledger.income_category(c)
        c.execute("INSERT INTO meta (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                  (BROUGHT_OVER, json.dumps({"from": setup.source, "months": setup.months, "categories": figures})))

    def _assign_brought_over(self, start):
        """Start budgeting with a setup file's figures kept (issue #212), once the budget's start S is chosen. F is
        the first of the file's months that's S or later: each category's Assigned there is what it carried in
        (Available − Assigned − Spent in F, a negative counting as $0.00) plus its Assigned; each later month of the
        file gets its own Assigned, future months included. The months from S up to F get nothing (Catch up fills
        them); with no month at S or later, nothing is assigned. The figures then leave meta. A write without a label:
        it clears ⌘Z (issue #42: undoing the step that brought the categories over would delete them under what's
        assigned to them now)."""
        kept = self.db.get_meta(BROUGHT_OVER)
        if kept is None:
            return
        kept = json.loads(kept)
        months = [m for m in kept.get("months", []) if m >= start]
        with self.db.write() as c:
            existing = {r["id"] for r in c.execute("SELECT id FROM categories")}
            for cid, figures in kept.get("categories", {}).items():
                if int(cid) not in existing:
                    continue  # deleted while setting up
                for i, month in enumerate(months):
                    assigned, spent, available = figures.get(month, (0, 0, 0))
                    amount = assigned + (max(0, available - assigned - spent) if i == 0 else 0)
                    if amount:
                        self._set_assigned(c, month, int(cid), amount)
            c.execute("DELETE FROM meta WHERE key = ?", (BROUGHT_OVER,))

    # ── categories ──

    @exposed
    def categories(self):
        """The category tree; `used` on each category: it can only be hidden, not deleted
        (the app's own Income and Interest & Fees count as used, and are `own`)."""
        with self.db.read() as c:
            tree, own = ledger.category_tree(c), ledger.own_category_ids(c)
            used = ledger.used_category_ids(c) | own
        for g in tree:
            for cat in g["categories"]:
                cat["used"], cat["own"] = cat["id"] in used, cat["id"] in own
        return tree

    @exposed
    def category_uses(self, category_id):
        """What a used category is used by, for the ✕'s "can't be deleted" message."""
        with self.db.read() as c:
            return ledger.category_uses(c, int(category_id))

    def _next_sort(self, c, table, where="", params=()):
        return c.execute(f"SELECT COALESCE(MAX(sort), 0) + 1 FROM {table} {where}", params).fetchone()[0]

    @exposed
    def add_group(self, name, before_id=None, first_category=False):
        """A new group, before `before_id` (the group whose + was clicked on the Budget
        page) or last; Income stays at the bottom whatever happens. With
        `first_category`, it starts with a "New Spending Category" to rename, in the same
        undo step."""
        name = _clean_name(name)
        with self.db.write(f"Add group {name}") as c:
            _group_name_free(c, name)
            gid = c.execute("INSERT INTO category_groups (name, sort) VALUES (?, 0)", (name,)).lastrowid
            groups = [r["id"] for r in c.execute(
                "SELECT id FROM category_groups WHERE role != 'income' AND id != ? ORDER BY sort, id", (gid,))]
            groups.insert(groups.index(before_id) if before_id in groups else len(groups), gid)
            for sort, g in enumerate(groups, start=1):
                c.execute("UPDATE category_groups SET sort = ? WHERE id = ?", (sort, g))
            if first_category:
                c.execute("INSERT INTO categories (group_id, name, sort) VALUES (?, ?, 1)",
                          (gid, _free_category_name(c, NEW_CATEGORY_NAME)))
            self.db.big_step(f"{name} and its category are deleted." if first_category else f"{name} is deleted.")
        return gid

    @exposed
    def rename_group(self, group_id, name):
        name = _clean_name(name)
        with self.db.write(f"Rename group to {name}") as c:
            _existing(c, "category_groups", group_id)
            _group_name_free(c, name, group_id)
            c.execute("UPDATE category_groups SET name = ? WHERE id = ?", (name, group_id))
        return True

    @exposed
    def delete_group(self, group_id):
        with self.db.write("Delete group") as c:
            g = _existing(c, "category_groups", group_id, "name, role")
            if g["role"] != "normal":
                raise UserError("This group is needed by the app and can't be deleted.")
            if c.execute("SELECT 1 FROM categories WHERE group_id = ?", (group_id,)).fetchone():
                raise UserError("Only an empty group can be deleted.")
            c.execute("DELETE FROM category_groups WHERE id = ?", (group_id,))
            self.db.big_step(f"{g['name']} comes back.")
        return True

    @exposed
    def move_group(self, group_id, before_id=None):
        """Dragged on the Budget page: before `before_id`, or last. Any group but Income,
        which stays at the bottom whatever happens; the cards' group moves too (its
        categories stay in it: move_category)."""
        with self.db.write("Move group") as c:
            g = c.execute("SELECT role FROM category_groups WHERE id = ?", (group_id,)).fetchone()
            if g is None:
                raise UserError("That group no longer exists.")
            if g["role"] == "income":
                raise UserError("Income stays at the bottom.")
            groups = [r["id"] for r in c.execute(
                "SELECT id FROM category_groups WHERE role != 'income' AND id != ? ORDER BY sort, id", (group_id,))]
            groups.insert(groups.index(before_id) if before_id in groups else len(groups), group_id)
            for sort, gid in enumerate(groups, start=1):
                c.execute("UPDATE category_groups SET sort = ? WHERE id = ?", (sort, gid))
        return True

    @exposed
    def set_group_collapsed(self, group_id, collapsed):
        """Folding a group isn't an undo step, and leaves undo as it is."""
        with self.db.write(keep_undo=True) as c:
            _existing(c, "category_groups", group_id)
            c.execute("UPDATE category_groups SET collapsed = ? WHERE id = ?", (1 if collapsed else 0, group_id))
        return True

    @exposed
    def add_category(self, group_id, name, before_id=None):
        """A new category in `group_id`, before `before_id` (the category whose + was
        clicked on the Budget page) or last. Never before the app's own Income, which has
        to stay first in its group."""
        name = _clean_name(name)
        with self.db.write(f"Add category {name}") as c:
            role = c.execute("SELECT role FROM category_groups WHERE id = ?", (group_id,)).fetchone()
            if role is None:
                raise UserError("That group no longer exists.")
            _category_name_free(c, name)
            ids = [r["id"] for r in c.execute("SELECT id FROM categories WHERE group_id = ? ORDER BY sort, id", (group_id,))]
            index = ids.index(before_id) if before_id in ids else len(ids)
            if role["role"] == "income":
                index = max(index, 1)
            cid = c.execute("INSERT INTO categories (group_id, name, sort) VALUES (?, ?, 0)", (group_id, name)).lastrowid
            ids.insert(index, cid)
            for sort, i in enumerate(ids, start=1):
                c.execute("UPDATE categories SET sort = ? WHERE id = ?", (sort, i))
            self.db.big_step(f"{name} is deleted.")
        return cid

    @exposed
    def rename_category(self, category_id, name):
        name = _clean_name(name)
        with self.db.write(f"Rename category to {name}") as c:
            row = c.execute("SELECT name, old_names FROM categories WHERE id = ?", (category_id,)).fetchone()
            if row is None:
                raise UserError("That category no longer exists.")
            _category_name_free(c, name, category_id)
            old = [n for n in row["old_names"].split("|") if n]
            if row["name"] != name and row["name"] not in old:
                old.append(row["name"])
            c.execute("UPDATE categories SET name = ?, old_names = ? WHERE id = ?", (name, "|".join(old), category_id))
        return True

    @exposed
    def delete_category(self, category_id):
        """Only a category never used (a typo just made): a used one can only be hidden
        (ledger.used_category_ids)."""
        with self.db.write("Delete category") as c:
            row = _existing(c, "categories", category_id, "name, debt_account_id")
            if row["debt_account_id"]:
                raise UserError("A card's payment category can't be deleted.")
            if int(category_id) in ledger.own_category_ids(c):
                raise UserError("This category is needed by the app and can't be deleted.")
            if int(category_id) in ledger.used_category_ids(c):
                raise UserError(f"{row['name']} has been used, so it can only be hidden.")
            c.execute("DELETE FROM categories WHERE id = ?", (category_id,))
            self.db.big_step(f"{row['name']} comes back.")
        return True

    @exposed
    def move_category(self, category_id, group_id, before_id=None):
        """Dragged in the Categories pop-up: into `group_id`, before `before_id` or last.
        Only between ordinary groups: a category moved into Income would count as income,
        all its history too, and the first one in Income is the app's own Income."""
        with self.db.write("Move category") as c:
            _move_category(c, int(category_id), int(group_id), before_id)
        return True

    @exposed
    def show_category(self, category_id, group_id):
        """A hidden category back in use, in the group its name was typed in: what adding
        a category with a hidden one's name offers instead of making a second."""
        with self.db.write("Show category") as c:
            row = c.execute("SELECT group_id, debt_account_id FROM categories WHERE id = ?", (category_id,)).fetchone()
            if row is None:
                raise UserError("That category no longer exists.")
            if row["debt_account_id"]:
                raise UserError("A card's payment category is shown when its card is open.")
            if row["group_id"] != int(group_id):
                _move_category(c, int(category_id), int(group_id))
            c.execute("UPDATE categories SET hidden = 0 WHERE id = ?", (category_id,))
        return True

    @exposed
    def set_category_hidden(self, category_id, hidden):
        with self.db.write("Hide category" if hidden else "Show category") as c:
            _existing(c, "categories", category_id)
            c.execute("UPDATE categories SET hidden = ? WHERE id = ?", (1 if hidden else 0, category_id))
        return True

    @exposed
    def set_monthly_budget(self, category_id, cents):
        value = None if cents in (None, "") else _amount(cents)
        if value is not None and value < 0:
            raise UserError("A budgeted amount can't be negative.")
        with self.db.write("Change budgeted amount") as c:
            _existing(c, "categories", category_id)
            c.execute("UPDATE categories SET monthly_budget = ? WHERE id = ?", (value, category_id))
        return True

    # ── the budget ──

    def _figures(self, c):
        """Every money figure, from one reading of the database (figures.Figures), the
        budget's own Overspending and Usual's months included. Use it inside the same
        db.read() or db.write()."""
        return Figures(c, self.today())

    @exposed
    def month(self, month=None):
        month = _month(month) if month is not None else month
        month = month or self.current_month()
        current = self.current_month()
        with self.db.read() as c:
            f = self._figures(c)
            figures = f.month(month)
            tree, start, first_month, missing = f.tree, f.start, f.first_month or current, f.without_balance
            review = c.execute("SELECT COUNT(*) FROM transactions WHERE status = 'review' AND substr(date,1,7) = ?",
                               (month,)).fetchone()[0]
        groups = []
        for g in tree:
            if g["role"] == "income":
                continue
            cats = [{"id": cat["id"], "name": cat["name"], "hidden": cat["hidden"], "monthly_budget": cat["monthly_budget"],
                     "debt_account_id": cat["debt_account_id"], **figures["categories"][cat["id"]]}
                    for cat in g["categories"]]
            groups.append({"id": g["id"], "name": g["name"], "role": g["role"], "collapsed": g["collapsed"],
                           "categories": cats, **figures["groups"][g["id"]]})
        nav_from = min(first_month, start or current)
        nav_to = add_months(current, 3)
        return {
            "month": month, "current_month": current, "budget_start": start,
            "before_start": bool(start) and month < start, "is_past": month < current,
            "months": months_between(nav_from, max(nav_to, month)),
            "summary": figures["summary"], "groups": groups, "missing_balances": missing,
            "to_review": review, "future_short": figures["short_later"], "overspending": f.overspending,
        }

    def _assigned(self, c, month, category_id):
        row = c.execute("SELECT assigned FROM budget WHERE month = ? AND category_id = ?", (month, category_id)).fetchone()
        return row["assigned"] if row else 0

    def _set_assigned(self, c, month, category_id, cents):
        c.execute("INSERT INTO budget (month, category_id, assigned) VALUES (?, ?, ?) "
                  "ON CONFLICT(month, category_id) DO UPDATE SET assigned = excluded.assigned",
                  (month, category_id, int(cents)))

    @exposed
    def set_assigned(self, month, category_id, cents):
        month = _month(month)
        cents = _amount(cents)
        with self.db.write("Assign money") as c:
            _existing(c, "categories", category_id)
            self._set_assigned(c, month, category_id, cents)
        return self.month(month)

    @exposed
    def move_money(self, month, from_id, to_id, cents):
        month = _month(month)
        cents = _amount(cents)
        if cents <= 0:
            raise UserError("Enter an amount to move.")
        with self.db.write("Move money") as c:
            for category_id in (from_id, to_id):
                if category_id:
                    _existing(c, "categories", category_id)
            if from_id:
                self._set_assigned(c, month, from_id, self._assigned(c, month, from_id) - cents)
            if to_id:
                self._set_assigned(c, month, to_id, self._assigned(c, month, to_id) + cents)
        return self.month(month)

    @exposed
    def assign_plan(self, month, amount=None):
        month = _month(month)
        """How to share out money (a paycheque, or everything ready to assign): see
        Figures.assign_plan."""
        with self.db.read() as c:
            f = self._figures(c)
            plan = f.assign_plan(month, amount)
            tree = f.tree
        names = {cat["id"]: (cat["name"], g["name"]) for g in tree for cat in g["categories"]}
        for item in plan["plan"]:
            item["name"], item["group"] = names[item["category_id"]]
        plan["without_monthly_amount"] = [cat["name"] for g in tree if g["role"] != "income" for cat in g["categories"]
                                          if cat["monthly_budget"] is None and not cat["hidden"]
                                          and not cat["debt_account_id"]]
        return plan

    @exposed
    def assign_left(self, month, amount, allocations):
        """Assign money…'s "Left over" as you type: see Figures.assign_left."""
        with self.db.read() as c:
            return {"left_over": self._figures(c).assign_left(month, _amount(amount), allocations or [])}

    @exposed
    def apply_plan(self, month, allocations):
        month = _month(month)
        with self.db.write("Assign paycheque") as c:
            for a in allocations:
                cents = int(a["amount"])
                if cents:
                    cid = int(a["category_id"])
                    _existing(c, "categories", cid)
                    self._set_assigned(c, month, cid, self._assigned(c, month, cid) + cents)
        return self.month(month)

    @exposed
    def catch_up(self, month):
        month = _month(month)
        """Assigns exactly what was spent, so no category ends the month overspent. For
        catching up on months gone by."""
        with self.db.write("Catch up month") as c:
            self._catch_up(c, [month])
        return self.month(month)

    def _catch_up(self, c, months):
        changes = self._figures(c).catch_up(months)
        if changes is None:
            raise UserError("That month is before the budget starts.")
        for (month, category_id), cents in changes.items():
            self._set_assigned(c, month, category_id, cents)

    @exposed
    def catch_up_all(self):
        """Catches up every month from the start of the budget to last month."""
        start = self.budget_start()
        if not start:
            raise UserError("Set a start month first.")
        months = months_between(start, add_months(self.current_month(), -1))
        with self.db.write("Catch up past months") as c:
            self._catch_up(c, months)
            if months:
                self.db.big_step(
                    f"What's assigned in {month_name(months[0])} goes back to what it was." if len(months) == 1 else
                    f"What's assigned from {month_name(months[0])} to {month_name(months[-1])} goes back to what it was.")
        return self.month(self.current_month())

    @exposed
    def category_detail(self, category_id, month=None):
        month = _month(month) if month is not None else month
        month = month or self.current_month()
        with self.db.read() as c:
            cat = c.execute("SELECT * FROM categories WHERE id = ?", (category_id,)).fetchone()
            if cat is None:
                raise UserError("That category no longer exists.")
            f = self._figures(c)
            history = f.history(category_id)
            spent = self._spent(c, f, [category_id], month)
            recurring = subscriptions.for_category(c, self.today(), category_id)
        return {"id": cat["id"], "name": cat["name"], "monthly_budget": cat["monthly_budget"],
                "debt_account_id": cat["debt_account_id"], "note": cat["note"], "hidden": cat["hidden"], **history,
                "spent": spent, "recurring": recurring, "month": month}

    @exposed
    def spent_detail(self, month, category_id=None, group_id=None):
        month = _month(month)
        """What makes up a category's (or a group's) Spent on the Budget page in a month:
        every transaction and split line, adding up to that figure."""
        with self.db.read() as c:
            if group_id:
                group = c.execute("SELECT name FROM category_groups WHERE id = ?", (group_id,)).fetchone()
                if group is None:
                    raise UserError("That group no longer exists.")
                name = group["name"]
                ids = [r["id"] for r in c.execute("SELECT id FROM categories WHERE group_id = ?", (group_id,))]
            else:
                cat = c.execute("SELECT name FROM categories WHERE id = ?", (category_id,)).fetchone()
                if cat is None:
                    raise UserError("That category no longer exists.")
                name, ids = cat["name"], [category_id]
            spent = self._spent(c, self._figures(c), ids, month)
        return {"name": name, "month": month, "group": bool(group_id), **spent}

    def _spent(self, c, f, category_ids, month):
        """The lines behind these categories' Spent in `month` (Figures.spent), with what
        the page shows for each: the payee and account, or a label for money that isn't a
        transaction."""
        if not category_ids:
            return {"lines": [], "total": 0, "transactions": []}
        spent = f.spent(category_ids, month)
        names = ledger.category_names(c)
        income = ledger.income_category_ids(c)
        lines = []
        for line in spent["lines"]:
            line = dict(line)
            if "moved_from" in line:
                source = line.pop("moved_from")
                line["label"] = ("Set aside for card spending not in a category yet" if source is None else
                                 f"{names.get(source, 'A deleted category')} on the card (you owe less)" if source in income
                                 else f"Set aside for card spending in {names.get(source, 'a deleted category')}")
            lines.append(line)
        txns = {t["id"]: t for t in self._transactions(c, {"ids": sorted({l["id"] for l in lines if l["id"]})},
                                                       limit=100000)} if lines else {}
        for line in lines:
            t = txns.get(line["id"])
            line["category_name"] = names.get(line["category_id"])
            if t:
                line.update(payee_name=t["payee_name"] or t["raw_name"], account_name=t["account_name"],
                            full_amount=t["amount"], status=t["status"], note=t["note"],
                            subscription_name=t["subscription_name"])
                if line.get("payment"):
                    line["label"] = f"Paid to the card from {t['account_name']}"
        lines.sort(key=lambda l: (l["date"] or "", l["id"] or 0), reverse=True)  # money moved in goes last
        return {"lines": lines, "total": spent["total"], "transactions": list(txns.values())}

    @exposed
    def set_category_note(self, category_id, note):
        """Saved as it's typed, so it isn't an undo step, and it leaves undo as it is."""
        note = str(note or "")
        if len(note) > 5000:
            raise UserError("That note is too long.")
        with self.db.write(keep_undo=True) as c:
            _existing(c, "categories", category_id)
            c.execute("UPDATE categories SET note = ? WHERE id = ?", (note, category_id))
        return True

    # ── dashboard ──

    @exposed
    def dashboard(self, months=None):
        """The page the app opens on: Ready to assign, the inbox, this month's overspent
        categories, cash and what's owed; net worth at the end of each month; then what each
        category spent (the same figures as Spent). All over the last `months` whole months
        (3, 6, 12 or "all"; by default the Dashboard's saved choice) and this month so far.
        Each whole month is compared with the category's Usual for it (the whole months
        before it) and marked when it's above usual: at least $25 and 25% more. Both charts
        show the same months; one before every account has data isn't `complete`."""
        months = self.settings.get()["dashboard_months"] if months is None else months
        if months not in DASHBOARD_MONTHS or isinstance(months, bool):
            raise UserError("Pick 3, 6 or 12 months, or All.")
        current = self.current_month()
        inbox = self.counts()["inbox"]
        with self.db.read() as c:
            f = self._figures(c)
            figures = f.month(current)
            tree, coverage, first_month = f.tree, f.coverage, f.first_month or current
            cols = months_between(first_month if months == "all" else max(first_month, add_months(current, -months)),
                                  current)
            spending = f.spending(cols)
            worth = f.worth(cols)
            now = f.balances()
            missing = f.without_balance
        names = {cat["id"]: cat for g in tree for cat in g["categories"]}
        group_names = {g["id"]: g["name"] for g in tree}
        groups = [{"id": g["id"], "name": group_names[g["id"]], "spent": g["spent"], "above": g["above"],
                   "categories": [{**x, "name": names[x["id"]]["name"], "hidden": bool(names[x["id"]]["hidden"])}
                                  for x in g["categories"]]}
                  for g in spending["groups"]]
        overspent = sorted(({"id": cid, "name": names[cid]["name"], "amount": amount} for cid, amount in figures["overspent"]),
                           key=lambda x: -x["amount"])
        summary = figures["summary"]
        return {
            "month": current, "summary": summary, "overspending": f.overspending,
            "inbox": inbox, "waiting": summary["waiting"] if summary else 0, "overspent": overspent,
            "overspent_total": figures["overspent_total"],
            "cash": now["cash"], "owed": now["owed"], "has_debt": now["has_debt"],
            "missing_balances": missing, "net_worth": worth,
            "spending": {"range": months, "usual_months": f.usual_months, "income": spending["income"],
                         "total": spending["total"], "difference": spending["difference"],
                         "above_usual": spending["above_usual"], "groups": groups,
                         "income_group": next((g["id"] for g in tree if g["role"] == "income"), None),
                         "months": [{"month": m, "so_far": m == current, "complete": m >= coverage} for m in cols]},
        }

    # ── inbox ──

    @exposed
    def inbox(self):
        """The Inbox page: its items (Inbox.view: suggestions, today's reason, question,
        group key and guess on each), what was categorized automatically from recent
        imports, and the notices above them."""
        with self.db.read() as c:
            view = self._inbox(c).view()
            rows = {t["id"]: t for t in self._transactions(c, {"status": "review"}, limit=-1)}  # all of them
            items = [{**rows[item["id"]], **item} for item in view["items"] if item["id"] in rows]
            categorized = self._transactions(c, {"ids": view["categorized"]}, limit=300) if view["categorized"] else []
            alerts = [{"type": "duplicate", **d} for d in ledger.duplicate_accounts(c)]
            copies = {a["account_id"] for a in alerts}
            for a in c.execute("SELECT id, name, kind FROM accounts WHERE anchor_date IS NULL AND closed = 0"):
                if a["id"] in copies:
                    continue  # merge it rather than give it a balance
                alerts.append({"type": "balance", "account_id": a["id"], "is_debt": ledger.is_debt(a["kind"]),
                               "text": f"What's the balance of {a['name']}? The app needs it once to show balances."})
        return {"items": items, "categorized": categorized, "alerts": alerts, "files": self.pending_files(),
                "counts": self.counts()}

    @exposed
    def categorize(self, txn_ids, category_id, recheck_payee=False):
        """You put these inbox items (one, or a group) in a category. `recheck_payee`: a
        recurring charge's other waiting charges follow the category it learnt, and the rest of
        their payee that the app is now sure of is categorized too; "One at a time" in the inbox
        turns that off (issue #63)."""
        txn_ids = [int(i) for i in txn_ids]
        label = "Categorize transaction" if len(txn_ids) == 1 else f"Categorize {len(txn_ids)} transactions"
        with self.db.write(label) as c:
            out = self._inbox(c).categorize(txn_ids, category_id, recheck_payee)
            total = figures.transactions_total(c, txn_ids)
        return {**self.counts(), "also_categorized": out.also, "question": out.question, "total": total}

    @exposed
    def accept_all(self, txn_ids):
        """Accept all in the inbox: each of these items goes to its own guess (none: left)."""
        with self.db.write("Accept all") as c:
            out = self._inbox(c).accept_all([int(i) for i in txn_ids])
            n = out.categorized + out.also
            self.db.big_step(f"{_count(n, 'transaction')} {'goes' if n == 1 else 'go'} back to the Inbox.")
        return {**self.counts(), "categorized": out.categorized, "also_categorized": out.also}

    @exposed
    def remove_adjustment(self, txn_id):
        """"The $300.00 your balance adjustment stood for has arrived": Remove it (Inbox.remove_adjustment)."""
        with self.db.write("Remove balance adjustment") as c:
            self._inbox(c).remove_adjustment(int(txn_id))
        return self.counts()

    @exposed
    def keep_both(self, txn_id):
        """…or Keep both (Inbox.keep_both)."""
        with self.db.write("Keep both") as c:
            self._inbox(c).keep_both(int(txn_id))
        return self.counts()

    @exposed
    def same_payee(self, txn_id, same):
        with self.db.write("Payee match") as c:
            _existing(c, "transactions", int(txn_id))
            self._inbox(c).same_payee(int(txn_id), same)
        return self.counts()

    @exposed
    def link_subscription(self, txn_id, sub_id):
        """This charge is a subscription you track, at a new price."""
        with self.db.write("New subscription price") as c:
            _existing(c, "transactions", int(txn_id))
            _existing(c, "subscriptions", int(sub_id))
            self._inbox(c).new_price(int(txn_id), int(sub_id))
        return self.counts()

    @exposed
    def subscription_from_transaction(self, txn_id, name, category_id=None, cadence="monthly", kind="subscription",
                                      pricing="fixed", ends_on=None, amount=None, note=""):
        """This charge is a new subscription: track it from here on (at its price, unless
        `amount` says otherwise)."""
        name = _clean_name(name)
        with self.db.write(f"Track {name}") as c:
            txn = _existing(c, "transactions", txn_id, "*")
            if txn["amount"] >= 0 or txn["payee_id"] is None:
                raise UserError("Only a charge can start a subscription.")
            category_id = int(category_id) if category_id else txn["category_id"]
            if category_id:
                ledger.check_category(c, category_id)
            price = abs(_amount(amount, "price")) if amount else -txn["amount"]
            sub_id = subscriptions.create(c, txn["payee_id"], name, price, cadence, kind, category_id, pricing,
                                          _end_date(ends_on))
            if note:
                c.execute("UPDATE subscriptions SET note = ? WHERE id = ?", (str(note).strip(), sub_id))
            c.execute("UPDATE transactions SET subscription_id = ? WHERE id = ?", (sub_id, txn_id))
            self._inbox(c).recheck([txn["payee_id"]])
        return {"subscription_id": sub_id, "counts": self.counts()}

    @exposed
    def not_a_subscription(self, txn_id):
        """The person says this charge isn't recurring: don't ask about this payee at this
        price again, and don't suggest it on the Subscriptions page."""
        with self.db.write("Not a subscription") as c:
            _existing(c, "transactions", txn_id)
            txn = c.execute("SELECT t.*, p.name AS payee_name FROM transactions t JOIN payees p ON p.id = t.payee_id "
                            "WHERE t.id = ?", (txn_id,)).fetchone()
            if txn is None or txn["amount"] >= 0:
                return False
            price = -txn["amount"]
            ids = [t["id"] for t in c.execute(
                "SELECT id, amount FROM transactions WHERE payee_id = ? AND amount < 0 AND subscription_id IS NULL",
                (txn["payee_id"],)) if subscriptions.same_price(-t["amount"], price)]
            subscriptions.dismiss(c, {"name": txn["payee_name"], "payee_id": txn["payee_id"], "amount": price,
                                      "cadence": "monthly", "account_id": txn["account_id"], "transaction_ids": ids})
        return True

    @exposed
    def set_always_ask(self, payee_id, always_ask):
        """Switches a payee's Always ask on or off. Switched off, its waiting transactions
        the app is now sure about are categorized. Returns how many."""
        with self.db.write("Change payee setting") as c:
            _existing(c, "payees", payee_id)
            return self._inbox(c).set_always_ask(payee_id, always_ask)

    # ── transactions ──

    # The Transactions page's rows: one FROM for the list and for its total (figures.rows_total).
    _ROWS_FROM = """FROM transactions t
              LEFT JOIN payees p ON p.id = t.payee_id
              JOIN accounts a ON a.id = t.account_id
              LEFT JOIN categories cat ON cat.id = t.category_id
              LEFT JOIN accounts ta ON ta.id = t.transfer_account_id
              LEFT JOIN subscriptions sub ON sub.id = t.subscription_id AND sub.status != 'ignored'"""

    def _transaction_filter(self, filters):
        """(the FROM and WHERE, their parameters) for a Transactions-page filter."""
        where, params = ["1 = 1"], []
        f = filters or {}
        if f.get("account_id"):
            where.append("t.account_id = ?"); params.append(int(f["account_id"]))
        if f.get("category_id"):
            where.append("(t.category_id = ? OR t.id IN (SELECT transaction_id FROM splits WHERE category_id = ?))")
            params += [int(f["category_id"])] * 2
        if f.get("month"):
            where.append("t.date BETWEEN ? AND ?"); params += [first_day(f["month"]), last_day(f["month"])]
        if f.get("status"):
            where.append("t.status = ?"); params.append(f["status"])
        if f.get("ids"):
            where.append(f"t.id IN ({','.join('?' * len(f['ids']))})"); params += [int(i) for i in f["ids"]]
        if f.get("import_ids"):
            where.append(f"t.import_id IN ({','.join('?' * len(f['import_ids']))})"); params += list(f["import_ids"])
        if f.get("uncategorized"):
            where.append("t.category_id IS NULL AND t.is_split = 0 AND t.transfer_account_id IS NULL")
        if f.get("search"):
            q = f"%{f['search'].strip()}%"
            where.append("(p.name LIKE ? OR t.raw_name LIKE ? OR t.raw_memo LIKE ? OR t.note LIKE ? "
                         "OR sub.name LIKE ? OR printf('%.2f', abs(t.amount) / 100.0) LIKE ?)")
            params += [q, q, q, q, q, q]
        return f"{self._ROWS_FROM} WHERE {' AND '.join(where)}", params

    def _transactions(self, c, filters, limit=500, order="t.date DESC, t.id DESC"):
        f = filters or {}
        rows_sql, params = self._transaction_filter(f)
        rows = c.execute(
            f"""
            SELECT t.*, p.name AS payee_name, p.always_ask, a.name AS account_name,
                   a.kind AS account_kind, cat.name AS category_name, ta.name AS transfer_account_name,
                   sub.name AS subscription_name
              {rows_sql}
             ORDER BY {order} LIMIT {int(limit)}
            """, params).fetchall()
        out = []
        for r in rows:
            d = {k: r[k] for k in ("id", "date", "amount", "account_id", "account_name", "account_kind", "payee_id",
                                   "payee_name", "always_ask", "category_id", "category_name", "status",
                                   "reason", "note", "is_split", "transfer_account_id", "transfer_account_name",
                                   "transfer_id", "raw_name", "raw_memo", "bank_category", "refund_of",
                                   "subscription_id", "subscription_name", "import_id")}
            d["manual"] = r["fingerprint"] is None and r["fitid"] is None
            # Bank entries are never asked about, and a transfer isn't categorized.
            d["can_always_ask"] = bool(r["payee_id"]) and r["hint"] not in TRANSFER_OR_BANK_ENTRY_HINTS
            if r["is_split"]:
                d["splits"] = _rows(c.execute(
                    "SELECT s.id, s.category_id, s.amount, s.note, cat.name AS category_name FROM splits s "
                    "LEFT JOIN categories cat ON cat.id = s.category_id WHERE s.transaction_id = ? ORDER BY s.id",
                    (r["id"],)))
                if f.get("category_id"):  # looking at one category: this split's line in it
                    d["category_amount"] = figures.category_amount(d["splits"], f["category_id"])
            out.append(d)
        return out

    @exposed
    def transactions(self, filters=None):
        """The newest `limit` (default 500) transactions a filter matches, how many it matches
        in all (`count`) and what they add up to (`total`: all of them, and a split counts only
        its line in the category being looked at; see figures.rows_total)."""
        f = filters or {}
        with self.db.read() as c:
            items = self._transactions(c, f, limit=f.get("limit", 500))
            rows_sql, params = self._transaction_filter(f)
            count, total = figures.rows_total(c, rows_sql, params, f.get("category_id"))
        return {"items": items, "total": total, "count": count}

    @exposed
    def rename_payee(self, payee_id, name):
        with self.db.write("Rename payee") as c:
            _existing(c, "payees", payee_id)
            return ledger.rename_payee(c, payee_id, name)

    @exposed
    def payees(self):
        with self.db.read() as c:
            return _rows(c.execute("SELECT id, name, always_ask FROM payees ORDER BY name COLLATE NOCASE"))

    @exposed
    def update_transaction(self, txn_id, changes):
        """Changes a transaction from anywhere but the inbox's suggestions: its payee, its
        category (only this transaction: its payee isn't re-checked, nor do a recurring
        charge's other charges follow; no category sends it back to the inbox), its note, a
        transfer or not, and the date and amount of one added by hand. Returns `question`:
        "What's this for?" when the category makes it look like a recurring charge, else None;
        `added_to` / `removed_from`: the account kept by hand the app added a transfer's other
        half to, or removed the one it added from (issue #75), else None."""
        changes = dict(changes or {})
        question = added_to = removed_from = None
        with self.db.write("Edit transaction") as c:
            txn = c.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
            if txn is None:
                raise UserError("That transaction no longer exists.")
            inbox = self._inbox(c)
            manual = txn["fingerprint"] is None and txn["fitid"] is None
            if "payee" in changes and changes["payee"] is not None:
                ledger.set_payee(c, txn_id, _clean_name(changes["payee"]))
            if "category_id" in changes:
                if changes["category_id"]:
                    question = inbox.categorize([txn_id], changes["category_id"]).question
                else:
                    removed_from = inbox.send_back(txn_id)
            if "note" in changes:
                c.execute("UPDATE transactions SET note = ? WHERE id = ?", (str(changes["note"] or ""), txn_id))
            if manual:
                if changes.get("date"):
                    c.execute("UPDATE transactions SET date = ? WHERE id = ?", (_date(changes["date"]), txn_id))
                if changes.get("amount") is not None:
                    new_amount = _amount(changes["amount"])
                    now = c.execute("SELECT amount, is_split, transfer_id FROM transactions WHERE id = ?",
                                    (txn_id,)).fetchone()
                    if new_amount != now["amount"]:
                        # Its split lines and its other half would be left at the old amount.
                        if now["is_split"]:
                            raise UserError("Unsplit it first, then change the amount.")
                        if now["transfer_id"]:
                            raise UserError("This is a transfer: change it as Not a transfer first.")
                    c.execute("UPDATE transactions SET amount = ? WHERE id = ?", (new_amount, txn_id))
            if "transfer_account_id" in changes:
                if changes["transfer_account_id"]:
                    _existing(c, "accounts", int(changes["transfer_account_id"]))
                    added_to = inbox.mark_transfer(txn_id, int(changes["transfer_account_id"]))
                else:
                    removed_from = inbox.not_a_transfer(txn_id)
        return {"question": question, "added_to": added_to, "removed_from": removed_from}

    @exposed
    def split_transaction(self, txn_id, parts):
        with self.db.write("Split transaction") as c:
            self._inbox(c).split(int(txn_id), parts)
        return True

    @exposed
    def unsplit_transaction(self, txn_id):
        """Unsplitting sends it back to the inbox, to wait for you."""
        with self.db.write("Unsplit transaction") as c:
            self._inbox(c).send_back(int(txn_id))
        return True

    @exposed
    def add_transaction(self, account_id, date, payee, amount, category_id=None, note=""):
        """Adds a transaction by hand (Inbox.add_by_hand). Returns {'id', 'question'}: the
        question is "What's this for?" when its category makes it look recurring."""
        if not date:
            raise UserError("Enter a date.")
        date = _date(date)
        amount = _amount(amount)
        if amount == 0:
            raise UserError("Enter an amount.")
        with self.db.write("Add transaction") as c:
            acct = c.execute("SELECT name, closed FROM accounts WHERE id = ?", (int(account_id),)).fetchone()
            if acct is None:
                raise UserError("That account no longer exists.")
            if acct["closed"]:
                raise UserError(f"{acct['name']} is closed.")
            added = self._inbox(c).add_by_hand(int(account_id), date, _clean_name(payee) if payee else None, amount,
                                               category_id or None, note)
        return {"id": added.id, "question": added.question}

    @exposed
    def delete_transaction(self, txn_id):
        """Deletes a transaction. Its other half, if it was a transfer, is the app's to
        decide about again."""
        with self.db.write("Delete transaction") as c:
            _existing(c, "transactions", txn_id)
            others = transfers.unlink(c, txn_id)[1:]
            c.execute("DELETE FROM transactions WHERE id = ?", (txn_id,))
            self._inbox(c).ask_again(others, "Its other half was deleted")
        return self.counts()

    # ── accounts ──

    def _accounts(self, c):
        out = []
        duplicates = {d["account_id"]: d for d in ledger.duplicate_accounts(c)}
        used = ledger.used_account_ids(c)
        for a in c.execute("SELECT * FROM accounts ORDER BY closed, sort, id").fetchall():
            stats = c.execute("SELECT MIN(date) AS first, MAX(date) AS last, COUNT(*) AS n FROM transactions "
                              "WHERE account_id = ?", (a["id"],)).fetchone()
            last_import = c.execute("SELECT MAX(imported_at) FROM imports WHERE account_id = ?", (a["id"],)).fetchone()[0]
            balance = ledger.account_balance(c, a["id"])
            # The day `balance` is for: it counts every transaction, so the later of its own date and the last one's.
            balance_date = max(a["anchor_date"], stats["last"] or "") if balance is not None else None
            out.append({**dict(a), "balance": balance, "balance_date": balance_date, "is_debt": ledger.is_debt(a["kind"]),
                        "kind_label": ledger.KIND_LABELS.get(a["kind"], a["kind"]), "first_date": stats["first"],
                        "last_date": stats["last"], "transactions": stats["n"], "last_import": last_import,
                        "duplicate_of": duplicates.get(a["id"]), "used": a["id"] in used})
        return out

    @exposed
    def accounts(self):
        with self.db.read() as c:
            return self._accounts(c)

    @exposed
    def bank_names(self):
        """Suggestions for an account's bank: the banks already used, then well-known ones."""
        with self.db.read() as c:
            used = [r["bank"] for r in c.execute("SELECT DISTINCT bank FROM accounts WHERE bank IS NOT NULL ORDER BY bank")]
        return used + [b for b in banks.SUGGESTED if b not in used]

    @exposed
    def add_account(self, name, kind, balance=None, date=None, bank=None, in_favour=False):
        date = _date(date) if date else date
        name, bank = _name_with_bank(name, bank)
        with self.db.write(f"Add account {name}") as c:
            if c.execute("SELECT 1 FROM accounts WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
                raise UserError("There's already an account with that name.")
            account_id = ledger.create_account(c, name, kind, bank=bank)
            if balance not in (None, ""):
                cents = _amount(balance)
                c.execute("UPDATE accounts SET anchor_date = ?, anchor_balance = ?, anchor_source = 'typed' WHERE id = ?",
                          (date or self.today(), _balance_sign(kind, cents, in_favour), account_id))
            self.db.big_step(f"{name} is deleted.")
        return account_id

    @exposed
    def update_account(self, account_id, changes):
        changes = dict(changes or {})
        label = "Edit account"
        if set(changes) == {"closed"}:
            label = "Close account" if changes["closed"] else "Reopen account"
        with self.db.write(label) as c:
            _existing(c, "accounts", account_id)
            if "name" in changes:
                name = _clean_name(changes["name"])
                if c.execute("SELECT 1 FROM accounts WHERE name = ? COLLATE NOCASE AND id != ?",
                             (name, account_id)).fetchone():
                    raise UserError("There's already an account with that name.")
                c.execute("UPDATE accounts SET name = ? WHERE id = ?", (name, account_id))
                c.execute("UPDATE categories SET name = ? WHERE debt_account_id = ?", (f"{name} payment", account_id))
            if "bank" in changes:
                c.execute("UPDATE accounts SET bank = ? WHERE id = ?", (_clean_bank(changes["bank"]), account_id))
            if "apr" in changes:
                apr = changes["apr"]
                c.execute("UPDATE accounts SET apr = ? WHERE id = ?", (None if apr in (None, "") else _rate(apr), account_id))
            if "planned_payment" in changes:
                p = changes["planned_payment"]
                c.execute("UPDATE accounts SET planned_payment = ? WHERE id = ?",
                          (None if p in (None, "") else _amount(p), account_id))
            if "closed" in changes:
                c.execute("UPDATE accounts SET closed = ? WHERE id = ?", (1 if changes["closed"] else 0, account_id))
        return True

    @exposed
    def set_balance(self, account_id, cents, date=None, in_favour=False):
        """The balance the bank shows at the end of `date` (default today; for a card or line of
        credit: what you owe, as a positive number, or with `in_favour` what you're owed: an
        overpaid card). Every other balance is worked out from this one. The balance the app already
        has for that day changes nothing (issue #135): onboarding's 3. Balances saves every box, and
        a file's balance left as it is keeps its date and its check. Any other is a typed balance:
        the next file's balance replaces it as it is (no balance adjustment), and checks start again
        from that file's. It stands for everything, so the app's balance adjustments waiting for the
        account go (issue #137); yours stay. On a card's file balance, *In your favour* changed also
        settles how its files write a balance above zero, like the answer to "Is $120.50 what you
        owe…?" (issue #143): unticked (the balance for that day above zero, given as owing), for a
        file balance read as in your favour, what you owe; ticked (owing, given as in your favour), as
        the files write it. Only the amount changed says nothing, and so does a balance no file gave
        (typed: what the bank shows now, which can really have changed sign since)."""
        date = _date(date) if date else date
        with self.db.write("Set balance") as c:
            acct = c.execute("SELECT kind, anchor_source, anchor_balance FROM accounts WHERE id = ?",
                             (account_id,)).fetchone()
            if acct is None:
                raise UserError("That account no longer exists.")
            value = _balance_sign(acct["kind"], _amount(cents), in_favour)
            day = date or self.today()
            shown = ledger.account_balance(c, account_id, day)  # what 3. Balances showed for that day
            if shown != value:
                if ledger.is_debt(acct["kind"]) and acct["anchor_source"] == "file":
                    if acct["anchor_balance"] > 0 and shown > 0 > value:
                        importer.remember_positive(c, account_id, "owed")
                    elif shown < 0 < value:
                        importer.remember_positive(c, account_id, "favour")
                self._inbox(c).drop_adjustments(account_id)
                c.execute("UPDATE accounts SET anchor_date = ?, anchor_balance = ?, anchor_source = 'typed', "
                          "check_from = NULL WHERE id = ?", (day, value, account_id))
        return self.accounts()

    @exposed
    def reconcile(self, account_id, cents, in_favour=False):
        """The bank shows a different balance: add a balance adjustment for the difference today,
        waiting in the Inbox. It doesn't end the balance check (issue #137): it stands for what's
        happened since the newest file's balance, and a file's balance as new as it, from a later
        import, takes it over (ledger.balance_difference). It changes the balance after everything
        imported, never the days before, whatever the day: on the day of a file's balance it comes
        after it (ledger.account_balance); on the day of a balance no file gave (typed, or a file's
        from before version 7 said which), the bank's balance becomes that day's, the adjustment in it."""
        with self.db.write("Balance adjustment") as c:
            acct = c.execute("SELECT kind, anchor_date FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if acct is None:
                raise UserError("That account no longer exists.")
            target = _balance_sign(acct["kind"], _amount(cents), in_favour)
            ours = ledger.account_balance(c, account_id)
            if ours is None:
                raise UserError("Set this account's balance first.")
            diff = target - ours
            if diff == 0:
                return {"adjusted": 0}
            day = max(self.today(), acct["anchor_date"])
            if day == acct["anchor_date"] and ledger.anchor_import(c, account_id) is None:
                c.execute("UPDATE accounts SET anchor_balance = anchor_balance + ?, anchor_source = 'typed' WHERE id = ?",
                          (diff, account_id))
            payee = ledger.get_or_create_payee(c, ledger.ADJUSTMENT_PAYEE, "bank")
            txn_id = c.execute("INSERT INTO transactions (account_id, date, amount, payee_id, hint, category_id, status, "
                               "reason, after_import) VALUES (?, ?, ?, ?, ?, NULL, 'review', ?, ?)",
                               (account_id, day, diff, payee, ADJUSTMENT, ledger.CHECK_BALANCE_REASON,
                                ledger.newest_balance_import(c, account_id))).lastrowid
            self._inbox(c).arrive([txn_id])  # it waits for you: no guess, never in Accept all
        return {"adjusted": diff}

    @exposed
    def merge_accounts(self, from_id, into_id):
        """`from_id` is the same account as `into_id`: see ledger.merge_accounts()."""
        with self.db.write("Merge accounts") as c:
            copy = _existing(c, "accounts", from_id, "name")
            name = _existing(c, "accounts", into_id, "name")
            ended = ledger.adjustments_a_merge_ends(c, int(from_id), int(into_id))
            moved, dropped, unpaired, asked = ledger.merge_accounts(c, int(from_id), int(into_id))
            inbox = self._inbox(c)
            inbox.ask_again(unpaired, f"No longer a transfer: both halves are in {name['name']}")
            inbox.ask_again(asked, "Its other half is a duplicate of one you decided about")
            inbox.drop_adjustments(int(into_id), ended)  # a balance that isn't checked won (issue #147)
            inbox.check_balance(int(into_id))  # the copy's transactions may be what the balance was missing
            self.db.big_step(f"{copy['name']} comes back as an account of its own, with its transactions.")
        log.info("Merged account %s into %s: %d moved, %d duplicates dropped", from_id, into_id, moved, dropped)
        return {"into": name["name"], "moved": moved, "dropped": dropped, "counts": self.counts()}

    @exposed
    def delete_account(self, account_id):
        """Only an account never used: a used one can only be closed (ledger.used_account_ids)."""
        with self.db.write("Delete account") as c:
            row = _existing(c, "accounts", account_id, "name")
            if int(account_id) in ledger.used_account_ids(c):
                raise UserError(f"{row['name']} has been used, so it can only be closed.")
            c.execute("DELETE FROM accounts WHERE id = ?", (account_id,))
            self.db.big_step(f"{row['name']} comes back.")
        return True

    @exposed
    def debt(self):
        """Each card / line of credit: what's owed, what's set aside, interest, and a payoff
        estimate (Figures.debts)."""
        with self.db.read() as c:
            debts = self._figures(c).debts()
            accounts = {r["id"]: r for r in c.execute("SELECT id, name, kind, apr, planned_payment FROM accounts")}
            payment_cats = ledger.payment_categories(c)
            interest_cat = ledger.interest_category(c) if payment_cats else None
        out = [{**d, "name": accounts[d["account_id"]]["name"], "kind": accounts[d["account_id"]]["kind"],
                "apr": accounts[d["account_id"]]["apr"], "planned_payment": accounts[d["account_id"]]["planned_payment"]}
               for d in debts]
        return {"accounts": out, "interest_category_id": interest_cat}

    # ── subscriptions ──

    @exposed
    def subscriptions(self):
        with self.db.read() as c:
            return subscriptions.listing(c, self.today())

    @exposed
    def track_subscription(self, candidate, kind=None, name=None, category_id=None, pricing=None,
                           ends_on=None):
        name = _clean_name(name) if name else None
        with self.db.write("Track subscription") as c:
            _existing(c, "payees", candidate["payee_id"])
            if category_id:
                ledger.check_category(c, int(category_id))
            sub_id = subscriptions.track(c, candidate, kind, name, int(category_id) if category_id else None, pricing,
                                         _end_date(ends_on))
            self._inbox(c).recheck([candidate["payee_id"]])  # its waiting charges go to its category
        return sub_id

    @exposed
    def add_subscription(self, payee, name, amount, cadence="monthly", kind="subscription", category_id=None,
                         pricing="fixed", ends_on=None):
        """Tracks a subscription by hand: "Apple Music, $11.99 a month, from Apple"."""
        name = _clean_name(name)
        amount = abs(_amount(amount, "price"))
        if not amount:
            raise UserError("Enter the price.")
        if cadence not in ("weekly", "monthly", "yearly") or kind not in ("subscription", "bill"):
            raise UserError("Pick how often it charges.")
        with self.db.write(f"Add subscription {name}") as c:
            if category_id:
                ledger.check_category(c, int(category_id))
            payee_id = _existing(c, "payees", payee)["id"] if isinstance(payee, int) else \
                ledger.get_or_create_payee(c, _clean_name(payee))
            sub_id = subscriptions.create(c, payee_id, name, amount, cadence, kind,
                                          int(category_id) if category_id else None, pricing, _end_date(ends_on))
            self._inbox(c).recheck([payee_id])
        return sub_id

    @exposed
    def dismiss_subscription(self, candidate):
        with self.db.write("Not a subscription") as c:
            _existing(c, "payees", candidate["payee_id"])
            return subscriptions.dismiss(c, candidate)

    @exposed
    def update_subscription(self, sub_id, changes):
        changes = dict(changes or {})
        with self.db.write("Edit subscription") as c:
            _existing(c, "subscriptions", sub_id)
            for field in ("name", "note", "kind", "cadence"):
                if field in changes:
                    value = str(changes[field] or "").strip()
                    if field == "name" and not value:
                        raise UserError("A subscription needs a name.")
                    if field == "kind" and value not in ("subscription", "bill"):
                        continue
                    if field == "cadence" and value not in ("weekly", "monthly", "yearly"):
                        continue
                    c.execute(f"UPDATE subscriptions SET {field} = ? WHERE id = ?", (value, sub_id))
            if changes.get("amount"):
                c.execute("UPDATE subscriptions SET amount = ? WHERE id = ?", (abs(_amount(changes["amount"], "price")), sub_id))
            if "category_id" in changes:
                cid = int(changes["category_id"]) if changes["category_id"] else None
                if cid:
                    ledger.check_category(c, cid)
                c.execute("UPDATE subscriptions SET category_id = ? WHERE id = ?", (cid, sub_id))
            if changes.get("pricing") in subscriptions.PRICINGS:
                subscriptions.set_pricing(c, sub_id, changes["pricing"])
            if "ends_on" in changes:
                c.execute("UPDATE subscriptions SET ends_on = ? WHERE id = ?", (_end_date(changes["ends_on"]), sub_id))
            self._recheck_subscription(c, sub_id)
        return True

    def _recheck_subscription(self, c, sub_id):
        """After a recurring charge changes (its category, price type, end date, cancelled
        or not): its payee's waiting charges are re-checked, so they follow it (and a
        "charged you again" warning it no longer gives goes)."""
        row = c.execute("SELECT payee_id FROM subscriptions WHERE id = ?", (sub_id,)).fetchone()
        if row:
            self._inbox(c).recheck([row["payee_id"]])

    @exposed
    def cancel_subscription(self, sub_id, cancelled_on=None):
        with self.db.write("Mark subscription cancelled") as c:
            _existing(c, "subscriptions", sub_id)
            c.execute("UPDATE subscriptions SET status = 'cancelled', cancelled_on = ? WHERE id = ?",
                      (cancelled_on or self.today(), sub_id))
        return True

    @exposed
    def reactivate_subscription(self, sub_id):
        with self.db.write("Mark subscription active") as c:
            _existing(c, "subscriptions", sub_id)
            c.execute("UPDATE subscriptions SET status = 'active', cancelled_on = NULL WHERE id = ?", (sub_id,))
            self._recheck_subscription(c, sub_id)
        return True

    @exposed
    def delete_subscription(self, sub_id):
        with self.db.write("Stop tracking subscription") as c:
            _existing(c, "subscriptions", sub_id)
            c.execute("DELETE FROM subscriptions WHERE id = ?", (sub_id,))
        return True

    # ── settings and the app ──

    @exposed
    def get_settings(self):
        """This Mac's settings (settings.json) and the budget's own: Overspending and Usual's
        months, kept in the budget so a backup carries them (issue #153)."""
        with self.db.read() as c:
            return {**self.settings.get(), **budget_settings(c)}

    @exposed
    def save_settings(self, changes):
        """Changes some settings (a value that isn't valid changes nothing) and returns them
        all. Not an undo step, and ⌘Z keeps working; a change to the budget's own counts as a
        change for backups (backups.changed)."""
        changes = changes if isinstance(changes, dict) else {}
        budget = {k: v for k, v in changes.items() if k in BUDGET_DEFAULTS}
        if budget:
            with self.db.write(keep_undo=True) as c:
                save_budget_settings(c, budget)
        # The budget folder changes only by moving the budget or opening one (move_budget_folder, open_budget_folder).
        self.settings.update({k: v for k, v in changes.items() if k not in BUDGET_DEFAULTS and k != "budget_folder"})
        return self.get_settings()

    # ── the budget folder (budget_folder.py, docs/adr/0008) ──

    @exposed
    def budget_folder(self):
        """Where the budget is kept and how it stands (budget_folder.BudgetFolder.state)."""
        return self.folder.state()

    @exposed
    def look_in_budget_folder(self, path):
        """What's in a folder someone chose, before moving the budget there or opening it: {'budget': who saved
        the budget in it and when, or None; 'moved': who moved one away from it, or None; 'synced_by': the sync
        tool that keeps it ("OneDrive"), or None when only this computer has it, as far as the app can tell}."""
        path = _folder_path(path)
        return {**self.folder.look_in(path), "synced_by": budget_folder.synced_by(path, self._sync_folders())}

    @exposed
    def budget_folder_places(self):
        """Where the window suggests a budget folder, best first: I Need A Budget in each folder a sync tool
        keeps on this computer, [{'tool': "OneDrive", 'folder': …}] (computer.sync_folders), never the one the
        budget is in now (Move…). Empty when there are none: setting up then suggests app_info's
        suggested_folder."""
        found = self._sync_folders()
        log.info("Sync folders on this computer: %s", ", ".join(f.tool for f in found) or "none")
        return [{"tool": f.tool, "folder": str(f.place)} for f in budget_folder.places(found, self.folder.folder)]

    def _sync_folders(self):
        """The folders this computer's sync tools keep (main.py's hook: computer.sync_folders, or made-up
        ones), or none: without the hook (the tests) nothing is looked for."""
        found = self.hooks.get("sync_folders")
        try:
            return list(found()) if found else []
        except Exception:
            log.warning("Couldn't look for the folders sync tools keep", exc_info=True)
            return []

    @exposed
    def move_budget_folder(self, path, old_folder_gone=False):
        """Puts this computer's budget into the folder at `path` (the first time, and Move… later), with its
        backups and imported files. Refuses a folder that already has a budget, and leaves a budget folder
        that can't be reached only with `old_folder_gone` (the person says it's gone for good)."""
        path = _folder_path(path)
        state = self.folder.move_to(path, old_folder_gone=old_folder_gone is True)
        self.settings.update({"budget_folder": str(self.folder.folder)})
        return state

    @exposed
    def open_budget_folder(self, path):
        """Opens the budget in the folder at `path` on this computer."""
        path = _folder_path(path)
        state = self.folder.open_from(path)
        self.settings.update({"budget_folder": str(self.folder.folder)})
        self._took_another_budget()
        return state

    @exposed
    def keep_this_budget(self):
        """Changed on two computers: keeps this computer's budget; the other goes into Backups. For an older
        budget put back in the folder (state 'older'): Keep the newer one."""
        return self.folder.keep_this()

    @exposed
    def keep_other_budget(self):
        """Changed on two computers: keeps the other computer's budget; this computer's goes into Backups. For
        an older budget put back in the folder (state 'older'): Use it."""
        state = self.folder.keep_other()
        self._took_another_budget()
        return state

    @exposed
    def save_budget_again(self):
        """The budget's file is gone from its folder (state 'missing'): saves this computer's budget there again."""
        return self.folder.save_again()

    def watch_budget_folder(self):
        """The budget folder watcher's round (main.py, every few seconds): the state, with 'took' when another
        computer's save replaced the budget, so the window draws it again. Never from inside a request: a take
        waits for the requests under way (self.turns)."""
        state = self.folder.check()
        if state.get("took"):
            self._took_another_budget()
        return state

    def budget_folder_at_launch(self):
        """At launch, before the window opens: backups.at_launch, then another computer's newer save is taken,
        or what a session that didn't quit normally changed is saved."""
        state = self.folder.at_launch()
        if state.get("took"):
            self._took_another_budget()
        return state

    def budget_folder_at_quit(self):
        """At every quit, instead of backups.at_quit: a backup if needed, then a save if needed."""
        self.folder.at_quit()

    def _keep_folder(self, folder):
        self.settings.update({"budget_folder": str(folder) if folder else ""})

    def _took_another_budget(self):
        """The budget was replaced by another computer's: what was worked out about files in Downloads goes."""
        self._file_status.clear()
        self._status_round += 1

    # ── the budget folder in the window (issue #189) ──

    def budget_folder_look(self, at_launch=False, now=False):
        """One look at the budget folder for the window, never from inside a request (a take waits for them):
        at launch, before the window opens (budget_folder_at_launch); every few seconds from main.py's watcher
        (watch_budget_folder); or `now`, saving straight away whether or not changes have stopped (as the app
        quits, so the window can ask first when the budget can't be saved). When it asks (`older` or
        `two_computers`, budget_folder.py's rule 4), what each side changed is worked out for the window's
        question (budget_folder_question). Returns the state, with 'took' when another computer's budget
        replaced this one's."""
        if at_launch:
            state = self.budget_folder_at_launch()
        elif now:
            state = self.folder.check(wait=False)
            if state.get("took"):
                self._took_another_budget()
        else:
            state = self.watch_budget_folder()
        return self._what_each_changed(state)

    @staticmethod
    def _question_key(state):
        """Which question a state asks: the same one while it's the same other save."""
        return state.get("state"), tuple(sorted((state.get("other") or {}).items()))

    def _what_each_changed(self, state):
        """A question asked (`older`: the budget in the folder is older than this one; `two_computers`: this
        budget changed on two computers): what each side changed since what both started from (changes.compare),
        worked out once per other save and kept for budget_folder_question. Only for the window: it decides
        nothing (budget_folder.py's rules are the only ones), and a side with nothing to show is still asked
        about."""
        import changes

        if state.get("state") not in ("two_computers", "older"):
            self._folder_question = None
            return state
        key = self._question_key(state)
        known = getattr(self, "_folder_question", None)
        if known and known["key"] == key:
            return state
        found = self.folder.two_computers()
        if found is None:
            return state
        sides = None
        if found["can_show_changes"]:
            try:
                sides = changes.compare(found["started_from"], found["this"], found["other"])
            except Exception:
                log.warning("Couldn't work out what each side changed", exc_info=True)
        self._folder_question = {"key": key, "state": state["state"], "other": found["other_save"],
                                 "can_show_changes": sides is not None,
                                 "this": sides and sides["this"], "theirs": sides and sides["other"]}
        return state

    @exposed
    def budget_folder_question(self):
        """What the window asks, "The budget in the folder is older than this one" (`older`) or "This budget
        changed on two computers" (`two_computers`), answered Use it (keep_other_budget) or Keep this
        (keep_this_budget): {'state', 'other' (who saved the one in the folder, when), 'can_show_changes',
        'this' and 'theirs' (what each side changed, changes.compare's sides; None when what both started from
        is gone)}. None while it isn't worked out yet (the next look does it, and tells the window) or there's
        nothing to ask. Never looks in the folder itself, so it can share the budget like any request."""
        question = getattr(self, "_folder_question", None)
        if not question or question["key"] != self._question_key(self.folder.state()):
            return None
        return {k: v for k, v in question.items() if k != "key"}

    @exposed
    def app_info(self):
        return self._app_info()

    @exposed
    def window_action(self, action, argument=None):
        """open_data, open_imports, open_log, open_release_notes, open_license, check_updates,
        install_update, set_github_token"""
        hook = self.hooks.get(action)
        if hook is None:
            raise UserError("That only works in the app, not in the preview.")
        return hook(argument) if argument is not None else hook()

    @exposed
    def learn_actual_file(self):
        """Settings' Learn from YNAB or Actual Budget: the files chosen in the system's file dialog are learnt from
        (a bank file is imported, or comes back in `needs_setup` for the page to ask about, as a dropped one does),
        and left where they are."""
        paths = self._choose_files()
        if not paths:
            return None
        with self.turns.shared():
            return self.import_files(paths, archive=False)


def _has_yours(c):
    """Whether the budget has a category of yours: any in a group of yours (a card's payment category isn't)."""
    return c.execute("SELECT 1 FROM categories c JOIN category_groups g ON g.id = c.group_id "
                     "WHERE g.role = 'normal' AND c.debt_account_id IS NULL").fetchone() is not None


def _export_source(exports):
    """The old app an import's exports are from, as the person knows it: its plan's ("YNAB"), else its format's."""
    setup = next((parsed.setup for _, parsed in exports if parsed.setup), None)
    return setup.source if setup else ("YNAB" if exports[0][1].format == "ynab" else "Actual Budget")


def _one_row_per_export(found):
    """Onboarding's list, each file with `paths` (what importing its row imports): a loose YNAB Plan.csv and
    Register.csv from one export (Safari unzipped it: the same "<plan> as of <date>" before " - Plan.csv" and
    " - Register.csv") are one row, imported together, saying what the pair brings."""
    pairs, out = {}, []
    for item in found:
        item["paths"] = [item["path"]]
        m = re.fullmatch(r"(.+) - (plan|register)\.csv", item["filename"], re.I)
        if item.get("format") == "ynab" and m:
            key = m.group(1).casefold()
            if key in pairs:
                first = pairs[key]
                first["paths"] += item["paths"]
                first["filename"] = f"{m.group(1)} - Plan.csv, Register.csv"
                useful = not (first.get("already_imported") and item.get("already_imported"))
                bringing = any(i["brings"].startswith("Brings") for i in (first, item))
                first["brings"] = ("Brings your categories, amounts and payees over" if bringing and any(
                    "amounts" in i["brings"] for i in (first, item)) else item["brings"] if bringing
                    else "Learns which payees go where")
                first["already_imported"] = not useful
                first["rows"] = first.get("rows", 0) + item.get("rows", 0)
                continue
            pairs[key] = item
        out.append(item)
    return out


def _sha_or_none(path):
    """A file's sha256, or None when it's gone or can't be read."""
    try:
        return importer.sha256_of(path)
    except OSError:
        return None


def _refused(path, e):
    """An import's error for a file all in another currency than the budget's (importer.OtherCurrency): a dropped
    file's toast says it, and one from Downloads waits in the Inbox."""
    log.info("%s not imported: %s", path.name, e)
    return {"filename": path.name, "error": str(e), "path": str(path), "currency": e.currency, "budget": e.budget}


def _add_learnt(learnt, more):
    """What an import learnt from old apps' exports, several adding up: one toast names them all."""
    if learnt is None:
        return more
    return {"filename": f"{learnt['filename']}, {more['filename']}",
            "categories_created": learnt["categories_created"] + more["categories_created"],
            "payees": learnt["payees"] + [p for p in more["payees"] if p not in learnt["payees"]],
            **{k: learnt[k] + more[k] for k in ("examples", "already_learnt", "skipped")}}


def _same_app(came_from, export):
    """Whether what came over (meta `brought_over`'s `from`) is from the app an export is ("YNAB", "Actual Budget"):
    by name, trimmed, any case; YNAB's also as "You Need A Budget", Actual's as "Actual"."""
    came = str(came_from or "").strip().casefold()
    return came in {"YNAB": {"ynab", "you need a budget"}, "Actual Budget": {"actual budget", "actual"}}.get(
        export, {export.casefold()})


def _count(n, one, many=None):
    """'1 transaction', '3 transactions'."""
    return f"{n} {one if n == 1 else many or one + 's'}"


def _adjustment_note(before, after, asks=0):
    """What an import says about the account's balance adjustment (Inbox.check_balance): `before`
    and `after` are what's waiting, in cents (0: none); '' when it didn't change. `asks`: how many
    balance adjustments you kept the one waiting now asks whether to remove, their money having
    arrived: the note says what the Inbox asks (issue #138)."""
    if before is None or before == after:
        return ""
    if asks:
        return (f"The {money(abs(after))} your balance adjustment{'' if asks == 1 else 's'} stood for has arrived: "
                f"the Inbox asks whether to remove {'it' if asks == 1 else 'them'}")
    if after == 0:
        return "The missing transactions arrived: the balance adjustment is gone"
    if before == 0:
        return (f"By the bank's balance, {money(abs(after))} more {'came in' if after > 0 else 'went out'} than the "
                f"transactions show: a balance adjustment is waiting in the Inbox")
    return f"The balance adjustment waiting in the Inbox is now {money(after)}"


def _end_date(value):
    """An optional end date: '' or None for none, else YYYY-MM-DD."""
    if value in (None, ""):
        return None
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value)):
        raise UserError("That end date isn't a date.")
    return str(value)


def _clean_bank(name):
    """A bank as typed: tidied, a known bank's usual name ("royal bank" → RBC), or None."""
    name = " ".join(str(name or "").split())
    if len(name) > 80:
        raise UserError("That bank name is too long.")
    return banks.canonical(name) or None


def _name_with_bank(name, bank):
    """(name, bank) for a new account. A name that starts with the bank as typed uses the
    bank's usual name instead: 'atb financial Chequing' → 'ATB Chequing'."""
    typed = " ".join(str(bank or "").split())
    bank = _clean_bank(typed)
    name = " ".join(str(name or "").split())
    if typed and bank and name.lower().startswith(typed.lower()):
        name = bank + name[len(typed):]
    return _clean_name(name), bank


def parse_any_date(text):
    try:
        return parse_date(text)
    except ValueError:
        return parse_date(text, "dmy")


def _category_name_free(c, name, except_id=None):
    """No two categories with one name, in any group or capitalization: a second Gifts
    would be two of everything in every category list."""
    for r in c.execute("SELECT c.id, c.name, c.hidden, g.name AS group_name FROM categories c "
                       "JOIN category_groups g ON g.id = c.group_id"):
        if r["id"] != except_id and r["name"].casefold() == name.casefold():
            raise UserError(f"There's already a {r['name']} in {r['group_name']}{' (hidden)' if r['hidden'] else ''}.")


def _free_category_name(c, base):
    """`base`, or "base 2", "base 3"… if another category has it."""
    taken = {r[0].casefold() for r in c.execute("SELECT name FROM categories")}
    name, n = base, 1
    while name.casefold() in taken:
        n += 1
        name = f"{base} {n}"
    return name


def _group_name_free(c, name, except_id=None):
    for r in c.execute("SELECT id, name FROM category_groups"):
        if r["id"] != except_id and r["name"].casefold() == name.casefold():
            raise UserError(f"There's already a group called {r['name']}.")


def _move_category(c, category_id, group_id, before_id=None):
    row = c.execute("SELECT c.group_id, g.role, g.name FROM categories c JOIN category_groups g ON g.id = c.group_id "
                    "WHERE c.id = ?", (category_id,)).fetchone()
    if row is None:
        raise UserError("That category no longer exists.")
    target = c.execute("SELECT role, name FROM category_groups WHERE id = ?", (group_id,)).fetchone()
    if target is None:
        raise UserError("That group no longer exists.")
    if row["role"] != "normal":
        raise UserError(f"The categories in {row['name']} stay where they are.")
    if target["role"] != "normal":
        raise UserError(f"Categories can't be moved into {target['name']}.")
    ids = [r["id"] for r in c.execute(
        "SELECT id FROM categories WHERE group_id = ? AND id != ? ORDER BY sort, id", (group_id, category_id))]
    ids.insert(ids.index(before_id) if before_id in ids else len(ids), category_id)
    c.execute("UPDATE categories SET group_id = ? WHERE id = ?", (group_id, category_id))
    for sort, cid in enumerate(ids, start=1):
        c.execute("UPDATE categories SET sort = ? WHERE id = ?", (sort, cid))


def _clean_name(name):
    name = " ".join(str(name or "").split())
    if not name:
        raise UserError("Enter a name.")
    if len(name) > 80:
        raise UserError("That name is too long.")
    return name

