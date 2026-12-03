# SPDX-License-Identifier: GPL-3.0-only
"""The plan in YNAB's and Actual Budget's exports, read by the app itself (issue #212), and the one rule that keeps
the two ways of bringing a budget over from doubling up. Made-up data only; SQLite files are built here."""

import json
import sqlite3
import zipfile

import pytest

import old_budgets
import setup_file
from helpers import call, finish_setup, write

PLAN_HEADER = '"Month","Category Group/Category","Category Group","Category","Assigned","Activity","Available"'


def plan(rows, header=PLAN_HEADER, comma=False):
    """rows: (month, group, category, assigned, activity, available), amounts as YNAB writes them."""
    if comma:
        header = header.replace(",", "\t")
    sep = "\t" if comma else ","
    return "﻿" + header + "\n" + "\n".join(
        sep.join(f'"{c}"' for c in (m, f"{g}: {n}", g, n, a, s, v)) for m, g, n, a, s, v in rows) + "\n"


ROWS = [
    ("Nov 2026", "Inflow", "Ready to Assign", "$0.00", "$3,000.00", "$0.00"),
    ("Nov 2026", "Bills", "Rent", "$1,500.00", "-$1,500.00", "$0.00"),
    ("Nov 2026", "Everyday", "Groceries", "$600.00", "-$520.00", "$150.00"),
    ("Nov 2026", "Credit Card Payments", "Sample Visa", "$0.00", "$45.00", "$45.00"),
    ("Nov 2026", "Hidden Categories", "Old Gym", "$0.00", "$0.00", "$0.00"),
    ("Nov 2026", "Internal Master Category", "Uncategorized", "$0.00", "$0.00", "$0.00"),
    ("Dec 2026", "Bills", "Rent", "$1500.00", "$0.00", "$1,500.00"),
    ("Dec 2026", "Everyday", "Groceries", "$600.00", "-$180.00", "$570.00"),
    ("Dec 2026", "Everyday", "Fun", "$50.00", "$0.00", "$50.00"),
    ("Jan 2027", "Bills", "Rent", "$1,500.00", "$0.00", "$3,000.00"),
]


# ── YNAB's Plan.csv ──

def test_ynabs_plan_keeps_its_order_months_and_figures():
    setup = old_budgets.ynab_plan(plan(ROWS))
    assert setup.source == "YNAB" and setup.months == ["2026-11", "2026-12", "2027-01"]
    assert [(g.name, [c.name for c in g.categories]) for g in setup.groups] == [
        ("Bills", ["Rent"]), ("Everyday", ["Groceries", "Fun"])]
    rent, groceries, fun = setup.categories
    assert rent.months == {"2026-11": (150000, -150000, 0), "2026-12": (150000, 0, 150000),
                           "2027-01": (150000, 0, 300000)}  # future months too
    assert groceries.months["2026-12"] == (60000, -18000, 57000) and "2026-11" not in fun.months
    assert all(c.budgeted is None and c.note == "" for c in setup.categories)  # no targets, no notes


def test_ynabs_plan_with_a_decimal_comma_and_an_older_header():
    rows = [("Dec 2026", "Everyday", "Groceries", "1.256,00 €", "-180,50 €", "1.075,50 €")]
    setup = old_budgets.ynab_plan(plan(rows, PLAN_HEADER.replace("Assigned", "Budgeted"), comma=True))
    assert setup.categories[0].months == {"2026-12": (125600, -18050, 107550)}


def test_ynabs_plan_skips_its_own_groups_and_numbers_a_name_two_groups_share():
    rows = [("Dec 2026", "Bills", "Misc", "$1.00", "$0.00", "$1.00"),
            ("Dec 2026", "Fun", "Misc", "$2.00", "$0.00", "$2.00"),
            ("Dec 2026", "Uncategorized", "Uncategorized", "$0.00", "$0.00", "$0.00")]
    setup = old_budgets.ynab_plan(plan(rows))
    assert [c.name for c in setup.categories] == ["Misc", "Misc 2"]
    assert setup_file.read(json.dumps(as_file(setup)))[1] == []  # it keeps every rule a setup file does


def test_a_plan_with_no_categories_or_a_month_it_cant_read_is_refused():
    with pytest.raises(old_budgets.NotAPlan):
        old_budgets.ynab_plan(plan([("Dec 2026", "Inflow", "Ready to Assign", "$0.00", "$1.00", "$0.00")]))
    with pytest.raises(old_budgets.NotAPlan):
        old_budgets.ynab_plan(plan([("Someday", "Bills", "Rent", "$0.00", "$0.00", "$0.00")]))


