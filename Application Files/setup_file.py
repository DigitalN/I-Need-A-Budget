# SPDX-License-Identifier: GPL-3.0-only
"""The setup file: what an AI assistant writes in Set up with AI to bring a budget over from
YNAB, Actual Budget or another app (issue #212, ADR 0010). Pure: no database, no files.

`read(text)` returns (Setup, []) for a file that keeps every rule, or (None, [problems]) with
every problem at once, each naming where it is (`Groceries, 2026-12: "spent" isn't whole cents`),
in words the assistant can act on: the person pastes them back into its chat. The rules are the
ones the shipped instructions give it (`Instructions for your AI assistant.md`, its last section,
The setup file); a test puts that file's example through `read`. A change to the format raises
VERSION, and a file with a higher one is refused as made for a newer version.

What the app then does with a Setup is service.py's (`_bring_over`, and finish_onboarding).
"""

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path

from util import MAX_CENTS, add_months

FORMAT = "I Need A Budget setup"
VERSION = 1
FILE_NAME = "Setup for I Need A Budget.json"
FOLDER_NAME = "Set up with AI"
INSTRUCTIONS_NAME = "Instructions for your AI assistant.md"

NAME_LENGTH = 80      # as service._clean_name
NOTE_LENGTH = 5000    # as service.set_category_note
FROM_LENGTH = 40      # `from` is said in a toast: "…from YNAB"

TOP_FIELDS = ("format", "version", "from", "months", "groups")
GROUP_FIELDS = ("name", "categories")
CATEGORY_FIELDS = ("name", "budgeted", "note", "months")
MONTH_FIELDS = ("assigned", "spent", "available")

# Names the app keeps for itself (or the old apps' own, which aren't category groups): refused, saying why.
_CARDS = "the app makes a payment category for each card from the card's bank file"
RESERVED_GROUPS = {
    "income": "the app has its own Income",
    "debt payments": _CARDS,
    "credit card payments": _CARDS,
    "hidden categories": "hidden categories aren't brought over",
    "internal master category": "it's YNAB's own, not a category group",
    "inflow": "it's YNAB's own: the app works out Ready to assign itself",
}
_READY = "the app works out Ready to assign itself"
RESERVED_CATEGORIES = {
    "income": "the app has its own Income",
    "ready to assign": _READY,
    "inflow: ready to assign": _READY,
    "starting balances": "it's Actual's income category, and the app has its own Income",
}
# A category of this name becomes the app's own (meta interest_category_id): a fee's import doesn't make a second.
INTEREST = "interest & fees"


@dataclass
class Category:
    name: str
    budgeted: int = None   # cents a month, or None
    note: str = ""
    months: dict = field(default_factory=dict)  # 'YYYY-MM' → (assigned, spent, available) in cents

    @property
    def interest(self):
        return self.name.casefold() == INTEREST


@dataclass
class Group:
    name: str
    categories: list


@dataclass
class Setup:
    source: str    # `from`: "YNAB"
    months: list   # 'YYYY-MM', oldest first, one after another
    groups: list

    @property
    def categories(self):
        return [c for g in self.groups for c in g.categories]


NEWER = '"version" must be 1.'  # a newer version's file: said to the assistant, whose list it is to fix


class NotWritten(Exception):
    """The file isn't JSON (yet): it may still be being written. Its message is the problem to show once it's
    the same at the next look."""


