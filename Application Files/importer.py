# SPDX-License-Identifier: GPL-3.0-only
"""Reading bank exports and adding their new transactions, never twice.

Formats (detected from the content, not the file name):
- OFX / QFX / QBO ("Microsoft Money", "Quicken" and "QuickBooks" downloads, which nearly
  every bank offers): every transaction has the bank's own ID (FITID), the file includes
  the balance, and it says which bank (<ORG>) and account it's for, and the first and last
  days it covers (<DTSTART>, <DTEND>, kept for the balance check). The best kind of file.
  Tangerine calls every bank account SAVINGS in these, chequing included, so for Tangerine
  the file name (the account's nickname, as with its CSVs) decides which account it is.
  Its Mastercard comes as a bank statement too (CREDITLINE, the full card number): a
  credit line whose number is a card number is a card, from any bank.
- Tangerine credit card CSV: `Transaction date,Transaction,Name,Memo,Amount`. The file
  is named after the masked card number (four digits, x's, then the card's last four), which tells us
  which card. Memo holds the card's own category ("Rewards earned: 0.20 ~ Category: Restaurant").
- Tangerine bank account CSV: `Date,Transaction,Name,Memo,Amount`. Named after the
  account's nickname ("Chequing.CSV"). Name is cut at 32 characters; Memo has it in full.
- RBC CSV: `Account Type,Account Number,Transaction Date,Cheque Number,Description 1,
  Description 2,CAD$,USD$`, every account in one file, told apart by number.
- Any other bank's CSV, once the person has shown the app its columns (csvlayout.py).
  The layout is saved and found again by the file's header; which account a file is for
  is saved by its file name (dates taken out), and asked when the name is new, or when the
  file doesn't look like that account (some banks name every download the same: csv_fit; a
  row is already there when the account has one of the same amount up to OTHER_KIND_DAYS
  away, as for the import). The account you pick when asked is where that file goes, whatever
  its rows (`parse(picked=…)`, issue #159); the next file with its name is checked again.
- Exports of the person's old budgeting app, never imported as transactions, only learnt from:
  which payees went in which category (`learn_from_export()`). Actual Budget's transaction CSV
  (`Account,Date,Payee,Notes,Category_Group,Category,Amount`; its Notes are the bank's text only
  when SimpleFIN's); Actual's export zip (`db.sqlite` + `metadata.json`, read from a copy,
  read-only; the bank's text is `imported_description`, else the payee, never the notes); YNAB's
  register (`… - Register.csv`, in YNAB's export zip or loose, as Safari unzips downloads; tab-separated for a currency written with a decimal comma). YNAB's `Plan.csv`
  is the AI assistant's (issue #212): the app ignores it. Until the budget has a category of yours an
  export makes the categories it names; after that it teaches only categories the budget has, by
  name and old names.

Which account: from what the file says (see each format; an account number counts by its whole
number first, then its last four digits, and only for an account of the same sort (card or bank
account) at the same bank: two accounts can end in the same four digits, and a file that doesn't
name its bank never joins an account at a named one by number alone), else the one existing account
that already has most of the file's rows, else a new account (or, for a set-up CSV, a
question). A file never lands in an account just because it's the only one of its kind:
with more than one bank that would put one bank's file in another bank's account. Once the
budget is set up, the app asks before making a new account when you already have one it
could be (a replaced card has a new number): service.BudgetService._accounts_to_ask().

Duplicates: each row gets a fingerprint from its date, amount and description, plus
how many identical rows came before it in the same file. Exports overlap freely, so a
row whose fingerprint is already in the account is skipped, while two identical coffees
on the same day in one file are both kept. **Never change `fingerprint()`**: rows
already imported would stop matching and every overlapping file would import twice.
OFX rows are also matched on FITID, as a hint only: banks repeat them (one per day, 1, 2, 3… in
every download), so a FITID counts for the same amount within FITID_DAYS days, one that repeats
within a file counts for nothing, and one already on another row of the account isn't stored
again. Two rows of one file never take one transaction (_one_row_each): when one finds it by its
fingerprint and the other by its bank ID (the bank re-dated one of two identical coffees), the
row whose bank ID it carries keeps it, and the other is the transaction its own bank ID finds, or,
with a bank ID the account doesn't have, a new one (_free_fingerprint); a row alone in its file
whose fingerprint finds a transaction carrying another bank ID takes the one its own ID finds when
that's the same as the row. A bank's CSV and its Quicken file can describe the same transaction
differently, so a row is also the same as one from a *different kind*
of file in that account (a CSV set up again counts as another kind: imports.format is
`csv:<layout id>:<its shape>`; plain `csv`, from before that, is the same kind as any of
them) with the same amount and a date up to OTHER_KIND_DAYS either side, each matched once.
It's matched over the whole file, not row by row: every row's exact twin first (fingerprint,
then FITID), then the rest by nearest date first, so a new row never takes the place of an old
one's twin (ledger.pair_nearest). Only where one of the two rows falls within the other's file
dates, though: the rows at the edges of two downloads (one ends Oct 15, the next starts Oct 16, or
they overlap by a day) are different transactions. Accounts holding the same transactions that way are
flagged and merged like those with shared fingerprints (ledger.cross_kind_pairs). So is one
you added by hand (no fingerprint, ID or import) with the same amount within MANUAL_DAYS days
(a transfer's other half the app added: within transfers.MARK_WINDOW_DAYS, the days its other half
could have been, as a transfer to another bank can post days later; issue #75):
it takes the bank's date, text and IDs and keeps what you decided. What it was is remembered
(`before_file`), so Remove import of the last file that has it puts it back (issue #149).

Currency (issue #76): a budget has one, and a file in another doesn't fit (see fitting()). What a file says:
an OFX statement's own CURDEF (never a row's ORIGCURRENCY or CURRENCY), RBC's column most of an account's
rows use, a set-up CSV's "Currency" or "Devise" column with one code on every row (csvlayout.currency).
Tangerine's CSVs say nothing, and always fit. Amounts are read as written: nothing is converted.

New rows are only added here: each Result's `new_ids` then arrive in the inbox
(inbox.Inbox.arrive), which categorizes what it can.
Every row is noted with the transaction it is (`import_rows`: the rows matched as well as the
ones added), so Remove import keeps a transaction another imported file has (issue #148).
"""

import csv
import hashlib
import io
import logging
import re
import sqlite3
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

import banks
import csvlayout
import ledger
import old_budgets
import setup_file
import transfers
from payees import ADDED_HALF, ADJUSTMENT, describe, transaction_hint
from util import day_before, money, parse_date, short_day, to_cents

log = logging.getLogger("inab")

CARD_HEADER = ["transaction date", "transaction", "name", "memo", "amount"]
BANK_HEADER = ["date", "transaction", "name", "memo", "amount"]
RBC_HEADER = ["account type", "account number", "transaction date", "cheque number", "description 1",
              "description 2", "cad$"]
ACTUAL_HEADER = ["account", "date", "payee", "notes", "category_group", "category", "amount"]
FITID_DAYS = 7  # a bank's transaction ID matches a row of the same amount this many days either side
MANUAL_DAYS = 3  # a transaction added by hand is the bank's row of the same amount this many days either side
SUPPORTED_SUFFIXES = {".csv", ".ofx", ".qfx", ".qbo"}
EXPORT_SUFFIXES = {".zip"}  # YNAB's and Actual's exports: listed on onboarding's 1. Files, never auto-imported
BANK_FORMATS = ("ofx", "tangerine_card", "tangerine_bank", "rbc", "csv")
LEARNT_FORMATS = ("actual", "ynab")  # an old budgeting app's export: learnt from, never imported
YNAB_REGISTER_HEADER = ["account", "flag", "date", "payee", "category group/category", "category group", "category",
                        "memo", "outflow", "inflow", "cleared"]
YNAB_PLAN_HEADER = ["month", "category group/category", "category group", "category"]
EXPORT_LIMIT = 1_000_000_000  # bytes: the most a file inside an export zip may unpack to


class ImportError_(Exception):
    """A file that isn't a bank export we can read."""


class NeedsSetup(ImportError_):
    """A CSV the app hasn't been shown how to read yet ('layout'), or whose account it
    doesn't know yet ('account'). The page asks, then calls the import again."""

    def __init__(self, what, message=None, currency=None):
        super().__init__(message or ("This file needs setting up first." if what == "layout"
                                     else "Which account is this file for?"))
        self.what = what
        self.currency = currency  # what the file says it's in, when it says (a Currency column): checked first


class OtherCurrency(ImportError_):
    """A file whose accounts are all in another currency than the budget's (issue #76)."""

    def __init__(self, currency, budget):
        super().__init__(f"This file is in {currency}; your budget is in {budget}.")
        self.currency, self.budget = currency, budget


@dataclass
class Row:
    date: str
    amount: int
    name: str
    memo: str = ""
    bank_type: str = ""
    bank_category: str = ""
    fitid: str = None


@dataclass
class AccountHint:
    keys: list            # account_sources keys that identify it, most specific first
    kind: str
    name: str
    last4: str = None
    legacy_keys: list = field(default_factory=list)  # looked up after `keys`, never saved
    bank: str = None
    create: bool = True   # False: ask which account rather than make one
    account_id: int = None  # the account the file is known to be for (found by looking at the file)
    number_key: str = None  # the key made of the account number's last four digits (see find_account)
    full_key: str = None    # the key made of the whole number, when the file has it: tried first


@dataclass
class Part:
    """One account's rows in a file (most files have one; RBC's CSV has every account)."""
    account: AccountHint
    rows: list
    balance: tuple = None  # (date, cents) when the file states one (OFX), as the file writes it
    notes: list = field(default_factory=list)  # what was changed about the file to read it (shown with the import)
    card_file: bool = False  # a card or credit line's file: its signs are settled when the account is known (_flip, _positive_balance)
    flip_guess: bool = None  # from the rows alone: do they write purchases as positive? None: too few purchases to tell
    covers_from: str = None  # the first day the file says it covers (a Quicken file's DTSTART), when it says: a card
                             # file covers the days things posted, so it can have charges dated before it
    covers_to: str = None    # ... and the last day (DTEND), when it says: a download of a past date range stops
                             # before the day its balance is for
    opening: tuple = None  # (day, cents): a set-up CSV's running balance at the end of the day before its first row
    currency: str = None   # the currency the file says this account is in ("USD"), or None when it doesn't say

    @property
    def first_date(self):
        return min((r.date for r in self.rows), default=None)

    @property
    def last_date(self):
        return max((r.date for r in self.rows), default=None)


@dataclass
class Parsed:
    format: str           # one of BANK_FORMATS or LEARNT_FORMATS
    parts: list = field(default_factory=list)
    actual_rows: list = field(default_factory=list)  # an export's rows (LEARNT_FORMATS): see learn_from_export
    setup: object = None  # an export's plan, as a setup_file.Setup (old_budgets.py), or None
    kind: str = None      # the kind of file, to tell it from another kind's: `format`, or a CSV's layout

    @property
    def rows(self):
        return [r for part in self.parts for r in part.rows]

    @property
    def first_date(self):
        return min((r.date for r in self.rows), default=None)

    @property
    def last_date(self):
        return max((r.date for r in self.rows), default=None)


# ── reading files ────────────────────────────────────────────