def as_file(setup):
    """A Setup written out as a setup file."""
    return {"format": setup_file.FORMAT, "version": 1, "from": setup.source, "months": setup.months,
            "groups": [{"name": g.name, "categories": [
                {"name": c.name, "budgeted": c.budgeted, "note": c.note,
                 "months": {m: dict(zip(setup_file.MONTH_FIELDS, v)) for m, v in c.months.items()}}
                for c in g.categories]} for g in setup.groups]}


# ── Actual's db.sqlite ──

ACTUAL_SCHEMA = """
CREATE TABLE accounts (id TEXT PRIMARY KEY, name TEXT, offbudget INTEGER, closed INTEGER, tombstone INTEGER);
CREATE TABLE category_groups (id TEXT PRIMARY KEY, name TEXT, is_income INTEGER, sort_order REAL, hidden INTEGER,
                              tombstone INTEGER);
CREATE TABLE categories (id TEXT PRIMARY KEY, name TEXT, is_income INTEGER, cat_group TEXT, sort_order REAL,
                         hidden INTEGER, tombstone INTEGER, goal_def TEXT);
CREATE TABLE category_mapping (id TEXT PRIMARY KEY, transferId TEXT);
CREATE TABLE payees (id TEXT PRIMARY KEY, name TEXT, category TEXT, tombstone INTEGER, transfer_acct TEXT);
CREATE TABLE payee_mapping (id TEXT PRIMARY KEY, targetId TEXT);
CREATE TABLE transactions (id TEXT PRIMARY KEY, isParent INTEGER, isChild INTEGER, acct TEXT, category TEXT,
                           amount INTEGER, description TEXT, notes TEXT, date INTEGER, financial_id TEXT,
                           imported_description TEXT, starting_balance_flag INTEGER, tombstone INTEGER,
                           parent_id TEXT, cleared INTEGER);
CREATE TABLE zero_budgets (id TEXT PRIMARY KEY, month INTEGER, category TEXT, amount INTEGER, carryover INTEGER,
                           goal INTEGER, long_goal INTEGER);
CREATE TABLE reflect_budgets (id TEXT PRIMARY KEY, month INTEGER, category TEXT, amount INTEGER, carryover INTEGER,
                              goal INTEGER, long_goal INTEGER);
CREATE TABLE notes (id TEXT PRIMARY KEY, note TEXT);
INSERT INTO accounts VALUES ('chq', 'Sample Chequing', 0, 0, 0), ('inv', 'Sample Investments', 1, 0, 0);
INSERT INTO category_groups VALUES ('g2', 'Everyday', 0, 2, 0, 0), ('g1', 'Bills', 0, 1, 0, 0),
                                   ('gh', 'Old Stuff', 0, 3, 1, 0), ('g9', 'Income', 1, 9, 0, 0);
INSERT INTO categories VALUES ('rent', 'Rent', 0, 'g1', 1, 0, 0, NULL), ('food', 'Groceries', 0, 'g2', 1, 0, 0, NULL),
  ('fun', 'Fun', 0, 'g2', 2, 0, 0, NULL), ('gone', 'Deleted', 0, 'g2', 3, 0, 1, NULL),
  ('hid', 'Hidden', 0, 'g2', 4, 1, 0, NULL), ('old', 'Old Gym', 0, 'gh', 1, 0, 0, NULL),
  ('pay', 'Paycheque', 1, 'g9', 1, 0, 0, NULL), ('wkly', 'Coffee', 0, 'g2', 5, 0, 0, NULL),
  ('yrly', 'Insurance', 0, 'g1', 2, 0, 0, NULL);
INSERT INTO category_mapping VALUES ('food2', 'food');
INSERT INTO notes VALUES ('rent', 'Due on the 1st
#template 1500'), ('fun', '#template up to 50'), ('wkly', '#template 12 repeat every week'),
  ('yrly', '#template 600 repeat every year'), ('food', '#template 600 by 2027-06');
"""