def read(text):
    """(Setup, []) or (None, [every problem]). `text` is the file's contents (str or UTF-8 bytes). Raises NotWritten
    when it isn't JSON: whoever reads it waits a look before showing that (service.look_for_setup_file)."""
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise NotWritten("The file isn't UTF-8 text: write it again in UTF-8.") from None
    try:
        data = json.loads(text.lstrip("\ufeff"), parse_constant=_no_constant)
    except (ValueError, RecursionError) as e:
        where = f" (line {e.lineno}, column {e.colno})" if isinstance(e, json.JSONDecodeError) else ""
        raise NotWritten(f"The file isn't whole JSON yet{where}. Write the whole file again.") from None
    if not isinstance(data, dict):
        return None, ["The file must be one JSON object, starting with {\"format\": \"I Need A Budget setup\"."]
    problems = []
    version = data.get("version")
    if _whole(version) and version > VERSION:
        return None, [NEWER]
    if data.get("format") != FORMAT:
        problems.append(f'"format" must be "{FORMAT}".')
    if not (_whole(version) and version == VERSION):
        problems.append(f'"version" must be {VERSION}.')
    problems += _unknown(data, TOP_FIELDS, "", "the setup file has only " + _listed(TOP_FIELDS))
    source = data.get("from")
    if not isinstance(source, str) or not " ".join(source.split()):
        problems.append('"from" must be the old app\'s name, like "YNAB" or "Actual Budget".')
        source = ""
    else:
        source = " ".join(source.split())
        if len(source) > FROM_LENGTH:
            problems.append(f'"from" must be the old app\'s name, at most {FROM_LENGTH} characters.')
    months = _months(data.get("months"), problems)
    groups = _groups(data.get("groups"), set(months or ()), problems)
    if problems:
        return None, problems
    return Setup(source, months, groups), []


def _no_constant(name):
    raise ValueError(f"{name} isn't a number JSON allows")


def _months(value, problems):
    if value is None:
        problems.append('"months" is missing: list the months you have figures for, like ["2026-11", "2026-12"], '
                        'or [] for none.')
        return []
    if not isinstance(value, list):
        problems.append('"months" must be a list of months, like ["2026-11", "2026-12"], or [] for none.')
        return []
    good = True
    for m in value:
        if not _is_month(m):
            problems.append(f'"months": {json.dumps(m, ensure_ascii=False)} isn\'t a month written "YYYY-MM".')
            good = False
    if not good:
        return []
    if len(set(value)) != len(value):
        problems.append('"months" lists a month more than once.')
    elif any(b != add_months(a, 1) for a, b in zip(value, value[1:])):
        problems.append('"months" must go from oldest to newest, one month after another with no gap.')
    return list(value)


def _groups(value, months, problems):
    if not isinstance(value, list) or not value:
        problems.append('"groups" must be a list of category groups, each with its categories.')
        return []
    groups, group_names, category_names = [], {}, {}
    for gi, g in enumerate(value, start=1):
        where = f"Category group {gi}"
        if not isinstance(g, dict):
            problems.append(f"{where} must be an object with a name and its categories.")
            continue
        name = _name(g.get("name"), where, problems)
        if name:
            where = f"Category group {name}"
            why = RESERVED_GROUPS.get(name.casefold())
            if why:
                problems.append(f'Leave out the category group "{name}": {why}.')
            elif name.casefold() in group_names:
                problems.append(f'Two category groups are called "{name}": give each category group its own name, '
                                f'whatever the capitalization.')
            group_names[name.casefold()] = True
        problems += _unknown(g, GROUP_FIELDS, f"{where}: ", "a category group has only " + _listed(GROUP_FIELDS))
        cats = g.get("categories")
        if not isinstance(cats, list) or not cats:
            problems.append(f"{where} has no categories: every category group needs at least one.")
            cats = []
        out = []
        for ci, cat in enumerate(cats, start=1):
            c = _category(cat, f"{where}, category {ci}", months, category_names, problems)
            if c:
                out.append(c)
        groups.append(Group(name or "", out))
    return groups


