# SPDX-License-Identifier: GPL-3.0-only
"""The plan in an old budgeting app's export, read by the app itself (issue #212, docs/adr/0010): YNAB's
`Plan.csv` and Actual Budget's `db.sqlite`. Each becomes a setup_file.Setup, the same shape an AI assistant's setup
file does, which service.py brings in the same way (`_bring_over`, then `_assign_brought_over` at Start budgeting).

Only the plan: category groups, categories, each month's Assigned, Spent and Available, and from Actual the
Budgeted its `#template` lines give and its notes. The transactions, which teach payees, are importer.py's.
Hidden categories, card payment categories, income and the old apps' own groups are left out. YNAB's export has no
targets: its categories come with no Budgeted (the AI assistant brings those).
"""

import csv
import io
import re
import sqlite3
from datetime import datetime

import setup_file
from util import months_between, to_cents

# YNAB's own groups, beside the ones the setup file refuses (setup_file.RESERVED_GROUPS).
SKIPPED_GROUPS = set(setup_file.RESERVED_GROUPS) | {"uncategorized"}
SKIPPED_CATEGORIES = set(setup_file.RESERVED_CATEGORIES)


class NotAPlan(ValueError):
    """The plan can't be read: its message says why."""


# ── YNAB ──

def ynab_plan(text):
    """YNAB's `… - Plan.csv`: a row per category per month (`Month` like `Dec 2026`, `Category Group/Category`,
    `Category Group`, `Category`, `Assigned` or older exports' `Budgeted`, `Activity`, `Available`), comma-separated,
    or tab-separated with `1.256,00 €` for a currency written with a decimal comma. Groups and categories keep the
    order of their first rows (the budget screen's). Raises NotAPlan."""
    text = text.lstrip("﻿")
    comma = "\t" in text.split("\n", 1)[0]
    reader = csv.reader(io.StringIO(text), delimiter="\t" if comma else ",")
    header = [h.strip().lower() for h in next(reader, [])]
    try:
        col = {name: header.index(name) for name in ("month", "category group", "category", "activity", "available")}
        col["assigned"] = header.index("assigned") if "assigned" in header else header.index("budgeted")
    except ValueError:
        raise NotAPlan("This YNAB plan is missing a column it should have.") from None
    groups, figures = {}, {}  # group → [categories]; (group, category) → {month: (assigned, spent, available)}
    for line in reader:
        if len(line) < len(header) or not any(cell.strip() for cell in line):
            continue
        group, name = _clean(line[col["category group"]]), _clean(line[col["category"]])
        if not group or not name or group.casefold() in SKIPPED_GROUPS or name.casefold() in SKIPPED_CATEGORIES:
            continue
        month = _ynab_month(line[col["month"]])
        try:
            row = tuple(ynab_money(line[col[k]], comma) for k in ("assigned", "activity", "available"))
        except ValueError as e:
            raise NotAPlan(f"This YNAB plan has an amount it can't read ({e}).") from None
        groups.setdefault(group, [])
        if name not in groups[group]:
            groups[group].append(name)
        figures.setdefault((group, name), {})[month] = row
    if not groups:
        raise NotAPlan("This YNAB plan has no categories.")
    months = sorted({m for f in figures.values() for m in f})
    return _setup("YNAB", months_between(months[0], months[-1]),
                  [(g, [(c, None, "", figures[g, c]) for c in cats]) for g, cats in groups.items()])


def _ynab_month(text):
    for fmt in ("%b %Y", "%B %Y", "%Y-%m", "%m/%Y"):
        try:
            return datetime.strptime(text.strip(), fmt).strftime("%Y-%m")
        except ValueError:
            continue
    raise NotAPlan(f"This YNAB plan has a month it can't read ({text.strip()!r}).")


def ynab_money(text, comma):
    """'$1,256.00' or '-$50.00' → cents; with `comma` (a tab-separated export) '1.256,00 €' → 125600. Empty is 0."""
    s = re.sub(r"[^\d,.\-()]", "", text or "")
    if not s:
        return 0
    negative = s.startswith("(") or s.startswith("-")
    s = s.strip("()-")
    s = s.replace(".", "").replace(",", ".") if comma else s.replace(",", "")
    if not re.fullmatch(r"\d+(\.\d+)?", s):
        raise ValueError(f"not an amount: {text!r}")
    cents = to_cents(s)
    return -cents if negative else cents


# ── Actual Budget ──
# Actual's own schema: when Actual changes it, this changes with it.