def actual_db(path, budgets=(), spending=(), tracking=()):
    """budgets: (category, YYYYMM, cents, carryover); spending: (category, YYYYMMDD, cents)."""
    conn = sqlite3.connect(path)
    conn.executescript(ACTUAL_SCHEMA)
    for i, (cat, month, cents, carry) in enumerate(budgets):
        conn.execute("INSERT INTO zero_budgets VALUES (?, ?, ?, ?, ?, NULL, NULL)", (f"b{i}", month, cat, cents, carry))
    for i, (cat, month, cents) in enumerate(tracking):
        conn.execute("INSERT INTO reflect_budgets VALUES (?, ?, ?, ?, 0, NULL, NULL)", (f"r{i}", month, cat, cents))
    for i, (cat, day, cents) in enumerate(spending):
        conn.execute("INSERT INTO transactions VALUES (?, 0, 0, 'chq', ?, ?, NULL, NULL, ?, NULL, NULL, 0, 0, NULL, 1)",
                     (f"t{i}", cat, cents, day))
    conn.commit()
    return conn


def test_actuals_groups_and_categories_leave_out_deleted_hidden_and_income(tmp_path):
    setup = old_budgets.actual_plan(actual_db(tmp_path / "db.sqlite"))
    assert setup.source == "Actual Budget"
    assert [(g.name, [c.name for c in g.categories]) for g in setup.groups] == [
        ("Bills", ["Rent", "Insurance"]), ("Everyday", ["Groceries", "Fun", "Coffee"])]
    assert setup.months == []


def test_actuals_templates_give_budgeted_and_its_note_comes_along(tmp_path):
    cats = {c.name: c for c in old_budgets.actual_plan(actual_db(tmp_path / "db.sqlite")).categories}
    assert (cats["Rent"].budgeted, cats["Rent"].note) == (150000, "Due on the 1st\n#template 1500")
    assert cats["Fun"].budgeted == 5000
    assert cats["Coffee"].budgeted == 5200       # $12 × 52 ÷ 12
    assert cats["Insurance"].budgeted == 5000    # $600 ÷ 12
    assert cats["Groceries"].budgeted is None and cats["Groceries"].note == "#template 600 by 2027-06"


def test_actuals_assigned_spent_and_available_with_carryover(tmp_path):
    conn = actual_db(tmp_path / "db.sqlite", budgets=[
        ("food", 202611, 60000, 0), ("food", 202612, 60000, 0), ("food", 202701, 60000, 0),
        ("fun", 202611, 5000, 1), ("fun", 202612, 5000, 0), ("rent", 202612, 150000, 0)],
        spending=[("food", 20261105, -52000), ("food2", 20261210, -18000), ("fun", 20261101, -8000),
                  ("fun", 20261202, -1000), ("rent", 20261001, -100)])
    setup = old_budgets.actual_plan(conn)
    assert setup.months == ["2026-10", "2026-11", "2026-12", "2027-01"]  # from the first transaction to the last budget
    cats = {c.name: c for c in setup.categories}
    assert cats["Groceries"].months == {"2026-11": (60000, -52000, 8000), "2026-12": (60000, -18000, 50000),
                                        "2027-01": (60000, 0, 110000)}  # a merged category's spending counts
    # Fun overspent in November with carryover on: December starts at −$30.00.
    assert cats["Fun"].months == {"2026-11": (5000, -8000, -3000), "2026-12": (5000, -1000, 1000),
                                  "2027-01": (0, 0, 1000)}
    # Rent overspent in October without carryover: November starts at zero.
    assert cats["Rent"].months == {"2026-10": (0, -100, -100), "2026-12": (150000, 0, 150000),
                                   "2027-01": (0, 0, 150000)}


def test_actuals_tracking_budget_gives_budgeted_only(tmp_path):
    conn = actual_db(tmp_path / "db.sqlite", tracking=[("food", 202611, 50000), ("food", 202612, 55000)])
    setup = old_budgets.actual_plan(conn)
    assert setup.months == [] and {c.name: c.budgeted for c in setup.categories}["Groceries"] == 55000


# ── in the app, and the one rule ──

def actual_zip(folder, **db):
    path = folder / "2026-12-16-Sample Budget.zip"
    actual_db(folder / "db.sqlite", **db).close()
    with zipfile.ZipFile(path, "w") as z:
        z.write(folder / "db.sqlite", "db.sqlite")
        z.writestr("metadata.json", "{}")
    (folder / "db.sqlite").unlink()
    return path


def tree(app):
    return [(g["name"], [c["name"] for c in g["categories"]]) for g in call(app, "categories")]


def assigned(app):
    with app.db.read() as c:
        names = dict(c.execute("SELECT id, name FROM categories").fetchall())
        return {(names[r["category_id"]], r["month"]): r["assigned"] for r in c.execute("SELECT * FROM budget")}