def read_text(path):
    """The file's text. UTF-16 (Excel's "Unicode text") is told by its byte order mark, and a
    lone carriage return (Excel's "CSV (Macintosh)") ends a line like any other."""
    return _decode(Path(path).read_bytes())


def _decode(data):
    encodings = ("utf-16",) if data[:2] in (b"\xff\xfe", b"\xfe\xff") else ("utf-8-sig", "cp1252", "latin-1")
    for encoding in encodings:
        try:
            return re.sub(r"\r(?!\n)", "\n", data.decode(encoding))
        except UnicodeDecodeError:
            continue
    raise ImportError_("The file isn't text.")


def sha256_of(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


_REPEAT = re.compile(r"(\s*\(\d+\)|-\d{1,3}|\s+\d{1,3})$")


def base_name(filename):
    """'Chequing-2.CSV' / 'Chequing (1).csv' → 'Chequing': browsers number repeat downloads."""
    stem = Path(filename).stem.strip()
    stem = _REPEAT.sub("", stem)
    return stem.strip()


# Dates in a set-up CSV's file name (issue #177), each checked to be a real day or month, so an account number
# shaped a little like one ("Acct 1-23-456") stays. A year is 1900-2099 written in full, any two digits short. A month
# name only counts as a word of its own ("Grammar 2026" has no date in it).
_MONTH = (r"(?<![a-z])(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
          r"sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)(?![a-z])")
_DATES = re.compile(
    r"(?<![0-9])(?:"
    r"(?P<y>(?:19|20)\d{2})(?P<s1>[-_.]?)(?P<m>\d{2})(?P=s1)(?P<d>\d{2})(?:(?![0-9])|(?=\d{6}(?![0-9])))"  # 2026-10-13, 20261013
    r"|(?P<a>\d{1,2})(?P<s2>[-_.])(?P<b>\d{1,2})(?P=s2)(?P<c>\d{4}|\d{2})(?![0-9])"  # 10-13-2026, 13.10.2026, 10-13-26, 26-10-13
    r"|(?P<ym>(?:19|20)\d{2})[-_.]?(?P<mm>\d{2})(?![0-9]|[-_.]\d{2}(?![0-9]))"  # 2026-10, 202610 (not 2026-10_13)
    r"|(?P<my1>\d{1,2})[-_.](?P<my2>(?:19|20)\d{2})(?![0-9]|[-_.]\d{2}(?![0-9]))"  # 10-2026, 01.2026
    rf"|(?P<mon1>{_MONTH})\.?[ _-]?(?P<md>\d{{1,2}})(?:st|nd|rd|th)?(?:,[ _]?|[ _-])(?P<my>\d{{4}})(?![0-9])"  # Oct 13 2026
    rf"|(?P<dm>\d{{1,2}})[ _-]?(?P<mon2>{_MONTH})\.?[ _-]?(?P<y2>\d{{4}}|\d{{2}})(?![0-9])"  # 13-Oct-2026, 13 Oct 26
    rf"|(?P<mon3>{_MONTH})\.?[ _-]?(?P<y3>\d{{4}})(?![0-9])"  # Oct 2026, October_2026
    r")", re.IGNORECASE)
# A time of day after a year-month-day date, only when it can't be anything else: after a T, hours and minutes with a
# separator between them, or six digits (143205, straight after the date or after a separator). Never four digits on
# their own ("Visa 2026-10-13 1234": an account's).
_TIME = re.compile(r"(?:t(?P<h1>\d{2})(?P<x1>[-.:h]?)(?P<m1>\d{2})(?:(?P=x1)(?P<s1>\d{2}))?"
                   r"|[_ -](?P<h2>\d{2})(?P<x2>[-.:h])(?P<m2>\d{2})(?:(?P=x2)(?P<s2>\d{2}))?"
                   r"|[_ -]?(?P<h3>\d{2})(?P<m3>\d{2})(?P<s3>\d{2}))(?![0-9])", re.IGNORECASE)


def _real_date(m):
    """Whether a _DATES match is a real day, or a real month."""
    def day(month, d):
        return 1 <= int(month) <= 12 and 1 <= int(d) <= 31
    if m.group("y"):
        return day(m.group("m"), m.group("d"))
    if m.group("a"):
        a, b, c = m.group("a"), m.group("b"), m.group("c")
        if len(c) == 4:
            return 1900 <= int(c) <= 2099 and (day(a, b) or day(b, a))
        return day(a, b) or day(b, a) or day(b, c)  # month first, day first, or a two-digit year first
    if m.group("ym"):
        return 1 <= int(m.group("mm")) <= 12
    if m.group("my1"):
        return 1 <= int(m.group("my1")) <= 12
    if m.group("mon1"):
        return 1 <= int(m.group("md")) <= 31 and 1900 <= int(m.group("my")) <= 2099
    if m.group("mon2"):
        return 1 <= int(m.group("dm")) <= 31 and (len(m.group("y2")) == 2 or 1900 <= int(m.group("y2")) <= 2099)
    return 1900 <= int(m.group("y3")) <= 2099


def _date_spans(stem):
    """Where the dates in a file name are: (start, end), with a valid time after a year-month-day date as long as it
    doesn't run into the next date (a range "2026-10-01_2026-10-31" is two dates)."""
    found = [m for m in _DATES.finditer(stem) if _real_date(m)]
    spans = []
    for i, m in enumerate(found):
        start, end = m.span()
        if m.group("y"):
            t = _TIME.match(stem, end)
            ok = t and t.end() <= (found[i + 1].start() if i + 1 < len(found) else len(stem)) and all(
                int(t.group(g) or 0) <= top for g, top in (("h1", 23), ("m1", 59), ("s1", 59), ("h2", 23), ("m2", 59),
                                                          ("s2", 59), ("h3", 23), ("m3", 59), ("s3", 59)))
            if ok:
                end = t.end()
            elif end < len(stem) and stem[end].isdigit():
                continue  # 20261013 and six more digits that aren't a time: one long number, not a date
        spans.append((start, end))
    return spans


def _without_dates(filename):
    """A set-up CSV's file name (no extension) with its dates taken out, and a browser's repeat number unless what
    looks like one is the end of a date ("…2026-10-13": the 13 is the day). (stem, the stem with only the repeat
    number taken out, whether a date was taken out)."""
    stem = Path(filename).stem.strip()
    dates = _date_spans(stem)
    repeat = _REPEAT.search(stem)
    if repeat and not any(start < repeat.end() and repeat.start() < end for start, end in dates):
        stem = stem[:repeat.start()].rstrip()
        dates = [span for span in dates if span[1] <= len(stem)]
    undated = stem
    for start, end in reversed(dates):
        stem = stem[:start] + "\0" + stem[end:]
    return stem, undated, bool(dates)


def csv_account_name(filename):
    """The name suggested for a new account from a set-up CSV's file name: 'Visa transactions 2026-10-13.csv' →
    'Visa transactions'. A name with no date in it is as base_name() gives it."""
    stem, undated, dated = _without_dates(filename)
    if not dated:
        return base_name(filename)
    stem = re.sub(r"[\s_.,-]*(?:\0[\s_.,-]*)+", " ", stem)  # the separators around a date go with it
    return " ".join(stem.split()) or undated  # a name that's only a date keeps it


def detect(text):
    """The file's format (see the module docstring), or None. 'csv' is a CSV that looks like
    bank transactions but isn't a layout the app knows by itself."""
    head = text.lstrip()[:400]
    if head.upper().startswith("OFXHEADER") or "<OFX>" in text[:5000].upper():
        return "ofx"
    ynab = _ynab_header(text)
    if ynab == YNAB_REGISTER_HEADER:
        return "ynab"
    if ynab and ynab[:4] == YNAB_PLAN_HEADER:
        return "ynab_plan"
    try:
        first = next(csv.reader(io.StringIO(text)))
    except (StopIteration, csv.Error):  # empty, or not a table the csv module can read
        return None
    header = [h.strip().lower() for h in first]
    if header[:5] == CARD_HEADER:
        return "tangerine_card"
    if header[:5] == BANK_HEADER:
        return "tangerine_bank"
    if header[:7] == RBC_HEADER:
        return "rbc"
    if header[:7] == ACTUAL_HEADER:
        return "actual"
    if csvlayout.sniff(text):
        return "csv"
    return None


def parse(path, conn=None, picked=None):
    """Reads one file. Raises ImportError_ if it isn't a format we know or can read,
    NeedsSetup for a CSV whose layout hasn't been set up, or no longer fits (looked up
    through `conn`). `picked`: the account you picked for a set-up CSV in its pop-up, where
    it goes whatever its rows (issue #159: csv_account isn't asked)."""
    try:
        return _parse(Path(path), conn, picked)
    except csv.Error as e:  # a cell over the size limit, a stray quote...
        raise ImportError_(f"This file can't be read as a table of transactions ({e}).") from None


def _parse(path, conn, picked=None):
    if path.suffix.lower() in EXPORT_SUFFIXES:
        return _parse_zip(path)
    text = read_text(path)
    fmt = detect(text)
    if fmt == "tangerine_card":
        return _parse_tangerine(text, path.name, card=True)
    if fmt == "tangerine_bank":
        return _parse_tangerine(text, path.name, card=False)
    if fmt == "ofx":
        return _parse_ofx(text, path.name)
    if fmt == "rbc":
        return _parse_rbc(text)
    if fmt == "csv":
        return _parse_csv(text, path.name, conn, picked)
    if fmt == "actual":
        return _parse_actual(text)
    if fmt == "ynab":
        return _parse_ynab(text)
    if fmt == "ynab_plan":
        return _parse_ynab_plan(text)
    raise ImportError_("This doesn't look like a bank file: no column of dates and amounts.")


def _parse_tangerine(text, filename, card):
    reader = csv.reader(io.StringIO(text))
    next(reader)
    rows = []
    for line in reader:
        if len(line) < 5 or not any(cell.strip() for cell in line):
            continue
        date_text, kind, name, memo, amount = (cell.strip() for cell in line[:5])
        try:
            row = Row(parse_date(date_text), to_cents(amount), name, memo, kind)
        except ValueError as e:
            raise ImportError_(f"Couldn't read a row ({e}).") from None
        m = re.search(r"Category:\s*(.+?)\s*$", memo)
        if card and m:
            row.bank_category = m.group(1)
        rows.append(row)
    stem = base_name(filename)
    if card:
        digits = re.findall(r"\d{4}", stem)
        last4 = digits[-1] if digits else None
        keys = [f"tangerine-card:{last4}"] if last4 else []
        hint = AccountHint(keys + ["tangerine-card"], "credit_card", "Tangerine Mastercard", last4, bank="Tangerine")
    else:
        key, kind, name = _tangerine_bank_account(filename)
        hint = AccountHint([key], kind, name, bank="Tangerine")
    return Parsed("tangerine_card" if card else "tangerine_bank", [Part(hint, rows)])


def account_number_key(bank, last4):
    """The account_sources key for an account number's last four digits, the same whichever
    kind of file from that bank it came in."""
    return f"number:{banks.slug(bank) or 'unknown'}:{last4}"


def full_number_key(bank, digits):
    """The key for the whole account number (more than its last four digits), which keeps two
    accounts that end in the same four digits apart."""
    return f"number-full:{banks.slug(bank) or 'unknown'}:{digits}"


def _number_keys(bank, digits):
    """(last-four key, whole-number key or None, the last four digits) for an account number."""
    last4 = digits[-4:] if len(digits) >= 4 else None
    return (account_number_key(bank, last4) if last4 else None,
            full_number_key(bank, digits) if len(digits) > 4 else None, last4)


def _tangerine_bank_account(filename):
    """Tangerine names bank account downloads after the account's nickname ("Chequing.CSV",
    "Chequing.QFX"): (account_sources key, kind, name)."""
    stem = base_name(filename)
    lower = stem.lower()
    kind = "savings" if "saving" in lower else "line_of_credit" if "credit" in lower else "chequing"
    return f"tangerine-bank:{lower}", kind, stem.title() if stem.islower() or stem.isupper() else stem


def _kind_from_label(label):
    """An account type as a bank writes it ("MasterCard", "Line of Credit", "Savings") → kind."""
    t = str(label).lower()
    if re.search(r"line of credit|\bloc\b|credit line|creditline", t):
        return "line_of_credit"
    if re.search(r"visa|master ?card|amex|american express|credit|card", t):
        return "credit_card"
    if "saving" in t or "moneymrkt" in t:
        return "savings"
    return "chequing"


def _parse_rbc(text):
    """RBC's CSV: every account in one file. Description 1 is often what happened
    ("e-Transfer sent") and Description 2 who with; the name is both."""
    reader = csv.reader(io.StringIO(text))
    next(reader)
    parts, amounts = {}, {}
    for line in reader:
        if len(line) < 7 or not any(cell.strip() for cell in line):
            continue
        acct_type, number, date_text, _cheque, d1, d2, cad = (cell.strip() for cell in line[:7])
        usd = line[7].strip() if len(line) > 7 else ""
        try:
            row = Row(parse_date(date_text), 0, " ".join(p for p in (d1, d2) if p))
        except ValueError as e:
            raise ImportError_(f"Couldn't read a row ({e}).") from None
        digits = re.sub(r"\D", "", number)
        number_key, full_key, last4 = _number_keys("RBC", digits)
        if (acct_type.lower(), digits) not in parts:
            kind = _kind_from_label(acct_type)
            label = {"chequing": "Chequing", "savings": "Savings", "line_of_credit": "Line of Credit"}.get(kind) or \
                ("Mastercard" if re.search(r"master ?card", acct_type, re.I) else acct_type.title() or "Card")
            keys = [k for k in (full_key, number_key) if k]
            parts[(acct_type.lower(), digits)] = Part(
                AccountHint(keys, kind, f"RBC {label}", last4, bank="RBC", number_key=number_key, full_key=full_key), [])
        parts[(acct_type.lower(), digits)].rows.append(row)
        amounts.setdefault((acct_type.lower(), digits), []).append((cad, usd))
    # Each account is in the currency of the column most of its rows use (issue #76), and a row with both filled
    # is read from that one: before, CAD$ always won.
    for key, part in parts.items():
        cells = amounts[key]
        usd_first = sum(bool(u) for _, u in cells) > sum(bool(c) for c, _ in cells)
        part.currency = "USD" if usd_first else "CAD"
        for row, (cad, usd) in zip(part.rows, cells):
            try:
                row.amount = to_cents((usd or cad) if usd_first else (cad or usd))
            except ValueError as e:
                raise ImportError_(f"Couldn't read a row ({e}).") from None
    return Parsed("rbc", list(parts.values()))


def _ofx_value(block, tag):
    m = re.search(rf"<{tag}>\s*([^<\r\n]*)", block, re.IGNORECASE)
    return m.group(1).strip() if m else None


def _parse_ofx(text, filename):
    bank = _ofx_bank(text)
    statements = [m.group(1) for m in re.finditer(
        r"<(?:CC)?STMTRS>(.*?)(?:</(?:CC)?STMTRS>|(?=<(?:CC)?STMTRS>)|$)", text, re.IGNORECASE | re.DOTALL)]
    parts = [_ofx_statement(block, bank, filename if len(statements) == 1 else None)
             for block in statements or [text]]
    return Parsed("ofx", parts)


def _ofx_statement(text, bank, filename):
    """One account's statement in an OFX file. `filename` only when it's the file's only
    statement (Tangerine's file name is the account's nickname)."""
    rows = []
    for block in re.findall(r"<STMTTRN>(.*?)(?:</STMTTRN>|(?=<STMTTRN>)|(?=</BANKTRANLIST>))", text,
                            re.IGNORECASE | re.DOTALL):
        posted, amount = _ofx_value(block, "DTPOSTED"), _ofx_value(block, "TRNAMT")
        if not posted or amount is None:
            continue
        name = _ofx_value(block, "NAME") or _ofx_value(block, "PAYEE") or ""
        memo = _ofx_value(block, "MEMO") or ""
        try:
            row = Row(parse_date(posted), to_cents(amount), _unescape(name), _unescape(memo),
                      _ofx_value(block, "TRNTYPE") or "", fitid=_ofx_value(block, "FITID"))
        except ValueError as e:
            raise ImportError_(f"Couldn't read a transaction ({e}).") from None
        m = re.search(r"Category:\s*(.+?)\s*$", row.memo)
        if m:
            row.bank_category = m.group(1)
        rows.append(row)
    acct_block = re.search(r"<(?:CC|BANK)ACCTFROM>(.*?)</(?:CC|BANK)ACCTFROM>", text, re.IGNORECASE | re.DOTALL)
    acct_id = _ofx_value(acct_block.group(1) if acct_block else text, "ACCTID") or ""
    acct_type = ((_ofx_value(acct_block.group(1), "ACCTTYPE") if acct_block else None) or "").upper()
    digits = re.sub(r"\D", "", acct_id)
    number_key, full_key, last4 = _number_keys(bank, digits)
    # Tangerine sends its Mastercard as a bank statement: a credit line whose number is a
    # card number. Any bank could, so it's the card number that decides.
    is_card = re.search(r"<CCACCTFROM>", text, re.IGNORECASE) is not None or \
        (acct_type == "CREDITLINE" and _is_card_number(digits))
    tangerine = bank == "Tangerine"
    number_keys = [k for k in (full_key, number_key) if k]
    numbers = {"number_key": number_key, "full_key": full_key}
    if is_card:
        keys = number_keys + (([f"tangerine-card:{last4}"] if last4 else []) + ["tangerine-card"] if tangerine else [])
        hint = AccountHint(keys, "credit_card", "Tangerine Mastercard" if tangerine else f"{bank} card" if bank else "Credit card",
                           last4, bank=bank, **numbers)
    else:
        # Tangerine says SAVINGS for every bank account, chequing too: ACCTTYPE isn't trusted
        # for it (the file name decides below; without one it's a bank account, told by its number).
        kind = "savings" if acct_type in ("SAVINGS", "MONEYMRKT") and not tangerine else \
            "line_of_credit" if acct_type == "CREDITLINE" else "chequing"
        legacy = [f"ofx:{kind}:{last4}"] if last4 else []  # how version 1.0 keyed OFX accounts
        if tangerine and filename:
            # The file name only tells chequing from savings (both say SAVINGS).
            key, named, name = _tangerine_bank_account(filename)
            kind = kind if kind == "line_of_credit" else named
            hint = AccountHint(number_keys + [key], kind, name, last4, legacy, bank=bank, **numbers)
        else:
            # Tangerine calls chequing and savings alike, and without a file name there's nothing to tell them by.
            label = "account" if tangerine and kind == "chequing" else kind.replace("_", " ").title()
            hint = AccountHint(number_keys, kind, f"{bank} {label}" if bank else label, last4, legacy, bank=bank, **numbers)
    balance = None
    ledger_block = re.search(r"<LEDGERBAL>(.*?)(?:</LEDGERBAL>|<AVAILBAL>|$)", text, re.IGNORECASE | re.DOTALL)
    if ledger_block:
        amount, as_of = _ofx_value(ledger_block.group(1), "BALAMT"), _ofx_value(ledger_block.group(1), "DTASOF")
        try:
            if amount is not None and as_of:
                balance = (parse_date(as_of), to_cents(amount))
        except ValueError:
            balance = None
    covers_from = _ofx_covers_from(text, balance)
    covers = {"covers_from": covers_from, "covers_to": _ofx_covers_to(text, covers_from), "currency": _ofx_currency(text)}
    if is_card or hint.kind in ("credit_card", "line_of_credit"):
        return Part(hint, rows, balance, card_file=True, flip_guess=_flip_guess(rows), **covers)
    return Part(hint, rows, balance, **covers)


def _ofx_currency(text):
    """The currency a statement says it's in: its own CURDEF ("USD"), else None (issue #76). A row's ORIGCURRENCY or
    CURRENCY (a purchase made in another currency) never counts: the transaction list is left out."""
    outside = re.sub(r"<BANKTRANLIST>.*?(?:</BANKTRANLIST>|$)", "", text, flags=re.IGNORECASE | re.DOTALL)
    return csvlayout.currency_code(_ofx_value(outside, "CURDEF"))


def _ofx_listing(text, tag):
    """(the day, the value as written) of a tag at the top of a statement's transaction list (DTSTART, DTEND),
    each None when the statement doesn't say or the day can't be read."""
    listing = re.search(r"<BANKTRANLIST>(.*?)(?:<STMTTRN>|</BANKTRANLIST>|$)", text, re.IGNORECASE | re.DOTALL)
    value = _ofx_value(listing.group(1), tag) if listing else None
    try:
        return (parse_date(value) if value else None), value
    except ValueError:
        return None, value


def _ofx_covers_from(text, balance):
    """The first day a statement says its transactions cover (DTSTART, at the top of its transaction list), or
    None. A first day after its own last one (the balance's date, else DTEND) says nothing."""
    start = _ofx_listing(text, "DTSTART")[0]
    last = balance[0] if balance else _ofx_listing(text, "DTEND")[0]
    return None if start is None or (last is not None and start > last) else start


def _ofx_covers_to(text, covers_from):
    """The last day a statement says its transactions cover (DTEND, at the top of its transaction list), or None
    (issue #146). Midnight is the end of the day before: Tangerine writes the midnight after a download's last day.
    A last day before its own first one says nothing. One after its own balance's day is kept as it is: the
    balance check reads it as that day (ledger.check_span)."""
    end, value = _ofx_listing(text, "DTEND")
    if end and re.fullmatch(r"\d{8}000000(?:\.0*)?\s*(?:\[[^\]]*\])?", value.strip()):
        end = day_before(end)
    return None if end is None or (covers_from is not None and end < covers_from) else end


_PAYMENT_WORDS = re.compile(r"PAYMENT|PAIEMENT|THANK YOU|MERCI|REFUND|RETURN|REVERSAL|CREDIT|REWARD|CASH ?BACK|INTEREST PAID",
                            re.IGNORECASE)


def _flip_guess(rows):
    """From a card or credit line file's rows alone: does it write purchases as positive? True or False
    when there are enough purchases to tell (TRNTYPE says which rows are purchases when it can), else None."""
    typed = [r for r in rows if r.bank_type.upper() in ("DEBIT", "CREDIT")]
    if typed:
        purchases = [r for r in typed if r.bank_type.upper() == "DEBIT"]
    else:
        purchases = [r for r in rows if not _PAYMENT_WORDS.search(r.name)]
    if len(purchases) < 2:
        return None
    return sum(r.amount > 0 for r in purchases) >= 0.7 * len(purchases)


# What the app remembers about how an account's files are signed, kept in account_sources under keys
# of its own (they go with the account if it's merged away or deleted): signs:<account id>:<topic>:<value>.
def _remembered(conn, account_id, topic):
    row = conn.execute("SELECT key FROM account_sources WHERE account_id = ? AND key LIKE ?",
                       (account_id, f"signs:{account_id}:{topic}:%")).fetchone()
    return row["key"].rsplit(":", 1)[1] if row else None


def _remember(conn, account_id, topic, value):
    conn.execute("DELETE FROM account_sources WHERE account_id = ? AND key LIKE ?",
                 (account_id, f"signs:{account_id}:{topic}:%"))
    conn.execute("INSERT OR IGNORE INTO account_sources (key, account_id) VALUES (?, ?)",
                 (f"signs:{account_id}:{topic}:{value}", account_id))


def _flip(conn, part, account_id):
    """(flip, worth remembering): does this card file write purchases as positive, so its amounts and
    balance are flipped? Decided once per account. First by the rows the account already holds (the
    file's row with the same date and amount, or with the opposite sign), then by what was decided
    before, then by how the file looks."""
    if account_id is not None and part.rows:
        have = Counter((r["date"], r["amount"]) for r in conn.execute(
            "SELECT date, amount FROM transactions WHERE account_id = ? AND date BETWEEN ? AND ?",
            (account_id, part.first_date, part.last_date)))
        same = opposite = 0
        for r in part.rows:
            if have[(r.date, r.amount)] > 0:
                have[(r.date, r.amount)] -= 1
                same += 1
            elif have[(r.date, -r.amount)] > 0:
                have[(r.date, -r.amount)] -= 1
                opposite += 1
        if opposite >= 2 and opposite > same:  # one pair could be a purchase and its refund
            return True, True
        if same > opposite:
            return False, True
        kept = _remembered(conn, account_id, "flip")
        if kept:
            return kept == "yes", False
    return bool(part.flip_guess), part.flip_guess is not None


def _positive_balance(conn, account_id, balance, ours, answer):
    """A card file whose charges are negative and whose balance is above zero: what you owe written
    as positive, or a card in your favour (overpaid, or a refund bigger than the balance)? What
    you answered, else the sign that agrees with the balance the app has for that date (`ours`, with
    this file's rows counted), else what the account's earlier files were. With none of those, as
    the file writes it: a real difference between the file and the app."""
    if answer in ("owed", "favour"):
        _remember(conn, account_id, "positive", answer)
        return -balance if answer == "owed" else balance
    if ours is not None:
        if ours == balance:
            return balance
        if ours == -balance:
            return -balance
    return -balance if _remembered(conn, account_id, "positive") == "owed" else balance


def remember_positive(conn, account_id, answer):
    """How this card's files write a balance above zero, as you said on 3. Balances by changing *In
    your favour* on a file's balance: 'owed' or 'favour', like the answer to "Is $120.50 what you
    owe…?". Later files are read that way (_positive_balance)."""
    _remember(conn, account_id, "positive", answer)


def _match_rows(part):
    """The rows to find a card file's account by: as the app will have them if the file is flipped."""
    return [replace(r, amount=-r.amount) for r in part.rows] if part.flip_guess else part.rows


def balance_questions(conn, parsed, chosen=None):
    """[{index, name, amount}]: the card or credit line balances in this file the app can't read the
    sign of. Charges negative and a balance above zero is a card in your favour for most banks, and
    what you owe for some, so for an account with no balance yet (and no earlier answer) it asks:
    a balance the app already has settles it (see _positive_balance)."""
    out = []
    for i, part in enumerate(parsed.parts):
        if not (part.card_file and part.balance and part.balance[1] > 0):
            continue
        rows = _match_rows(part)
        account_id = (chosen or {}).get(i) or find_account(conn, part.account, rows, fingerprints(rows))
        name = suggested_name(conn, part.account)
        if account_id is not None:
            acct = conn.execute("SELECT name, kind, anchor_date FROM accounts WHERE id = ?", (account_id,)).fetchone()
            if acct is None or not ledger.is_debt(acct["kind"]) or acct["anchor_date"] is not None or \
                    _remembered(conn, account_id, "positive"):
                continue
            name = acct["name"]
        if _flip(conn, part, account_id)[0]:
            continue
        out.append({"index": i, "name": name, "amount": part.balance[1]})
    return out


def _is_card_number(digits):
    """A whole card number (13 to 19 digits passing the Luhn check), not an account number."""
    if not 13 <= len(digits) <= 19:
        return False
    total = sum(int(c) if i % 2 == 0 else sum(divmod(int(c) * 2, 10)) for i, c in enumerate(reversed(digits)))
    return total % 10 == 0


def _ofx_bank(text):
    """The bank an OFX file comes from (its <ORG>), or None if it doesn't say."""
    org = (_ofx_value(text, "ORG") or "").strip()
    if "tangerine" in org.lower() or (_ofx_value(text, "BANKID") or "").lstrip("0") == "614":
        return "Tangerine"  # 614 is Tangerine's institution number
    return banks.canonical(_unescape(org)) or None


def _unescape(text):
    return (text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
            .replace("&apos;", "'").replace("&quot;", '"'))


def csv_name_key(filename):
    """What a set-up CSV's file name says about its account, dates left out:
    'Visa transactions 2026-10-13 (1).csv' → 'visa transactions', and 'Visa transactions 2026-10-13.csv' too (issue
    #177: the 13 was taken for a repeat number). Budgets keep this key and find it again by it, so a name with no date
    in it gives exactly what it always has (scripts/tests/test_golden_account_keys.py)."""
    stem = _without_dates(filename)[0].replace("\0", " ").lower()
    stem = re.sub(r"\d{4}[-_.]?\d{2}[-_.]?\d{2}|\d{1,2}[-_.]\d{1,2}[-_.]\d{2,4}", " ", stem)
    return " ".join(re.sub(r"[^a-z0-9]+", " ", stem).split()) or "file"


def layout_kind(layout):
    """The kind of file a set-up CSV is, kept on its import: a bank that changes its columns, or a
    layout set up again, gives files worded differently, which count as another kind of file
    (the same date and amount is the same transaction: see _import_part)."""
    shape = repr([layout.get(k) for k in csvlayout.LAYOUT_KEYS])
    return f"csv:{layout['id']}:{hashlib.sha1(shape.encode()).hexdigest()[:8]}"


def csv_account_key(layout_id, filename):
    return f"csv:{layout_id}:{csv_name_key(filename)}"


def remember_csv_account(conn, layout_id, filename, account_id):
    """Files with this name (dates taken out) go to this account from now on. The account is
    also kept on record, under a key of its own, as one that gets files with this layout:
    banks reuse a file name for every account, so the name will point at whichever account
    answered last, and csv_account() looks for the others."""
    key = csv_account_key(layout_id, filename)
    conn.execute("INSERT INTO account_sources (key, account_id) VALUES (?, ?) ON CONFLICT(key) DO UPDATE "
                 "SET account_id = excluded.account_id", (key, account_id))
    conn.execute("INSERT OR IGNORE INTO account_sources (key, account_id) VALUES (?, ?)", (f"{key}#{account_id}", account_id))


def saved_layout(conn, sniffed):
    """The layout saved for files like this one, or None."""
    row = conn.execute("SELECT * FROM csv_layouts WHERE signature = ?", (csvlayout.signature(sniffed),)).fetchone() \
        or conn.execute("SELECT * FROM csv_layouts WHERE signature = ?", (csvlayout.legacy_signature(sniffed),)).fetchone()
    if row is None:
        return None
    layout = {k: row[k] for k in csvlayout.LAYOUT_KEYS if k != "desc_cols"}
    layout.update(id=row["id"], has_header=bool(row["has_header"]), negate=bool(row["negate"]),
                  desc_cols=[int(c) for c in row["desc_cols"].split(",") if c != ""])
    return layout


def save_layout(conn, sniffed, layout):
    """Saves (or replaces) the layout for files like this one. Returns its id."""
    layout = csvlayout.clean_layout(layout, sniffed["width"])
    values = (int(layout["has_header"]), layout["date_col"], layout["date_order"],
              ",".join(str(c) for c in layout["desc_cols"]), layout["amount_col"], layout["out_col"],
              layout["in_col"], int(layout["negate"]))
    signature = csvlayout.signature(sniffed)
    conn.execute("INSERT INTO csv_layouts (signature, has_header, date_col, date_order, desc_cols, amount_col, out_col, "
                 "in_col, negate) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(signature) DO UPDATE SET "
                 "has_header = excluded.has_header, date_col = excluded.date_col, date_order = excluded.date_order, "
                 "desc_cols = excluded.desc_cols, amount_col = excluded.amount_col, out_col = excluded.out_col, "
                 "in_col = excluded.in_col, negate = excluded.negate", (signature, *values))
    return conn.execute("SELECT id FROM csv_layouts WHERE signature = ?", (signature,)).fetchone()["id"]


def _parse_csv(text, filename, conn, picked=None):
    sniffed = csvlayout.sniff(text)
    currency = csvlayout.currency(sniffed)  # a Currency column: checked before anything's set up (issue #76)
    layout = saved_layout(conn, sniffed) if conn is not None else None
    if layout is None:
        raise NeedsSetup("layout", currency=currency)
    try:
        rows = [Row(day, cents, description) for day, cents, description in csvlayout.read(text, layout)]
        balance = csvlayout.running_balance(text, layout)
    except csvlayout.LayoutError as e:  # the bank changed its file: show the app its columns again
        raise NeedsSetup("layout", f"{e}. Set the file up again from the Inbox.", currency) from None
    key = csv_account_key(layout["id"], filename)
    try:
        account_id = picked or csv_account(conn, layout["id"], key, rows, balance)
    except NeedsSetup as e:  # which account? Not before the currency is checked
        e.currency = currency
        raise
    hint = AccountHint([key], "chequing", csv_account_name(filename), create=False, account_id=account_id)
    opening = (day_before(balance["date"]), balance["sign"] * balance["opening"]) if balance else None
    return Parsed("csv", [Part(hint, rows, opening=opening, currency=currency)], kind=layout_kind(layout))


# How well a set-up CSV fits an account (csv_fit), from -1 to 1.
CONTRADICTS, UNLIKELY, UNKNOWN, FITS = -1, -0.5, 0, 1
OVERLAP_ROWS = 3  # rows inside an account's dates before a file is judged by whether they match


def csv_fit(conn, account_id, rows, balance, trusted=False):
    """Whether a set-up CSV looks like this account's file: FITS, CONTRADICTS, UNLIKELY (maybe
    another sort of account) or UNKNOWN. Banks reuse one file name for every account, and a
    wrong account is silent wrong money. The evidence: rows inside the account's dates that
    are (or aren't) in it, a running-balance column that moves the way this sort of account's
    does (a bank account's rises with money in; a card's can go either way, by bank), and one
    that continues the balance the app has. `trusted`: the person already said this file name
    is this account, so a balance that doesn't continue (a missed download, a balance typed a
    little wrong) isn't held against it: stated_balance_note says so instead."""
    acct = conn.execute("SELECT kind FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if acct is None:
        return UNKNOWN
    scores = []
    if balance is not None:
        if ledger.is_debt(acct["kind"]):
            scores.append(FITS if balance["sign"] == -1 else UNLIKELY)
        else:
            scores.append(FITS if balance["sign"] == 1 else CONTRADICTS)
        ours = ledger.account_balance(conn, account_id, day_before(balance["date"]))
        if ours is not None and not trusted:
            scores.append(FITS if ours == balance["sign"] * balance["opening"] else CONTRADICTS)
    span = conn.execute("SELECT MIN(date) AS first, MAX(date) AS last FROM transactions WHERE account_id = ? "
                        "AND hint != ?", (account_id, ADJUSTMENT)).fetchone()  # a balance adjustment isn't a file's row
    inside = [r for r in rows if span["first"] and span["first"] <= r.date <= span["last"]]
    if len(inside) >= OVERLAP_ROWS:
        # Already there as the import sees it (issue #159): the same amount up to OTHER_KIND_DAYS away, each once,
        # nearest first (a bank's CSV dates things the day they were made, its Quicken file the day they posted).
        days = f"{ledger.OTHER_KIND_DAYS} days"
        have = [dict(t) for t in conn.execute(
            "SELECT id, date, amount FROM transactions WHERE account_id = ? AND hint != ? "
            "AND date BETWEEN date(?, '-' || ?) AND date(?, '+' || ?)",
            (account_id, ADJUSTMENT, min(r.date for r in inside), days, max(r.date for r in inside), days))]
        wanted = [{"id": i, "date": r.date, "amount": r.amount} for i, r in enumerate(inside)]
        matched = len(ledger.pair_nearest(wanted, have))
        scores.append(FITS if matched >= 0.5 * len(inside) else CONTRADICTS)
    if CONTRADICTS in scores:
        return CONTRADICTS
    if FITS in scores:
        return FITS
    return UNLIKELY if UNLIKELY in scores else UNKNOWN


# What an import says when a balance its file states for a day isn't the app's for that day (stated_balance_note).
OLDER_BALANCE = "The file says the balance was {theirs} on {day}; the app has {ours}"
CSV_OPENING = "This file's balance on {day} was {theirs}; the app has {ours}"


def stated_balance_note(conn, result):
    """What's off when a balance the file states for a day isn't the app's for that day: an older file's
    own balance ("The file says the balance was $2,850.00 on Sep 22; the app has $2,900.00"), or a
    set-up CSV's running balance before its first row, which doesn't continue the account's ("This
    file's balance on Oct 3 was $1,070.00; the app has $1,060.00"). For a cash account only: a card's
    files date purchases, which post later, so by date its balances don't add up (_import_part). ''
    when they agree, or there's nothing to compare.

    Worked out once the import is done (service._import_one): its rows in, and the account's balance
    adjustment worked out again (Inbox.check_balance). Before that, "the app has" left out what the
    file's own rows change about that day (issue #138)."""
    if result.stated_balance is None:
        return ""
    day, theirs, words = result.stated_balance
    ours = ledger.account_balance(conn, result.account_id, day)
    if ours is None or ours == theirs:
        return ""
    return words.format(theirs=money(theirs), day=short_day(day), ours=money(ours))


def csv_account(conn, layout_id, key, rows, balance):
    """The account a set-up CSV is for when looking at the file settles it, else None (the
    name, `key`, and the rows decide, as for any file). The account the name points to,
    unless the file contradicts it, or doesn't fit it while it fits exactly one other
    account that files with this layout go to; raises NeedsSetup('account') when the name's
    account is contradicted and no other fits: ask which account."""
    named = ledger.account_by_key(conn, [key])
    if named is None:
        return None
    fit = csv_fit(conn, named, rows, balance, trusted=True)
    if fit >= UNKNOWN:
        return None
    others = [r["account_id"] for r in conn.execute(
        "SELECT DISTINCT account_id FROM account_sources WHERE key LIKE ? AND account_id != ?",
        (f"csv:{layout_id}:%", named))]
    fitting = [a for a in others if csv_fit(conn, a, rows, balance) == FITS]
    if len(fitting) == 1:
        return fitting[0]
    if fit == CONTRADICTS:
        raise NeedsSetup("account")
    return None


def _parse_actual(text):
    """Actual's transaction CSV. Its Notes hold the bank's text when SimpleFIN brought the row in, else the person's
    own notes (_actual_description): then the payee's name is what it learns from."""
    reader = csv.DictReader(io.StringIO(text))
    out = []
    for r in reader:
        r = {(k or "").strip().lower(): (v or "").strip() for k, v in r.items()}
        try:
            out.append({"date": parse_date(r["date"]), "amount": to_cents(r["amount"]), "payee": r.get("payee", ""),
                        "description": _actual_description(r.get("notes", "")) or r.get("payee", ""),
                        "group": r.get("category_group", ""), "category": r.get("category", ""),
                        "account": r.get("account", ""), "income": False})
        except (ValueError, KeyError):
            continue
    return Parsed("actual", actual_rows=out, kind="actual")


# ── an old budgeting app's export (issue #212) ──

def _ynab_header(text):
    """The first line of a YNAB export CSV read as a header (comma-separated, or tab-separated for a currency
    written with a decimal comma), lower-cased, or None."""
    first = text.lstrip("﻿").split("\n", 1)[0]
    try:
        cells = next(csv.reader([first], delimiter="\t" if "\t" in first else ","))
    except (StopIteration, csv.Error):
        return None
    return [c.strip().lower() for c in cells]


def _parse_ynab(text):
    """YNAB's register: a row per transaction or split line. Amount = Inflow − Outflow. Transfers between accounts
    (`Transfer : …`), starting balances and the Credit Card Payments group teach nothing; `Inflow: Ready to Assign`
    teaches Income."""
    text = text.lstrip("﻿")
    comma = "\t" in text.split("\n", 1)[0]  # YNAB writes a decimal-comma currency's export with tabs
    reader = csv.reader(io.StringIO(text), delimiter="\t" if comma else ",")
    next(reader, None)
    lines = [[c.strip() for c in line] for line in reader if len(line) >= len(YNAB_REGISTER_HEADER)]
    order = _date_order(line[2] for line in lines)
    out = []
    for account, _flag, day, payee, both, group, category, _memo, outflow, inflow, *_ in lines:
        if not category or payee.lower().startswith("transfer :") or payee.lower() == "starting balance" \
                or group.lower() == "credit card payments":
            continue
        try:
            amount = _ynab_money(inflow, comma) - _ynab_money(outflow, comma)
            when = parse_date(day, order)
        except ValueError:
            continue
        income = both.lower() == "inflow: ready to assign" or (group.lower() == "inflow" and
                                                                category.lower() == "ready to assign")
        out.append({"date": when, "amount": amount, "payee": payee, "description": payee, "group": group,
                    "category": category, "account": account, "income": income})
    return Parsed("ynab", actual_rows=out, kind="ynab")


def _date_order(days):
    """Whether a column of dates puts the day or the month first (YNAB writes them as the person chose):
    'dmy' when a first number is over 12, 'mdy' when a second one is, else 'mdy'. ISO dates read either way."""
    for day in days:
        m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-]\d{2,4}", day)
        if m and int(m.group(1)) > 12:
            return "dmy"
        if m and int(m.group(2)) > 12:
            return "mdy"
    return "mdy"


def _parse_ynab_plan(text):
    """YNAB's `… - Plan.csv` alone (Safari unzipped the export): its plan, no transactions (old_budgets.ynab_plan)."""
    try:
        return Parsed("ynab", kind="ynab_plan", setup=old_budgets.ynab_plan(text))
    except old_budgets.NotAPlan as e:
        raise ImportError_(str(e)) from None


_ynab_money = old_budgets.ynab_money  # "$1,256.00", or "1.256,00 €" in a tab-separated export


def _parse_zip(path):
    """YNAB's export zip (its `… - Register.csv`) or Actual's (`db.sqlite` + `metadata.json`)."""
    try:
        with zipfile.ZipFile(path) as z:
            members = {Path(i.filename).name.lower(): i for i in z.infolist()
                       if not i.is_dir() and not Path(i.filename).name.startswith("._")}
            db = members.get("db.sqlite")
            register = next((i for name, i in members.items() if name.endswith("register.csv")), None)
            if db and "metadata.json" in members:
                if db.file_size > EXPORT_LIMIT:
                    raise ImportError_("This Actual Budget export is too big to read.")
                with tempfile.TemporaryDirectory() as folder:
                    copy = Path(folder) / "db.sqlite"
                    with z.open(db) as source, open(copy, "wb") as target:
                        while chunk := source.read(1 << 20):
                            target.write(chunk)
                    return _parse_actual_db(copy)
            plan = next((i for name, i in members.items() if name.endswith("plan.csv")), None)
            if register or plan:
                if any(i.file_size > EXPORT_LIMIT for i in (register, plan) if i):
                    raise ImportError_("This YNAB export is too big to read.")
                parsed = _parse_ynab(_decode(z.read(register))) if register else Parsed("ynab", kind="ynab")
                if plan:
                    parsed.setup = _parse_ynab_plan(_decode(z.read(plan))).setup
                return parsed
    except (zipfile.BadZipFile, zipfile.LargeZipFile, RuntimeError, NotImplementedError, EOFError) as e:
        raise ImportError_(f"This zip can't be read ({e}).") from None
    raise ImportError_("This zip isn't a YNAB or Actual Budget export.")


# Actual's own schema: when Actual changes it, this changes with it. A split line without a payee of its own has
# its parent's.
_ACTUAL_ROWS = """
SELECT t.date, t.amount, t.imported_description, p.name AS payee, p.transfer_acct,
       c.name AS category, c.is_income, g.name AS grp, a.name AS account
FROM transactions t
JOIN accounts a ON a.id = t.acct
LEFT JOIN transactions parent ON parent.id = t.parent_id
LEFT JOIN category_mapping cm ON cm.id = t.category
LEFT JOIN categories c ON c.id = COALESCE(cm.transferId, t.category)
LEFT JOIN category_groups g ON g.id = c.cat_group
LEFT JOIN payee_mapping pm ON pm.id = COALESCE(t.description, parent.description)
LEFT JOIN payees p ON p.id = COALESCE(pm.targetId, t.description, parent.description)
WHERE t.tombstone = 0 AND t.isParent = 0 AND a.offbudget = 0 AND COALESCE(t.starting_balance_flag, 0) = 0
"""


def _parse_actual_db(path):
    """Actual's budget, from a copy opened read-only: its transactions in budget accounts, split lines and not their
    parents. A transfer between accounts (its payee is one: transfer_acct) teaches nothing; an income category teaches
    Income. The bank's text is imported_description, else the payee's name: never the notes, the person's own."""
    try:
        conn = sqlite3.connect(f"{Path(path).as_uri()}?mode=ro", uri=True)
        try:
            rows = conn.execute(_ACTUAL_ROWS).fetchall()
            plan = old_budgets.actual_plan(conn)
        finally:
            conn.close()
    except sqlite3.Error as e:
        raise ImportError_(f"This Actual Budget export's database isn't one the app can read ({e}).") from None
    out = []
    for day, amount, imported, payee, transfer, category, income, group, account in rows:
        if transfer or not category:
            continue
        try:
            when = parse_date(str(day))
        except ValueError:
            continue
        description = (imported or "").strip() or (payee or "")  # its notes are the person's own
        out.append({"date": when, "amount": int(amount or 0), "payee": payee or "", "description": description,
                    "group": group or "", "category": category, "account": account or "", "income": bool(income)})
    return Parsed("actual", actual_rows=out, kind="actual_db", setup=plan)


# ── the budget's currency ────────────────────────────────────

def budget_currency(conn):
    """The budget's currency ("CAD"), or None until a file says one (issue #76). Kept in meta; never changes once set."""
    row = conn.execute("SELECT value FROM meta WHERE key = 'currency'").fetchone()
    return row["value"] if row and row["value"] else None


def set_budget_currency(conn, currency):
    """Sets the budget's currency, unless it has one. Call inside db.write()."""
    conn.execute("INSERT OR IGNORE INTO meta (key, value) VALUES ('currency', ?)", (currency,))


def majority_currency(conn, parsed_files):
    """The currency most of these files' accounts say, or None when none says one (issue #76). Each account counts
    once, whatever file it's in (an RBC CSV with three accounts counts three, two downloads of one account count one),
    and a tie goes to the currency whose accounts have more transactions (the most a file of it has, or the account
    has already): Chequing (CAD, 300 transactions), Mastercard (CAD, 120), US Dollar (USD, 15) → CAD. A file that
    says no currency (Tangerine's CSVs) counts for nothing."""
    accounts = {}
    for parsed in parsed_files:
        for part in parsed.parts:
            if not part.currency:
                continue
            rows = _match_rows(part)
            found = find_account(conn, part.account, rows, fingerprints(rows))
            identity = ("account", found) if found else ("file", tuple(part.account.keys) or part.account.name)
            held = conn.execute("SELECT COUNT(*) FROM transactions WHERE account_id = ?",
                                (found,)).fetchone()[0] if found else 0
            currency, most = accounts.get(identity, (part.currency, 0))
            accounts[identity] = (currency, max(most, held, len(part.rows)))
    return most_said(accounts.values())


def most_said(accounts):
    """The currency most of these (currency, transactions) accounts are in; a tie goes to the one with more
    transactions, then the first code in alphabetical order (so it's always the same). None when there are none."""
    tally = {}
    for currency, transactions in accounts:
        count, total = tally.get(currency, (0, 0))
        tally[currency] = (count + 1, total + transactions)
    return min(tally, key=lambda c: (-tally[c][0], -tally[c][1], c)) if tally else None


def fitting(conn, parsed, currency):
    """(the file with only the accounts that fit a budget in `currency`, [the parts left out]). An account fits when
    the file says it's in that currency or says nothing (Tangerine's CSVs). A file whose accounts are all in another
    currency raises OtherCurrency: "This file is in USD; your budget is in CAD." In a file with several accounts (RBC's
    CSV, an OFX file with several statements) only the other currency's are left out, so they're never asked about
    ("new account?", "is it what you owe?"). `currency` None (the budget has none yet): the one most of the file's own
    accounts say."""
    if parsed.format in LEARNT_FORMATS:
        return parsed, []
    currency = currency or majority_currency(conn, [parsed])
    skipped = [p for p in parsed.parts if p.currency and p.currency != currency]
    if not skipped:
        return parsed, []
    kept = [p for p in parsed.parts if not p.currency or p.currency == currency]
    if not kept:
        raise OtherCurrency(Counter(p.currency for p in skipped).most_common(1)[0][0], currency)
    return replace(parsed, parts=kept), skipped


def kept_file_currency(conn, imp, path):
    """The currency an imported file, kept in Imported Files, says the import's account is in, or None (issue #76:
    a budget from before 1.4.3 takes the currency its files say)."""
    parsed = parse(path, conn, imp["account_id"])
    if parsed.format in LEARNT_FORMATS:
        return None
    part = _part_of(conn, parsed, imp["account_id"])
    return part.currency if part else None


# ── fingerprints ─────────────────────────────────────────────

def fingerprint(date, amount, name, occurrence):
    """Stable identity of an imported row. NEVER change this (see the module docstring)."""
    norm = re.sub(r"[^A-Z0-9]", "", str(name).upper())
    return hashlib.sha1(f"{date}|{amount}|{norm}|{occurrence}".encode()).hexdigest()[:20]


def fingerprints(rows):
    seen = {}
    out = []
    for r in rows:
        norm = re.sub(r"[^A-Z0-9]", "", r.name.upper())
        k = (r.date, r.amount, norm)
        out.append(fingerprint(r.date, r.amount, r.name, seen.get(k, 0)))
        seen[k] = seen.get(k, 0) + 1
    return out


# ── adding to the database ───────────────────────────────────

@dataclass
class Result:
    filename: str
    format: str
    account_id: int = None
    account_name: str = ""
    new_account: bool = False
    total: int = 0
    added: int = 0
    duplicates: int = 0
    categorized: int = 0      # without asking (set once the new rows arrive in the inbox)
    to_review: int = 0
    first_date: str = None
    last_date: str = None
    balance_note: str = ""
    import_id: int = None
    new_ids: list = field(default_factory=list)  # for the inbox
    stated_balance: tuple = None  # (day, cents, words): a balance the file states for a day, compared with the
                                  # app's once the import is done (stated_balance_note)

    def as_dict(self):
        return {k: v for k, v in self.__dict__.items() if k not in ("new_ids", "stated_balance")}


def find_account(conn, hint, rows=(), fps=()):
    """The existing account a file's rows belong to, or None: by what the file says
    (`hint.keys`), else the one account that already has the file's rows."""
    return hint.account_id or _account_by_keys(conn, hint) or ledger.account_by_key(conn, hint.legacy_keys) \
        or account_with_rows(conn, hint.kind, rows, fps)


def _account_by_keys(conn, hint):
    """The account a file's keys find, most specific first. One found by the last four digits
    of its number alone has to be an account this file can be: the same sort (a card isn't a
    chequing account), at the same bank (a file that doesn't name its bank doesn't join an
    account at a named one), and without another whole number on record (two accounts can
    end in the same four digits)."""
    for key in hint.keys:
        found = ledger.account_by_key(conn, [key])
        if found is None:
            continue
        if key != hint.number_key or _same_number_account(conn, hint, found):
            return found
    return None


def _same_number_account(conn, hint, account_id):
    acct = conn.execute("SELECT kind, bank FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if acct is None:
        return False
    if ledger.is_debt(acct["kind"]) != ledger.is_debt(hint.kind):
        return False
    if hint.bank is None and acct["bank"] is not None:
        return False
    if hint.full_key:
        prefix = hint.full_key.rsplit(":", 1)[0] + ":"
        if conn.execute("SELECT 1 FROM account_sources WHERE account_id = ? AND key LIKE ? AND key != ?",
                        (account_id, prefix + "%", hint.full_key)).fetchone():
            return False
    return True


def find_or_create_account(conn, hint, rows=(), fps=()):
    """The account a file's rows belong to (see find_account), else a new one (raises
    NeedsSetup instead when `hint.create` is off). A found account learns the file's keys,
    so the next file from it is recognised straight away."""
    account_id = find_account(conn, hint, rows, fps)
    if account_id:
        learn_keys(conn, hint, account_id)
        return account_id, False
    if not hint.create:
        raise NeedsSetup("account")
    return create_account_for(conn, hint), True


def learn_keys(conn, hint, account_id, chosen=False):
    """The account remembers what this file calls it (and its bank, if it had none). A key
    another account already has stays with it, unless the person chose this account."""
    for key in hint.keys:
        conn.execute("INSERT INTO account_sources (key, account_id) VALUES (?, ?) ON CONFLICT(key) DO " +
                     ("UPDATE SET account_id = excluded.account_id" if chosen else "NOTHING"), (key, account_id))
    if hint.bank:
        conn.execute("UPDATE accounts SET bank = ? WHERE id = ? AND bank IS NULL", (hint.bank, account_id))


def suggested_name(conn, hint):
    """The name a new account for this file gets: what the file calls it, made unique."""
    name = hint.name
    if conn.execute("SELECT 1 FROM accounts WHERE name = ? COLLATE NOCASE", (name,)).fetchone():
        name = f"{name} {hint.last4}" if hint.last4 else f"{name} 2"
    return name


def create_account_for(conn, hint, name=None):
    """A new account for a file's rows, knowing the file's keys."""
    name = name or suggested_name(conn, hint)
    keys = [k for k in hint.keys if not conn.execute("SELECT 1 FROM account_sources WHERE key = ?", (k,)).fetchone()]
    account_id = ledger.create_account(conn, name, hint.kind, keys=keys, last4=hint.last4, bank=hint.bank)
    log.info("Created account %s (%s)", name, hint.kind)
    return account_id


def account_with_rows(conn, kind, rows, fps):
    """The one existing account that already has nearly all of these rows (by fingerprint),
    or None. Rows in another account with the same date, amount and description are the
    same transactions, so it's the same account, whatever the file calls it."""
    if not fps:
        return None
    found = {}
    for i in range(0, len(fps), 500):
        chunk = list(fps[i:i + 500])
        for r in conn.execute(
                f"SELECT account_id, fingerprint FROM transactions WHERE fingerprint IN ({','.join('?' * len(chunk))})",
                chunk):
            found.setdefault(r["account_id"], set()).add(r["fingerprint"])
    matches = []
    for account_id, shared in found.items():
        acct = conn.execute("SELECT a.kind, MIN(t.date) AS first, MAX(t.date) AS last FROM accounts a "
                            "JOIN transactions t ON t.account_id = a.id WHERE a.id = ?", (account_id,)).fetchone()
        if ledger.is_debt(acct["kind"]) != ledger.is_debt(kind):
            continue
        overlapping = [fp for row, fp in zip(rows, fps) if acct["first"] <= row.date <= acct["last"]]
        hits = sum(1 for fp in overlapping if fp in shared)
        if hits >= min(3, len(rows)) and hits >= 0.8 * len(overlapping):
            matches.append(account_id)
    return matches[0] if len(matches) == 1 else None


def import_parsed(conn, parsed, filename, sha, archived_path=None, accounts=None, answers=None):
    """Adds the new rows of a parsed bank file, one Result per account in the file; their
    `new_ids` are for the inbox. `accounts`: {part index: account id} for parts whose
    account the person chose. `answers`: {part index: 'owed' or 'favour'} for a card balance the
    person said the sign of (see balance_questions). Call inside db.write()."""
    if parsed.format in LEARNT_FORMATS:
        raise ImportError_("YNAB and Actual Budget exports are learnt from, not imported.")
    accounts, answers = accounts or {}, answers or {}
    return [_import_part(conn, parsed.format, part, filename, sha, archived_path, accounts.get(i), parsed.kind,
                         answers.get(i))
            for i, part in enumerate(parsed.parts)]


def _usable_fitids(rows):
    """Each row's bank ID, or None where it repeats within the file. A bank's transaction ID is a hint, not proof:
    banks repeat them (one per day, 1, 2, 3… in every download, one for two identical coffees). One that repeats
    within the file says nothing about its rows, which the fingerprint tells apart (it counts identical rows)."""
    repeated = {f for f, n in Counter(r.fitid for r in rows if r.fitid).items() if n > 1}
    return [None if row.fitid in repeated else row.fitid for row in rows]


def _twins(conn, account_id, kind, part, fps, fitids):
    """{row index: (id, fitid) of the transaction in the account that the file's row is}, for the rows the account
    already has. First every row's exact twin: its fingerprint, else its bank ID. Those transactions leave the pool.

    Then, over every row left at once, the rows from a different kind of file (this bank's CSV, when this is its
    Quicken file, or a layout set up again): the same amount, a day or two either side, is the same transaction,
    whatever each file called it and whenever it was dated (posting moves a date). Each is matched once, nearest date
    first: not in the order of the file, where a new row would take the twin of an old one. Only where one of the two
    rows falls within the other's file dates: the rows at the edges of two downloads (one ending Oct 15, the next
    starting Oct 16, or overlapping by a day) are different transactions, and a fare on the 16th isn't the 14th's
    (issue #124; ledger.one_transaction_in_two_files)."""
    twins = {}
    for i, (row, fp) in enumerate(zip(part.rows, fps)):
        existing = conn.execute("SELECT id, fitid FROM transactions WHERE account_id = ? AND fingerprint = ?",
                                (account_id, fp)).fetchone()
        if existing is None and fitids[i]:
            existing = _by_fitid(conn, account_id, row, fitids[i])
        if existing is not None:
            twins[i] = existing
    _one_row_each(conn, account_id, part, fitids, twins)
    gone = {t["id"] for t in twins.values()}
    others = [dict(r) for r in conn.execute(  # never a balance adjustment: it stands for rows still to come
        "SELECT t.id, t.date, t.amount, i.format AS kind, i.first_date AS first, i.last_date AS last "
        "FROM transactions t JOIN imports i ON i.id = t.import_id "
        "WHERE t.account_id = ? AND t.date BETWEEN date(?, ?) AND date(?, ?) AND t.hint != ?",
        (account_id, part.first_date or "", f"-{ledger.OTHER_KIND_DAYS} days",
         part.last_date or "", f"+{ledger.OTHER_KIND_DAYS} days", ADJUSTMENT))
        if r["id"] not in gone and not ledger.same_kind_of_file(r["kind"], kind)]
    left = [{"id": i, "date": row.date, "amount": row.amount, "first": part.first_date, "last": part.last_date}
            for i, row in enumerate(part.rows) if i not in twins]
    for i, other_id in ledger.pair_nearest(left, others, allowed=ledger.one_transaction_in_two_files):
        twins[i] = conn.execute("SELECT id, fitid FROM transactions WHERE id = ?", (other_id,)).fetchone()
    return twins


def _by_fitid(conn, account_id, row, fitid):
    """The transaction in the account with this bank ID. The same ID counts only for the same amount, about when it
    was (posting moves a date)."""
    return conn.execute(
        "SELECT id, fitid, date, amount, raw_name FROM transactions WHERE account_id = ? AND fitid = ? AND amount = ? "
        "AND date BETWEEN date(?, ?) AND date(?, ?)",
        (account_id, fitid, row.amount, row.date, f"-{FITID_DAYS} days", row.date, f"+{FITID_DAYS} days")).fetchone()


def _one_row_each(conn, account_id, part, fitids, twins):
    """A transaction is one row's of a file. Two rows can find the same one, one by its fingerprint and the other by its
    bank ID: two identical $4.00 coffees, and the bank's later download has one re-dated (its ID kept) and the other as
    it was, which is the first coffee's fingerprint (the first of its kind that day). The row whose bank ID the
    transaction carries keeps it. The other takes the transaction its own bank ID finds, when no row of the file has it,
    and with a bank ID the account doesn't have it's a transaction of its own: a second coffee bought that day. Without
    a bank ID to tell them apart, both stay on the one transaction, as before.

    A row alone in its file can be the second coffee too: a download of a past range ending before the first posted
    lists only the second, and its fingerprint finds the first. A row whose fingerprint finds a transaction carrying
    another bank ID takes the transaction its own bank ID finds, when no row of the file has that one and it's the same
    as the row (date, amount and wording): only coffees that can't be told apart change places, so a bank that numbers
    its rows afresh in every download can't swap two different transactions. Changes `twins` in place (review of #148:
    Remove import deleted or misdated the transaction the second row was, and a real second purchase was lost)."""
    while True:
        changed = False
        taken = {t["id"] for t in twins.values()}
        for i, t in list(twins.items()):
            if fitids[i] and t["fitid"] and t["fitid"] != fitids[i]:
                own = _by_fitid(conn, account_id, part.rows[i], fitids[i])
                row = part.rows[i]
                if own is not None and own["id"] not in taken and \
                        (own["date"], own["amount"], own["raw_name"]) == (row.date, row.amount, row.name):
                    twins[i] = own
                    taken.add(own["id"])
                    changed = True
        rows_of = {}
        for i, t in twins.items():
            rows_of.setdefault(t["id"], []).append(i)
        for rows in (r for r in rows_of.values() if len(r) > 1):
            keeper = next((i for i in rows if fitids[i] and fitids[i] == twins[i]["fitid"]), None)
            if keeper is None:
                continue
            taken = {t["id"] for t in twins.values()}
            for i in rows:
                if i == keeper or not fitids[i]:
                    continue
                own = _by_fitid(conn, account_id, part.rows[i], fitids[i])
                if own is not None and own["id"] not in taken:
                    twins[i] = own
                    changed = True
                elif not conn.execute("SELECT 1 FROM transactions WHERE account_id = ? AND fitid = ?",
                                      (account_id, fitids[i])).fetchone():
                    del twins[i]
                    changed = True
            if changed:
                break  # every change leaves fewer rows sharing a transaction: count them again
        if not changed:
            return


def _free_fingerprint(conn, account_id, rows, i, fp):
    """The fingerprint row i is stored with: its own, or, when another transaction in the account has that already
    (_one_row_each: the second coffee bought the day the first was, whose fingerprint the first has), the same row's
    next occurrence no transaction has, counted after the file's own identical rows. fingerprint() is unchanged."""
    def taken(f):
        return conn.execute("SELECT 1 FROM transactions WHERE account_id = ? AND fingerprint = ?",
                            (account_id, f)).fetchone() is not None
    if not taken(fp):
        return fp
    row = rows[i]
    key = (row.date, row.amount, re.sub(r"[^A-Z0-9]", "", row.name.upper()))
    n = sum(1 for r in rows if (r.date, r.amount, re.sub(r"[^A-Z0-9]", "", r.name.upper())) == key)
    while taken(fingerprint(row.date, row.amount, row.name, n)):
        n += 1
    return fingerprint(row.date, row.amount, row.name, n)


def _note(conn, import_id, txn_id, row, fp, fitid):
    """Notes that this import's file has this transaction, and how (issue #148): what Remove import moves it to when
    the file it's under is removed. Returns whether it's new."""
    return conn.execute(
        "INSERT OR IGNORE INTO import_rows (import_id, transaction_id, date, raw_name, raw_memo, bank_type, "
        "bank_category, fingerprint, fitid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (import_id, txn_id, row.date, row.name, row.memo, row.bank_type, row.bank_category, fp, fitid)).rowcount > 0


def note_kept_file(conn, imp, path):
    """An import from before version 12 noted only the transactions it added. This reads its file again (kept in
    Imported Files) and notes every transaction in its account that the file has, found as an import finds them
    (issue #148). From version 13 it also notes the balance the file states, whether or not it became the
    account's (issue #169). It changes no transaction. Returns how many notes it added. Call inside db.write()."""
    acct = conn.execute("SELECT kind FROM accounts WHERE id = ?", (imp["account_id"],)).fetchone()
    parsed = parse(path, conn)
    if acct is None or parsed.format in LEARNT_FORMATS:
        return 0
    part = _part_of(conn, parsed, imp["account_id"])
    if part is None:
        return 0
    flipped = part.card_file and ledger.is_debt(acct["kind"]) and _flip(conn, part, imp["account_id"])[0]
    if flipped:
        part = replace(part, rows=[replace(r, amount=-r.amount) for r in part.rows],
                       balance=(part.balance[0], -part.balance[1]) if part.balance else None)
    if part.balance and imp["file_balance_date"] is None:  # one that set the balance has it already, as its import read it
        as_of, balance = part.balance
        if part.card_file and ledger.is_debt(acct["kind"]) and not flipped and balance > 0:
            balance = _positive_balance(conn, imp["account_id"], balance,
                                        ledger.account_balance(conn, imp["account_id"], as_of), None)
        conn.execute("UPDATE imports SET file_balance_date = ?, file_balance = ? WHERE id = ?",
                     (as_of, balance, imp["id"]))
    fps, fitids = fingerprints(part.rows), _usable_fitids(part.rows)
    return sum(_note(conn, imp["id"], t["id"], part.rows[i], fps[i], fitids[i])
               for i, t in _twins(conn, imp["account_id"], imp["format"], part, fps, fitids).items())


def _part_of(conn, parsed, account_id):
    """The part of a file that went into this account: its only one, or the one the account is found for."""
    if len(parsed.parts) == 1:
        return parsed.parts[0]
    for part in parsed.parts:
        rows = _match_rows(part)
        if find_account(conn, part.account, rows, fingerprints(rows)) == account_id:
            return part
    return None


def _import_part(conn, fmt, part, filename, sha, archived_path, account_id=None, kind=None, answer=None):
    kind = kind or fmt
    result = Result(filename, fmt, total=len(part.rows), first_date=part.first_date, last_date=part.last_date)
    notes = list(part.notes)
    rows = _match_rows(part)
    if account_id is None:
        account_id, created = find_or_create_account(conn, part.account, rows, fingerprints(rows))
    else:
        learn_keys(conn, part.account, account_id, chosen=True)
        created = False
    acct = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    flipped = False
    if part.card_file and ledger.is_debt(acct["kind"]):
        # Purchases negative, what you owe a negative balance: some banks write them the other way round.
        flipped, remember = _flip(conn, part, account_id)
        if remember:
            _remember(conn, account_id, "flip", "yes" if flipped else "no")
        if flipped:
            part = replace(part, rows=[replace(r, amount=-r.amount) for r in part.rows],
                           balance=(part.balance[0], -part.balance[1]) if part.balance else None)
            notes.append("This file shows purchases as positive: the signs were flipped")
    fps = fingerprints(part.rows)
    result.account_id, result.account_name, result.new_account = account_id, acct["name"], created
    import_id = conn.execute(
        "INSERT INTO imports (filename, sha256, account_id, format, rows_total, first_date, last_date, covers_from, "
        "covers_to, archived_path) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (filename, sha, account_id, kind, len(part.rows), part.first_date, part.last_date, part.covers_from,
         part.covers_to, archived_path)).lastrowid
    result.import_id = import_id

    fitids = _usable_fitids(part.rows)
    twins = _twins(conn, account_id, kind, part, fps, fitids)
    for i, (row, fp) in enumerate(zip(part.rows, fps)):
        fitid, existing = fitids[i], twins.get(i)
        # The ID is kept only where no other transaction in the account has it (it's unique there).
        keep_fitid = fitid if fitid and not conn.execute(
            "SELECT 1 FROM transactions WHERE account_id = ? AND fitid = ?", (account_id, fitid)).fetchone() else None
        if existing is not None:
            if keep_fitid and not existing["fitid"]:
                conn.execute("UPDATE transactions SET fitid = ? WHERE id = ?", (keep_fitid, existing["id"]))
            _note(conn, import_id, existing["id"], row, fp, fitid)
            result.duplicates += 1
            continue
        desc = describe(row.name, row.memo, acct["kind"])
        # One you added by hand (no fingerprint, bank ID or import) is the same transaction when
        # the bank's file brings it: same amount, a few days either side (a transfer's other half
        # the app added: as many as a transfer pairs over), each matched once.
        mine = conn.execute(
            "SELECT id FROM transactions WHERE account_id = ? AND fingerprint IS NULL AND fitid IS NULL "
            "AND import_id IS NULL AND amount = ? "
            "AND abs(julianday(date) - julianday(?)) <= CASE WHEN hint = ? THEN ? ELSE ? END "
            "ORDER BY abs(julianday(date) - julianday(?)), id LIMIT 1",
            (account_id, row.amount, row.date, ADDED_HALF, transfers.MARK_WINDOW_DAYS, MANUAL_DAYS, row.date)).fetchone()
        if mine is not None:
            # It takes what the bank says and keeps what you decided (category, split, note, payee, by_you). A balance
            # adjustment from Check balance… takes the bank's payee too: "Balance adjustment" was the app's (issue #137).
            payee_id, similar = ledger.resolve_payee(conn, desc)
            # Remembered as it is, so Remove import of the last file that has it puts it back (issue #149).
            conn.execute("INSERT OR REPLACE INTO before_file (transaction_id, date, raw_name, raw_memo, bank_type, "
                         "bank_category, hint, payee_id, similar_payee_id, after_import, file_payee_id) "
                         "SELECT id, date, raw_name, raw_memo, bank_type, bank_category, hint, payee_id, similar_payee_id, "
                         "after_import, CASE WHEN hint = ? THEN ? ELSE COALESCE(payee_id, ?) END "
                         "FROM transactions WHERE id = ?", (ADJUSTMENT, payee_id, payee_id, mine["id"]))
            conn.execute("UPDATE transactions SET date = ?, raw_name = ?, raw_memo = ?, bank_type = ?, bank_category = ?, "
                         "hint = ?, fingerprint = ?, fitid = ?, import_id = ?, after_import = NULL, "
                         "payee_id = CASE WHEN hint = ? THEN ? ELSE COALESCE(payee_id, ?) END, "
                         "similar_payee_id = CASE WHEN hint = ? THEN ? ELSE similar_payee_id END WHERE id = ?",
                         (row.date, row.name, row.memo, row.bank_type, row.bank_category, transaction_hint(desc),
                          _free_fingerprint(conn, account_id, part.rows, i, fp),
                          keep_fitid, import_id, ADJUSTMENT, payee_id, payee_id, ADJUSTMENT, similar, mine["id"]))
            _note(conn, import_id, mine["id"], row, fp, fitid)
            result.duplicates += 1
            continue
        payee_id, similar = ledger.resolve_payee(conn, desc)
        result.new_ids.append(conn.execute(
            "INSERT INTO transactions (account_id, date, amount, payee_id, raw_name, raw_memo, bank_type, "
            "bank_category, hint, fingerprint, fitid, import_id, similar_payee_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (account_id, row.date, row.amount, payee_id, row.name, row.memo, row.bank_type, row.bank_category,
             transaction_hint(desc), _free_fingerprint(conn, account_id, part.rows, i, fp), keep_fitid, import_id,
             similar)).lastrowid)
        _note(conn, import_id, result.new_ids[-1], row, fp, fitid)
    result.added = len(result.new_ids)
    conn.execute("UPDATE imports SET rows_new = ? WHERE id = ?", (result.added, import_id))

    if part.balance:
        # The bank's own balance beats one typed in by hand: a balance typed during the day
        # misses what the bank adds later that day, and every balance is worked out from
        # this one. So a file's balance replaces any as old as it, or older: a typed one without
        # a word, and that's where the balance check starts. One from an earlier file is checked
        # against this one by what arrived since (ledger.balance_difference): what no transaction
        # explains waits in the Inbox as a balance adjustment (Inbox.check_balance, once the
        # rows have arrived), so the budget's starting balance stays put.
        as_of, balance = part.balance
        ours = ledger.account_balance(conn, account_id, as_of)
        if part.card_file and ledger.is_debt(acct["kind"]) and not flipped and balance > 0:
            balance = _positive_balance(conn, account_id, balance, ours, answer)
            if balance < 0:
                notes.append("The file's balance read as what you owe")
        conn.execute("UPDATE imports SET file_balance_date = ?, file_balance = ? WHERE id = ?",
                     (as_of, balance, import_id))
        if acct["anchor_date"] is None or as_of >= acct["anchor_date"]:
            checked = acct["anchor_source"] == "file" and acct["check_from"] is not None
            conn.execute("UPDATE accounts SET anchor_date = ?, anchor_balance = ?, anchor_source = 'file', check_from = ? "
                         "WHERE id = ?", (as_of, balance, acct["check_from"] if checked else import_id, account_id))
            # Remembered so that removing this import puts the balance it replaced back.
            conn.execute("UPDATE imports SET anchor_before_date = ?, anchor_before_balance = ?, anchor_before_source = ?, "
                         "anchor_after_date = ?, anchor_after_balance = ? WHERE id = ?",
                         (acct["anchor_date"], acct["anchor_balance"], acct["anchor_source"], as_of, balance, import_id))
            if not checked and ours is not None and ours != balance:
                log.info("%s: balance on %s corrected from the file by %+d cents", acct["name"], as_of, balance - ours)
        elif not ledger.is_debt(acct["kind"]):
            # An older file's balance, by date: not for a card, whose files bring charges dated before they posted.
            result.stated_balance = (as_of, balance, OLDER_BALANCE)
    if part.opening and not ledger.is_debt(acct["kind"]):
        # A set-up CSV's balance before its first row, by date: not for a card, whose CSVs date purchases, which post
        # later (its balance moves as they post).
        result.stated_balance = (*part.opening, CSV_OPENING)
    result.balance_note = ". ".join(notes)
    return result


def learn_from_export(conn, parsed, make=True):
    """Payee → category examples from an old budgeting app's export (LEARNT_FORMATS), which suggest categories as
    past transactions do. Never imported as transactions.

    Categories are matched by name, including names they used to have (so renaming "Eating Out" to "Food" here
    still matches the export's "Eating Out"); a card's payment category never. Income (YNAB's `Inflow: Ready to
    Assign`, Actual's income categories) teaches the app's own Income. Until the budget has a category of yours, an
    export makes the categories its transactions name, in their groups (decided on #212; never in a group the app
    keeps for itself, like YNAB's Hidden Categories: setup_file.RESERVED_GROUPS); after that it only teaches, and
    the rows naming a category the budget doesn't have are skipped, so the categories you left out don't come back.
    Card payments and transfers between accounts never teach (the readers leave them out). `make` False: it only
    teaches whatever the budget has (service._bringing: after setting up). Each example once, by its own `source` ('ynab' or 'actual').
    Returns {'examples': n (new ones), 'already_learnt': n, 'categories_created': [...], 'skipped': n, 'payees': [the
    ids of the payees new examples taught, each once]}."""
    created, examples, already, skipped, payees = [], 0, 0, 0, []
    seen = {}  # (payee, category, amount, date) → how many of those this file has had so far
    source = "ynab" if parsed.format == "ynab" else "actual"
    make = make and not conn.execute(
        "SELECT 1 FROM categories c JOIN category_groups g ON g.id = c.group_id WHERE g.role = 'normal'").fetchone()
    income_id = ledger.income_category(conn)
    income_group = conn.execute("SELECT group_id FROM categories WHERE id = ?", (income_id,)).fetchone()["group_id"]
    payments = {r[0] for r in conn.execute("SELECT id FROM categories WHERE debt_account_id IS NOT NULL")}
    for r in parsed.actual_rows:
        group_name, cat_name = r["group"], r["category"]
        if not cat_name or cat_name.lower() == "starting balances":
            continue
        category_id = income_id if r["income"] else ledger.find_category_by_name(conn, cat_name)
        if category_id in payments:
            category_id = None
        if category_id is None and not make and group_name.lower() == "income":
            category_id = income_id  # Actual's CSV once it only teaches: its income group is the app's Income
        if category_id is None:
            if not make or (group_name.casefold() in setup_file.RESERVED_GROUPS and group_name.lower() != "income"):
                skipped += 1
                continue
            if group_name.lower() == "income":
                group_id = income_group
            else:
                row = conn.execute("SELECT id FROM category_groups WHERE name = ? COLLATE NOCASE", (group_name,)).fetchone()
                group_id = row["id"] if row else conn.execute(
                    "INSERT INTO category_groups (name, sort) VALUES (?, (SELECT COALESCE(MAX(sort),0)+1 "
                    "FROM category_groups WHERE role != 'income'))", (group_name or "Imported",)).lastrowid
            sort = conn.execute("SELECT COALESCE(MAX(sort), 0) + 1 FROM categories WHERE group_id = ?",
                                (group_id,)).fetchone()[0]
            category_id = conn.execute("INSERT INTO categories (group_id, name, sort) VALUES (?, ?, ?)",
                                       (group_id, cat_name, sort)).lastrowid
            created.append(cat_name)
        account = r["account"].lower()
        desc = describe(r["description"], "", "credit_card" if "card" in account or "master" in account
                        or "visa" in account else "chequing")
        if desc.hint == "transfer":
            continue
        payee_id, _ = ledger.resolve_payee(conn, desc)
        # Each example once: one this file taught before (or an earlier export that had it) isn't added
        # again, which would double its weight in every suggestion. Identical rows in one file
        # (two $4.00 coffees on a day) are each an example.
        key = (payee_id, category_id, r["amount"], r["date"])
        seen[key] = seen.get(key, 0) + 1
        have = conn.execute("SELECT COUNT(*) FROM examples WHERE payee_id = ? AND category_id = ? AND amount = ? "
                            "AND date = ? AND source = ?", (*key, source)).fetchone()[0]
        if have >= seen[key]:
            already += 1
            continue
        conn.execute("INSERT INTO examples (payee_id, category_id, amount, date, source) VALUES (?, ?, ?, ?, ?)",
                     (*key, source))
        examples += 1
        if payee_id not in payees:
            payees.append(payee_id)
    return {"examples": examples, "already_learnt": already, "categories_created": created, "skipped": skipped,
            "payees": payees}


_PROVINCES = ("AB", "BC", "MB", "NB", "NL", "NS", "NT", "NU", "ON", "PE", "QC", "SK", "YT")


def _actual_description(notes):
    """The bank's text in Actual's Notes, or "" when they're the person's own (tags like "#gift", a note): only the
    text SimpleFIN puts there counts, "2%  SQ *CORNER BAKERY CALGARY AB Fast Food (Quick Service)" (a reward rate
    in front) or "SAMPLE CAFE CALGARY AB" (a province's code after the merchant and town). The rate in front and the
    aggregator's category after the province are dropped."""
    text = str(notes or "").strip()
    rated = re.match(r"^\d+(\.\d+)?%\s+", text)
    text = text[rated.end():] if rated else text
    tokens = text.split()
    if any(t.startswith("#") for t in tokens):
        return ""
    for i in range(len(tokens) - 1, 0, -1):
        before = " ".join(tokens[:i])
        if tokens[i] in _PROVINCES and before == before.upper():  # SimpleFIN's text is upper case ("Trip to ON …" isn't)
            return " ".join(tokens[:i + 1])
    return text if rated else ""