def actual_plan(conn):
    """Actual's budget (`db.sqlite`, opened read-only by importer.py): its groups and categories (deleted, hidden
    and income ones left out), each month's Assigned (`zero_budgets`), Spent (its transactions) and Available
    (carried in + Assigned + Spent; what it carries is last month's Available above zero, or below zero too when last
    month's row has `carryover = 1`). The months run from the first with a budget row or a transaction to the later of
    the last budget month (future months included) and the last month a kept category has a transaction: someone who
    stopped assigning but went on categorizing keeps that spending. Budgeted from the `#template` lines in its note; the note itself, template
    lines and all. A tracking budget (no `zero_budgets`, rows in `reflect_budgets`) gives only Budgeted, its most
    recent amount, with no months. None when it has no categories. Raises sqlite3.Error for a schema it doesn't
    know."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    groups = [g for g in conn.execute(
        "SELECT id, name FROM category_groups WHERE tombstone = 0 AND COALESCE(hidden, 0) = 0 "
        "AND COALESCE(is_income, 0) = 0 ORDER BY sort_order, id").fetchall() if _clean(g[1]).casefold() not in SKIPPED_GROUPS]
    cats = {}
    for gid, _ in groups:
        cats[gid] = conn.execute("SELECT id, name FROM categories WHERE cat_group = ? AND tombstone = 0 AND "
                                 "COALESCE(hidden, 0) = 0 AND COALESCE(is_income, 0) = 0 ORDER BY sort_order, id",
                                 (gid,)).fetchall()
    if not any(cats.values()):
        return None
    notes = dict(conn.execute("SELECT id, note FROM notes").fetchall()) if "notes" in tables else {}
    budgets = conn.execute("SELECT category, month, amount, COALESCE(carryover, 0) FROM zero_budgets").fetchall() \
        if "zero_budgets" in tables else []
    tracking = {}
    if not budgets and "reflect_budgets" in tables:
        for category, month, amount in conn.execute(
                "SELECT category, month, amount FROM reflect_budgets ORDER BY month"):
            tracking[category] = int(amount or 0)  # the most recent wins
    assigned, carry = {}, {}
    for category, month, amount, carryover in budgets:
        key = (category, _actual_month(month))
        assigned[key] = int(amount or 0)
        carry[key] = bool(carryover)
    spent = {}
    for category, month, total in conn.execute(
            "SELECT COALESCE(cm.transferId, t.category), t.date / 100, SUM(t.amount) FROM transactions t "
            "JOIN accounts a ON a.id = t.acct LEFT JOIN category_mapping cm ON cm.id = t.category "
            "WHERE t.tombstone = 0 AND t.isParent = 0 AND a.offbudget = 0 AND t.category IS NOT NULL "
            "GROUP BY 1, 2"):
        key = (category, _actual_month(month))
        spent[key] = spent.get(key, 0) + int(total or 0)
    if budgets:
        kept = {cid for rows in cats.values() for cid, _ in rows}
        budget_months = [m for _, m in assigned]
        spent_months = [m for c, m in spent if c in kept]
        months = months_between(min(budget_months + spent_months), max(budget_months + spent_months))
    else:
        months = []
    out = []
    for gid, gname in groups:
        rows = []
        for cid, cname in cats[gid]:
            if _clean(cname).casefold() in SKIPPED_CATEGORIES:
                continue
            note = notes.get(cid) or ""
            budgeted = tracking.get(cid) if tracking else _template_budget(note)
            figures, available, carry_below = {}, 0, False
            for month in months:
                a, s = assigned.get((cid, month), 0), spent.get((cid, month), 0)
                carried = available if available > 0 or carry_below else 0
                available = carried + a + s
                carry_below = carry.get((cid, month), False)
                if a or s or available:
                    figures[month] = (a, s, available)
            rows.append((cname, budgeted, note, figures))
        if rows:
            out.append((gname, rows))
    return _setup("Actual Budget", months, out)


def _actual_month(value):
    """Actual's months and days as numbers (202612, 20261215 // 100) → '2026-12'."""
    text = str(int(value))
    return f"{text[:4]}-{text[4:6]}"


_TEMPLATE = re.compile(r"^\s*#template(?:-\d+)?\s+(?:up to\s+)?\$?(\d+(?:\.\d{1,2})?)"
                       r"(?:\s+repeat every (?:(\d+) )?(weeks?|years?)(?:\s+starting \d{4}-\d{2}-\d{2})?)?\s*$", re.I)


def _template_budget(note):
    """A monthly Budgeted from Actual's `#template` lines (a priority, `#template-2`, allowed): `#template 400` and
    `#template up to 150` are monthly; `repeat every week` (`starting 2026-01-05` allowed) is × 52 ÷ 12, `every N weeks`
    × 52 ÷ 12N, `every year` ÷ 12 and `every N years` ÷ 12N, rounded to the cent. Several plain ones add up.
    None when there's none, or any is another kind (a date, a percentage, a schedule...: those stay in the note)."""
    lines = [line for line in note.splitlines() if line.strip().lower().startswith("#template")]
    if not lines:
        return None
    total = 0
    for line in lines:
        m = _TEMPLATE.match(line)
        if not m:
            return None
        cents, every, unit = to_cents(m.group(1)), int(m.group(2) or 1), (m.group(3) or "").lower()
        if every < 1:
            return None
        if unit.startswith("week"):
            cents = round(cents * 52 / (12 * every))
        elif unit.startswith("year"):
            cents = round(cents / (12 * every))
        total += cents
    return total


# ── into a Setup ──

def _setup(source, months, groups):
    """A setup_file.Setup from [(group, [(category, budgeted, note, {month: figures})])]: names cleaned and cut to
    what the app holds, a category name another group has already numbered ("Misc 2": the app has one of each),
    notes cut to what a note holds."""
    taken, groups_taken, out = set(), set(), []
    for gname, rows in groups:
        cats = []
        for name, budgeted, note, figures in rows:
            name = _free(_clean(name)[:setup_file.NAME_LENGTH], taken)
            cats.append(setup_file.Category(name, budgeted, (note or "")[:setup_file.NOTE_LENGTH], dict(figures)))
        if cats:
            out.append(setup_file.Group(_free(_clean(gname)[:setup_file.NAME_LENGTH] or "Categories", groups_taken), cats))
    return setup_file.Setup(source, months, out)


def _clean(name):
    return " ".join(str(name or "").split())


def _free(name, taken):
    candidate, n = name, 1
    while candidate.casefold() in taken:
        n += 1
        candidate = f"{name[:setup_file.NAME_LENGTH - len(str(n)) - 1]} {n}"
    taken.add(candidate.casefold())
    return candidate