def test_actuals_export_brings_its_plan_and_start_budgeting_assigns_it(app):
    path = actual_zip(app.test_downloads, budgets=[("food", 202611, 60000, 0), ("food", 202612, 60000, 0)],
                      spending=[("food", 20261105, -52000), ("food", 20261210, -18000)])
    out = call(app, "import_files", [str(path)])
    assert out["learnt"]["brought"] == ("Brought over 2 category groups, 5 categories and 2 months of amounts "
                                        "from Actual Budget")
    step = call(app, "undo_step")
    assert step["label"] == "Bring over from Actual Budget" and step["big"]
    assert step["undoes"].startswith("The categories brought over from Actual Budget are deleted.")
    assert {c["name"]: c["monthly_budget"] for g in call(app, "categories") for c in g["categories"]}["Rent"] == 150000
    finish_setup(app, "2026-12")
    assert assigned(app) == {("Groceries", "2026-12"): 60000 + 8000}  # what it carried in, plus December's


def ynab_zip(folder, rows=ROWS):
    path = folder / "YNAB Export - Sample Plan as of 2026-12-16 1015.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("YNAB Export - Sample Plan as of 2026-12-16 1015 - Plan.csv", plan(rows))
        z.writestr("YNAB Export - Sample Plan as of 2026-12-16 1015 - Register.csv",
                   '"Account","Flag","Date","Payee","Category Group/Category","Category Group","Category","Memo",'
                   '"Outflow","Inflow","Cleared"\n"Sample Chequing","","12/15/2026","Sample Grocer",'
                   '"Everyday: Groceries","Everyday","Groceries","","$85.20","$0.00","Cleared"\n')
    return path


def test_the_same_export_twice_brings_nothing_twice(app):
    path = ynab_zip(app.test_downloads)
    assert call(app, "import_files", [str(path)])["learnt"]["brought"]
    again = call(app, "import_files", replace=False, paths=[str(path)])["learnt"]
    assert again["brought"] is None and again["examples"] == 0
    assert tree(app) == [("Bills", ["Rent"]), ("Everyday", ["Groceries", "Fun"]), ("Income", ["Income"])]


def test_an_export_after_a_setup_file_only_teaches(app, tmp_path_factory):
    app.folder.move_to(tmp_path_factory.mktemp("sync") / "I Need A Budget")
    app.hooks["trash"] = lambda path: None
    call(app, "setup_with_ai")
    from test_setup_with_ai import good, write_setup
    write_setup(app, good())
    assert call(app, "look_for_setup_file")["state"] == "taken"
    out = call(app, "import_files", replace=False, paths=[str(ynab_zip(app.test_downloads))])
    assert out["learnt"]["brought"] is None
    assert tree(app) == [("Bills", ["Rent"]), ("Everyday", ["Groceries", "Vacation"]), ("Income", ["Income"])]
    assert out["learnt"]["examples"] == 1  # Groceries is there: its payee is learnt


def test_after_setup_an_export_only_teaches(app):
    finish_setup(app, "2026-12")
    out = call(app, "import_files", [str(ynab_zip(app.test_downloads))])
    assert out["learnt"]["brought"] is None and "Rent" not in {n for _, cats in tree(app) for n in cats}


def test_once_an_export_brought_categories_a_setup_file_is_ignored_and_the_question_isnt_asked(app, tmp_path_factory):
    app.folder.move_to(tmp_path_factory.mktemp("sync") / "I Need A Budget")
    call(app, "import_files", [str(write(app.test_downloads, "All Accounts.csv",
                                         '"Account","Flag","Date","Payee","Category Group/Category","Category Group",'
                                         '"Category","Memo","Outflow","Inflow","Cleared"\n"Sample Chequing","",'
                                         '"12/15/2026","Sample Grocer","Everyday: Groceries","Everyday","Groceries",'
                                         '"","$85.20","$0.00","Cleared"\n'))])
    assert call(app, "look_for_setup_file")["brought_over"] is True  # made from its transactions: no plan in it


def test_an_exports_names_the_app_keeps_are_stepped_around(app):
    import ledger
    with app.db.write() as c:
        account = c.execute("INSERT INTO accounts (name, kind) VALUES ('Sample Visa', 'credit_card')").lastrowid
        ledger.ensure_payment_envelope(c, account)
    rows = ROWS + [("Dec 2026", "Debt Payments", "Sample Visa payment", "$0.00", "$0.00", "$0.00"),
                   ("Dec 2026", "Everyday", "sample visa payment", "$1.00", "$0.00", "$1.00")]
    call(app, "import_files", [str(ynab_zip(app.test_downloads, rows))])
    names = [n for _, cats in tree(app) for n in cats]
    assert names.count("Sample Visa payment") == 1 and "sample visa payment" not in names