def _category(value, where, months, names, problems):
    if not isinstance(value, dict):
        problems.append(f"{where} must be an object with a name, budgeted, note and months.")
        return None
    name = _name(value.get("name"), where, problems)
    if name:
        where = name
        why = RESERVED_CATEGORIES.get(name.casefold())
        if why:
            problems.append(f'Leave out the category "{name}": {why}.')
        elif name.casefold() in names:
            problems.append(f'Two categories are called "{name}": give each category its own name, '
                            f'whatever the capitalization.')
        names[name.casefold()] = True
    problems += _unknown(value, CATEGORY_FIELDS, f"{where}: ", "a category has only " + _listed(CATEGORY_FIELDS))
    budgeted = value.get("budgeted")
    if budgeted is not None:
        if not _cents(budgeted):
            problems.append(f'{where}: "budgeted" isn\'t whole cents: write $85.00 as 8500, or null for none.')
            budgeted = None
        elif budgeted < 0:
            problems.append(f'{where}: "budgeted" is below zero: it\'s the monthly plan, zero or more, or null.')
        else:
            budgeted = int(budgeted)
    note = value.get("note", "")
    if note is None:
        note = ""
    if not isinstance(note, str):
        problems.append(f'{where}: "note" must be text, or "".')
        note = ""
    elif len(note) > NOTE_LENGTH:
        problems.append(f'{where}: "note" is longer than {NOTE_LENGTH:,} characters.')
    figures = {}
    given = value.get("months", {})
    if not isinstance(given, dict):
        problems.append(f'{where}: "months" must be an object keyed by month, like '
                        f'{{"2026-12": {{"assigned": 0, "spent": 0, "available": 0}}}}.')
        given = {}
    for month, entry in given.items():
        if month not in months:
            problems.append(f'{where}: "months" has {json.dumps(month, ensure_ascii=False)}, which isn\'t in the '
                            f'top-level "months".')
            continue
        at = f"{where}, {month}"
        if not isinstance(entry, dict):
            problems.append(f'{at}: must be an object with "assigned", "spent" and "available".')
            continue
        problems += _unknown(entry, MONTH_FIELDS, f"{at}: ", "a month has only " + _listed(MONTH_FIELDS))
        row = []
        for key in MONTH_FIELDS:
            amount = entry.get(key)
            if key not in entry:
                problems.append(f'{at}: "{key}" is missing.')
            elif not _cents(amount):
                problems.append(f'{at}: "{key}" isn\'t whole cents: write -$50.00 as -5000.')
            else:
                row.append(int(amount))
        if len(row) == 3:
            figures[month] = tuple(row)
    return Category(name or "", budgeted, note, figures) if name else None


def _name(value, where, problems):
    if not isinstance(value, str):
        problems.append(f'{where} has no "name".')
        return None
    name = " ".join(value.split())
    if not name:
        problems.append(f'{where} has an empty "name".')
        return None
    if len(name) > NAME_LENGTH:
        problems.append(f'{where}: the name "{name[:30]}…" is longer than {NAME_LENGTH} characters.')
        return None
    return name


def _unknown(obj, known, where, has):
    return [f'{where}Leave out "{key}": {has}.' if where else f'Leave out "{key}": {has}.'
            for key in obj if key not in known]


def _listed(names):
    return ", ".join(names[:-1]) + " and " + names[-1]


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _cents(value):
    """Whole cents within what the app holds: 8500, or 8500.0 (JSON's numbers), never 85.5 or true."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not (math.isfinite(value) and value.is_integer()):
        return False
    return abs(value) <= MAX_CENTS


def _is_month(value):
    return isinstance(value, str) and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value) is not None


# ── what the app says about it ──

def brought_over(setup):
    """The toast: "Brought over 5 category groups, 16 categories and 3 months of amounts from YNAB"."""
    groups, cats, months = len(setup.groups), len(setup.categories), len(setup.months)
    parts = [_count(groups, "category group"), _count(cats, "category", "categories")]
    if months:
        parts.append(f"{_count(months, 'month')} of amounts")
    return f"Brought over {', '.join(parts[:-1])} and {parts[-1]} from {setup.source}"


def for_the_assistant(problems):
    """What Copy for your assistant puts on the clipboard."""
    return ("I Need A Budget couldn't use the setup file. Fix these, then write the file again:\n"
            + "\n".join(f"- {p}" for p in problems))


def instructions(template, folder, today):
    """The shipped instructions with {{FOLDER}} (the folder's full path) and {{TODAY}} filled in."""
    return template.replace("{{FOLDER}}", str(folder)).replace("{{TODAY}}", str(today))


def prompt(folder):
    """What the person pastes into their assistant."""
    return (f'Read "{Path(folder) / INSTRUCTIONS_NAME}" and follow it. '
            f"Read and write only inside the {FOLDER_NAME} folder.")


def _count(n, one, many=None):
    return f"{n} {one if n == 1 else many or one + 's'}"