def test_actuals_months_run_to_the_last_spending_after_the_last_budget_month(tmp_path):
    """Someone who stopped assigning but went on categorizing keeps that spending (the review of 8ff19ec)."""
    conn = actual_db(tmp_path / "db.sqlite", budgets=[("food", 202610, 60000, 0)],
                     spending=[("food", 20261105, -20000), ("food", 20261203, -50000), ("hid", 20270105, -100)])
    setup = old_budgets.actual_plan(conn)
    assert setup.months == ["2026-10", "2026-11", "2026-12"]  # a hidden category's spending doesn't stretch them
    assert {c.name: c for c in setup.categories}["Groceries"].months == {
        "2026-10": (60000, 0, 60000), "2026-11": (0, -20000, 40000), "2026-12": (0, -50000, -10000)}


@pytest.mark.parametrize("note, budgeted", [
    ("#template-2 400", 40000),
    ("#template 10 repeat every week starting 2026-01-05", 4333),
    ("#template 20 repeat every 2 weeks", 4333),
    ("#template 1200 repeat every 2 years", 5000),
    ("#template 600 repeat every year", 5000),
    ("#template 10 repeat every week starting someday", None),
    ("#template 50% of Income", None),
])
def test_actuals_templates_as_people_write_them(note, budgeted):
    assert old_budgets._template_budget(note) == budgeted


def test_nothing_learnt_is_not_said(app):
    rows = ROWS
    path = app.test_downloads / "YNAB Export - Sample Plan as of 2026-12-16 1015.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("YNAB Export - Sample Plan as of 2026-12-16 1015 - Plan.csv", plan(rows))
        z.writestr("YNAB Export - Sample Plan as of 2026-12-16 1015 - Register.csv",
                   '"Account","Flag","Date","Payee","Category Group/Category","Category Group","Category","Memo",'
                   '"Outflow","Inflow","Cleared"\n"Sample Chequing","","12/01/2026","Starting Balance",'
                   '"Inflow: Ready to Assign","Inflow","Ready to Assign","","$0.00","$500.00","Cleared"\n')
    out = call(app, "import_files", [str(path)])
    assert out["learnt"]["examples"] == 0
    assert call(app, "undo_step")["undoes"] == "The categories brought over from YNAB are deleted."


# ── Start over (1. Files' Back once something has come over) ──

def test_start_over_after_an_export_removes_what_came_over_as_one_undo_step(app):
    import ledger
    with app.db.write() as c:
        own = ledger.interest_category(c)
    rows = ROWS + [("Dec 2026", "Bills", "Interest & Fees", "$5.00", "$0.00", "$5.00")]
    call(app, "import_files", [str(ynab_zip(app.test_downloads, rows))])
    gid = next(g["id"] for g in call(app, "categories") if g["name"] == "Everyday")
    call(app, "add_category", gid, "Added Since")
    assert app.db.get_meta("brought_over")
    out = app.dispatch("start_over", [])
    assert out["ok"] and out["step"]
    assert tree(app) == [("Debt Payments", ["Interest & Fees"]), ("Income", ["Income"])]  # the app's own stays
    with app.db.read() as c:
        assert ledger.interest_category(c) == own
        assert c.execute("SELECT COUNT(*) FROM examples").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM budget").fetchone()[0] == 0
    assert app.db.get_meta("brought_over") is None
    assert call(app, "scan_downloads")["brought_over"] is False
    step = call(app, "undo_step")
    assert step["label"] == "Start over" and step["big"]
    assert step["undoes"] == "What came over from YNAB comes back."
    call(app, "undo")
    assert {n for _, cats in tree(app) for n in cats} >= {"Rent", "Groceries", "Fun", "Added Since"}
    assert app.db.get_meta("brought_over")


def test_start_over_after_a_setup_file(app, tmp_path_factory):
    import shutil
    app.folder.move_to(tmp_path_factory.mktemp("sync") / "I Need A Budget")
    app.hooks["trash"] = shutil.rmtree
    from test_setup_with_ai import good, settle, write_setup
    call(app, "setup_with_ai")
    write_setup(app, good())
    assert call(app, "look_for_setup_file")["state"] == "taken"
    settle(app)
    assert call(app, "scan_downloads")["brought_from"] == "YNAB"
    call(app, "start_over")
    assert tree(app) == [("Income", ["Income"])]
    assert call(app, "look_for_setup_file")["brought_over"] is False  # the question, and a setup file, can come again


def test_start_over_sends_what_the_app_filed_in_removed_categories_back_to_the_inbox(app):
    from helpers import CARD_FILE, card_csv, txns
    call(app, "import_files", [str(ynab_zip(app.test_downloads))])  # teaches Sample Grocer → Groceries
    call(app, "import_files", [str(write(app.test_downloads, CARD_FILE, card_csv(
        [("12/20/2026", "Sample Grocer", "-12.00", "Grocery")])))])
    [t] = txns(app)
    assert (t["category_name"], t["status"]) == ("Groceries", "done")
    call(app, "start_over")
    [t] = txns(app)
    assert t["status"] == "review" and t["category_name"] is None
    assert len(call(app, "accounts")) == 1  # accounts, imports and bank files stay


def test_start_over_is_only_while_setting_up(app):
    finish_setup(app, "2026-12")
    assert not app.dispatch("start_over", [])["ok"]


def test_a_loose_ynab_plan_and_register_are_one_row_on_onboardings_list(app):
    for name, text in (("Plan", plan(ROWS)), ("Register", '"Account","Flag","Date","Payee","Category Group/Category",'
                                                          '"Category Group","Category","Memo","Outflow","Inflow","Cleared"\n'
                                                          '"Sample Chequing","","12/15/2026","Sample Grocer","Everyday: Groceries",'
                                                          '"Everyday","Groceries","","$85.20","$0.00","Cleared"\n')):
        write(app.test_downloads, f"YNAB Export - Sample Plan as of 2026-12-16 1015 - {name}.csv", text)
    [row] = call(app, "scan_downloads")["files"]
    assert row["filename"] == "YNAB Export - Sample Plan as of 2026-12-16 1015 - Plan.csv, Register.csv"
    assert len(row["paths"]) == 2 and row["brings"] == "Brings your categories, amounts and payees over"



# ── categories of yours: asked first (#212's third round) ──

def test_with_the_starter_set_an_export_asks_and_use_replaces_them(app):
    """The maintainer's path: Use a starter set, back to 1. Files, then YNAB's export."""
    call(app, "use_starter_categories")
    path = str(ynab_zip(app.test_downloads))
    asked = call(app, "import_files", [path])
    assert asked["ask_replace"] == {"source": "YNAB", "paths": [path]} and asked["learnt"] is None
    assert "Emergency Fund" in {n for _, cats in tree(app) for n in cats}  # nothing done until you answer
    out = app.dispatch("import_files", {"paths": [path], "replace": True})
    assert out["result"]["learnt"]["brought"].startswith("Brought over 2 category groups")
    assert tree(app) == [("Bills", ["Rent"]), ("Everyday", ["Groceries", "Fun"]), ("Income", ["Income"])]
    step = call(app, "undo_step")
    assert step["label"] == "Bring over from YNAB" and step["big"]
    assert step["undoes"] == "YNAB's categories are deleted, and yours come back."
    call(app, "undo")
    assert "Emergency Fund" in {n for _, cats in tree(app) for n in cats} and "Fun" not in {n for _, c in tree(app) for n in c}


def test_with_the_starter_set_keep_mine_only_teaches(app):
    call(app, "use_starter_categories")
    before = tree(app)
    out = call(app, "import_files", paths=[str(ynab_zip(app.test_downloads))], replace=False)
    assert out["learnt"]["brought"] is None and tree(app) == before
    assert call(app, "bootstrap")["undo"] == "Learn from YNAB"


def test_an_export_dropped_on_one_files_with_categories_of_yours_asks(app):
    """main.py's _on_drop calls import_files with no answer: the page asks, then imports again with it."""
    gid = call(app, "add_group", "Mine")
    call(app, "add_category", gid, "Mine Only")
    out = call(app, "import_files", [str(actual_zip(app.test_downloads))])
    assert out["ask_replace"]["source"] == "Actual Budget" and out["results"] == []


def test_after_setup_an_export_never_asks(app):
    finish_setup(app, "2026-12")
    out = call(app, "import_files", [str(ynab_zip(app.test_downloads))])
    assert "ask_replace" not in out and out["learnt"]["brought"] is None
