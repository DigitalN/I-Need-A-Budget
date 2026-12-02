# SPDX-License-Identifier: GPL-3.0-only
"""Learning which payees go where from YNAB's register and Actual Budget's export zip (issue #212), and Actual's CSV
only teaching once the budget has a category of yours. Zips and SQLite files are built here, from made-up data."""

import sqlite3
import zipfile

import importer
from helpers import call, categories, write

REGISTER_HEADER = ('"Account","Flag","Date","Payee","Category Group/Category","Category Group","Category","Memo",'
                   '"Outflow","Inflow","Cleared"')
REGISTER_ROWS = [
    ("Sample Chequing", "12/15/2026", "Sample Grocer", "Everyday: Groceries", "Everyday", "Groceries", "",
     "$85.20", "$0.00"),
    ("Sample Chequing", "12/14/2026", "Sample Grocer", "Everyday: Groceries", "Everyday", "Groceries",
     "Split (1/2) food", "$40.00", "$0.00"),
    ("Sample Chequing", "12/14/2026", "Sample Grocer", "Bills: Household", "Bills", "Household",
     "Split (2/2) soap", "$12.50", "$0.00"),
    ("Sample Chequing", "12/13/2026", "Sample Employer", "Inflow: Ready to Assign", "Inflow", "Ready to Assign",
     "", "$0.00", "$1,500.00"),
    ("Sample Chequing", "12/12/2026", "Transfer : Sample Visa", "", "", "", "", "$300.00", "$0.00"),
    ("Sample Chequing", "12/01/2026", "Starting Balance", "Inflow: Ready to Assign", "Inflow", "Ready to Assign",
     "", "$0.00", "$2,000.00"),
    ("Sample Visa", "12/11/2026", "Sample Card Payment", "Credit Card Payments: Sample Visa", "Credit Card Payments",
     "Sample Visa", "", "$20.00", "$0.00"),
    ("Sample Visa", "12/10/2026", "Sample Cinema", "Fun: Movies", "Fun", "Movies", "", "$15.00", "$0.00"),
]


def register(rows=REGISTER_ROWS, comma=False):
    """YNAB's register, made up. `comma`: as it writes a decimal-comma currency's, tab-separated."""
    if not comma:
        return "﻿" + REGISTER_HEADER + "\n" + "\n".join(
            ",".join(f'"{cell}"' for cell in (r[0], "", *r[1:], "Cleared")) for r in rows) + "\n"
    euro = lambda money: money.replace("$", "").replace(",", " ").replace(".", ",").replace(" ", ".") + " €"
    return REGISTER_HEADER.replace(",", "\t") + "\n" + "\n".join(
        "\t".join(f'"{cell}"' for cell in (r[0], "", *r[1:7], euro(r[7]), euro(r[8]), "Cleared")) for r in rows) + "\n"


PLAN = ('"Month","Category Group/Category","Category Group","Category","Assigned","Activity","Available"\n'
        '"Dec 2026","Everyday: Groceries","Everyday","Groceries","$600.00","-$180.00","$570.00"\n')


def ynab_zip(folder, text=None):
    path = folder / "YNAB Export - Sample Plan as of 2026-12-16 1015.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("YNAB Export - Sample Plan as of 2026-12-16 1015 - Register.csv", text or register())
        z.writestr("YNAB Export - Sample Plan as of 2026-12-16 1015 - Plan.csv", PLAN)
    return path


def examples(app):
    with app.db.read() as c:
        return sorted((r[0], r[1], r[2], r[3]) for r in c.execute(
            "SELECT p.name, c.name, e.amount, e.source FROM examples e JOIN payees p ON p.id = e.payee_id "
            "JOIN categories c ON c.id = e.category_id"))


def names(app):
    return {c["name"] for g in call(app, "categories") for c in g["categories"]}


YNAB_LEARNT = [("Sample Employer", "Income", 150000, "ynab"), ("Sample Grocer", "Groceries", -8520, "ynab"),
               ("Sample Grocer", "Groceries", -4000, "ynab"), ("Sample Grocer", "Household", -1250, "ynab")]


def test_ynabs_register_in_its_zip_teaches_only_categories_the_budget_has(app):
    categories(app, {"Everyday": ["Groceries"], "Bills": ["Household"]})
    before = names(app)
    path = ynab_zip(app.test_downloads)
    out = call(app, "import_files", replace=False, paths=[str(path)])
    # Each split line teaches; transfers, the starting balance and Credit Card Payments don't; Ready to Assign is
    # Income; Movies isn't in the budget, so it's skipped, never made.
    assert examples(app) == YNAB_LEARNT
    assert out["learnt"]["categories_created"] == [] and out["learnt"]["skipped"] == 1
    assert names(app) == before | {"Income"}  # the app's own Income, which it always has
    assert path.exists() and not list(app.data_dir.glob("**/Imported Files/**/*.zip"))  # never moved
    assert call(app, "bootstrap")["undo"] == "Learn from YNAB"
    call(app, "undo")
    assert examples(app) == []


def test_ynabs_register_loose_and_with_a_decimal_comma(app):
    categories(app, {"Everyday": ["Groceries"], "Bills": ["Household"]})
    loose = write(app.test_downloads, "YNAB Export - Sample Plan as of 2026-12-16 1015 - Register.csv", register())
    assert importer.detect(importer.read_text(loose)) == "ynab"
    call(app, "import_files", replace=False, paths=[str(loose)])
    assert examples(app) == YNAB_LEARNT
    comma = write(app.test_downloads, "Euro - Register.csv", register(comma=True))
    parsed = importer.parse(comma)
    assert parsed.format == "ynab"
    assert [r["amount"] for r in parsed.actual_rows][:4] == [-8520, -4000, -1250, 150000]
    assert call(app, "import_files", replace=False, paths=[str(comma)])["learnt"]["examples"] == 0  # the same rows: nothing twice


def test_day_first_dates_are_read_day_first():
    rows = [("Sample Chequing", "25/11/2026", "Sample Grocer", "Everyday: Groceries", "Everyday", "Groceries", "",
             "$1.00", "$0.00"),
            ("Sample Chequing", "03/12/2026", "Sample Grocer", "Everyday: Groceries", "Everyday", "Groceries", "",
             "$2.00", "$0.00")]
    assert [r["date"] for r in importer._parse_ynab(register(rows)).actual_rows] == ["2026-11-25", "2026-12-03"]


def test_a_loose_plan_and_register_are_read_together_the_plan_first(app):
    """Safari unzips YNAB's export: its Plan.csv and Register.csv are brought in together, as the zip would be."""
    register_ = write(app.test_downloads, "YNAB Export - Sample Plan as of 2026-12-16 1015 - Register.csv", register())
    plan = write(app.test_downloads, "YNAB Export - Sample Plan as of 2026-12-16 1015 - Plan.csv", PLAN)
    assert importer.detect(importer.read_text(plan)) == "ynab_plan"
    [row] = call(app, "scan_downloads")["files"]  # one row for the pair, imported together
    assert row["brings"] == "Brings your categories, amounts and payees over" and len(row["paths"]) == 2
    out = call(app, "import_files", replace=False, paths=[str(register_), str(plan)])
    assert out["learnt"]["brought"] == "Brought over 1 category group, 1 category and 1 month of amounts from YNAB"
    assert names(app) == {"Groceries", "Income"}  # the plan's; the register's other categories only teach
    assert ("Sample Grocer", "Groceries", -8520, "ynab") in examples(app)
    assert call(app, "undo_step")["label"] == "Bring over from YNAB"
    # YNAB's export again, once YNAB's categories came over, only teaches (#212's validation): no question
    assert call(app, "scan_downloads")["files"][0]["brings"] == "Learns which payees go where"
    assert register_.exists() and plan.exists()  # never moved


def test_learning_the_same_export_twice_learns_nothing_more(app):
    categories(app, {"Everyday": ["Groceries"], "Bills": ["Household"]})
    path = ynab_zip(app.test_downloads)
    call(app, "import_files", replace=False, paths=[str(path)])
    again = call(app, "import_files", replace=False, paths=[str(path)])["learnt"]
    assert (again["examples"], again["already_learnt"]) == (0, 4)
    assert len(examples(app)) == 4


def actual_zip(folder, name="2026-12-16-Sample Budget.zip"):
    """Actual's export, made up: db.sqlite with the tables the app reads, and metadata.json."""
    db = folder / "db.sqlite"
    conn = sqlite3.connect(db)
    conn.executescript("""
        CREATE TABLE accounts (id TEXT PRIMARY KEY, name TEXT, offbudget INTEGER, closed INTEGER, tombstone INTEGER);
        CREATE TABLE category_groups (id TEXT PRIMARY KEY, name TEXT, is_income INTEGER, sort_order REAL,
                                      hidden INTEGER, tombstone INTEGER);
        CREATE TABLE categories (id TEXT PRIMARY KEY, name TEXT, is_income INTEGER, cat_group TEXT, sort_order REAL,
                                 hidden INTEGER, tombstone INTEGER, goal_def TEXT);
        CREATE TABLE category_mapping (id TEXT PRIMARY KEY, transferId TEXT);
        CREATE TABLE payees (id TEXT PRIMARY KEY, name TEXT, category TEXT, tombstone INTEGER, transfer_acct TEXT);
        CREATE TABLE payee_mapping (id TEXT PRIMARY KEY, targetId TEXT);
        CREATE TABLE transactions (id TEXT PRIMARY KEY, isParent INTEGER, isChild INTEGER, acct TEXT, category TEXT,
                                   amount INTEGER, description TEXT, notes TEXT, date INTEGER, financial_id TEXT,
                                   imported_description TEXT, starting_balance_flag INTEGER, tombstone INTEGER,
                                   parent_id TEXT, cleared INTEGER);
        INSERT INTO accounts VALUES ('chq', 'Sample Chequing', 0, 0, 0), ('inv', 'Sample Investments', 1, 0, 0);
        INSERT INTO category_groups VALUES ('g1', 'Everyday', 0, 1, 0, 0), ('g9', 'Income', 1, 9, 0, 0);
        INSERT INTO categories VALUES ('food', 'Groceries', 0, 'g1', 1, 0, 0, NULL),
                                      ('old', 'Old Food', 0, 'g1', 2, 0, 1, NULL),
                                      ('fun', 'Movies', 0, 'g1', 3, 0, 0, NULL),
                                      ('pay', 'Paycheque', 1, 'g9', 1, 0, 0, NULL),
                                      ('start', 'Starting Balances', 1, 'g9', 2, 0, 0, NULL);
        INSERT INTO category_mapping VALUES ('food', 'food'), ('old', 'food');
        INSERT INTO payees VALUES ('p1', 'Sample Grocer', NULL, 0, NULL), ('p2', 'Sample Employer', NULL, 0, NULL),
                                  ('p3', 'Sample Grocer Typo', NULL, 1, NULL), ('px', '', NULL, 0, 'inv'),
                                  ('p4', 'Sample Cinema', NULL, 0, NULL);
        INSERT INTO payee_mapping VALUES ('p1', 'p1'), ('p3', 'p1');
        INSERT INTO transactions VALUES
          ('t1', 0, 0, 'chq', 'food', -8520, 'p1', 'SAMPLE GROCER CALGARY AB', 20261215, NULL, NULL, 0, 0, NULL, 1),
          ('t2', 0, 0, 'chq', 'old', -4000, 'p3', NULL, 20261214, NULL, 'SAMPLE GROCER #12', 0, 0, NULL, 1),
          ('t3', 0, 0, 'chq', 'pay', 150000, 'p2', '#paycheque', 20261213, NULL, NULL, 0, 0, NULL, 1),
          ('t4', 0, 0, 'chq', NULL, -30000, 'px', NULL, 20261212, NULL, NULL, 0, 0, NULL, 1),
          ('t5', 0, 0, 'chq', 'start', 200000, 'p2', NULL, 20261201, NULL, NULL, 1, 0, NULL, 1),
          ('t6', 0, 0, 'chq', 'food', -999, 'p1', NULL, 20261211, NULL, NULL, 0, 1, NULL, 1),
          ('t7', 0, 0, 'inv', 'food', -777, 'p1', NULL, 20261210, NULL, NULL, 0, 0, NULL, 1),
          ('t8', 1, 0, 'chq', NULL, -5250, 'p1', NULL, 20261209, NULL, NULL, 0, 0, NULL, 1),
          ('t9', 0, 1, 'chq', 'food', -4000, NULL, NULL, 20261209, NULL, NULL, 0, 0, 't8', 1),
          ('t10', 0, 1, 'chq', 'fun', -1250, NULL, 'popcorn for the kids', 20261209, NULL, NULL, 0, 0, 't8', 1);
    """)
    conn.commit()
    conn.close()
    path = folder / name
    with zipfile.ZipFile(path, "w") as z:
        z.write(db, "db.sqlite")
        z.writestr("metadata.json", '{"id": "sample", "budgetName": "Sample Budget"}')
    db.unlink()
    return path


def test_actuals_export_zip_is_read_from_a_copy_read_only(app):
    categories(app, {"Everyday": ["Groceries"]})
    path = actual_zip(app.test_downloads)
    out = call(app, "import_files", replace=False, paths=[str(path)])
    # Deleted, off-budget, transfer, starting-balance and parent rows teach nothing; a merged category and payee are
    # read through their mappings; Paycheque is income; the split line in Movies is skipped (not in the budget).
    learnt = examples(app)
    assert ("Sample Employer", "Income", 150000, "actual") in learnt
    assert sorted(e[2] for e in learnt if e[1] == "Groceries") == [-8520, -4000, -4000]
    assert len(learnt) == 4 and out["learnt"]["skipped"] == 1 and out["learnt"]["categories_created"] == []
    assert "Movies" not in names(app) and "Paycheque" not in names(app)
    assert call(app, "bootstrap")["undo"] == "Learn from Actual"
    assert path.exists()
    assert call(app, "import_files", replace=False, paths=[str(path)])["learnt"]["examples"] == 0


def test_the_zips_bank_text_is_imported_description_else_the_payee_never_the_notes(tmp_path):
    """Actual's notes are the person's own (tags like #gift): the review of #212 found its demo budget teaching
    payees named after them."""
    path = actual_zip(tmp_path)
    rows = {r["amount"]: r["description"] for r in importer.parse(path).actual_rows}
    assert rows[-8520] == "Sample Grocer"          # notes there, but not read
    assert rows[150000] == "Sample Employer"        # a #tag in its notes
    assert rows[-1250] == "Sample Grocer"           # a note of the person's own, on a split line (its parent's payee)
    assert "SAMPLE GROCER #12" in [r["description"] for r in importer.parse(path).actual_rows]  # imported_description
    assert sorted(rows) == [-8520, -4000, -1250, 150000]


def test_actuals_notes_are_bank_text_only_when_simplefin_wrote_them():
    read = importer._actual_description
    assert read("2%  SQ *SAMPLE BAKERY CALGARY AB Fast Food (Quick Service)") == "SQ *SAMPLE BAKERY CALGARY AB"
    assert read("SAMPLE CAFE CALGARY AB") == "SAMPLE CAFE CALGARY AB"
    assert read("1.5%  SAMPLE STORE 123") == "SAMPLE STORE 123"
    for own in ("#gift", "#home-improvement", "birthday present for a friend", "Groceries", "",
                "SAMPLE CAFE CALGARY AB #work"):
        assert read(own) == "", own


TAGGED_CSV = """Account,Date,Payee,Notes,Category_Group,Category,Amount,Split_Amount,Cleared
Sample Chequing,2026-12-15,Sample Grocer,#groceries,Everyday,Groceries,-85.20,0,Cleared
Sample Chequing,2026-12-14,Sample Grocer,for the party on saturday,Everyday,Groceries,-40.00,0,Cleared
Sample Chequing,2026-12-13,Sample Bakery,2%  SQ *SAMPLE BAKERY CALGARY AB Fast Food,Everyday,Groceries,-6.00,0,Cleared
"""


def test_actuals_csv_with_the_persons_own_notes_learns_the_payees(app):
    categories(app, {"Everyday": ["Groceries"]})
    call(app, "import_files", replace=False, paths=[str(write(app.test_downloads, "Actual export.csv", TAGGED_CSV))])
    payees = {e[0] for e in examples(app)}
    assert "Sample Grocer" in payees and not any("party" in p.lower() or "groceries" == p.lower() for p in payees)
    assert any("Bakery" in p for p in payees)  # SimpleFIN's text, read as the bank's


def test_a_zip_that_isnt_an_export_says_so(app):
    path = app.test_downloads / "photos.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("photo.txt", "not an export")
    out = call(app, "import_files", replace=False, paths=[str(path)])
    assert out["errors"] == [{"filename": "photos.zip", "error": "This zip isn't a YNAB or Actual Budget export."}]


def test_exports_are_listed_on_onboardings_files(app):
    ynab_zip(app.test_downloads)
    actual_zip(app.test_downloads)
    listed = {f["filename"]: f for f in call(app, "scan_downloads")["files"]}
    assert {f["account_name"] for f in listed.values()} == {"YNAB export", "Actual Budget export"}
    assert {f["format"] for f in listed.values()} == {"ynab", "actual"}


def test_the_downloads_watcher_never_learns_from_an_export(app):
    categories(app, {"Everyday": ["Groceries"]})
    call(app, "finish_onboarding", "2026-12")
    ynab_zip(app.test_downloads)
    write(app.test_downloads, "Sample - Register.csv", register())
    import os
    import time
    for path in app.test_downloads.iterdir():
        os.utime(path, (time.time() - 10, time.time() - 10))
    assert app.watch_downloads() is None and examples(app) == []
    assert app.pending_files() == []


ACTUAL_CSV = """Account,Date,Payee,Notes,Category_Group,Category,Amount,Split_Amount,Cleared
Sample Chequing,2026-12-15,Sample Grocer,SAMPLE GROCER CALGARY AB,Everyday,Groceries,-85.20,0,Cleared
Sample Chequing,2026-12-10,Sample Cinema,SAMPLE CINEMA CALGARY AB,Fun,Movies,-15.00,0,Cleared
Sample Chequing,2026-12-13,Sample Employer,SAMPLE EMPLOYER PAYROLL,Income,Paycheque,1500.00,0,Cleared
"""


def test_actuals_csv_makes_its_categories_until_the_budget_has_one_of_yours(app):
    out = call(app, "import_files", replace=False, paths=[str(write(app.test_downloads, "Actual export.csv", ACTUAL_CSV))])
    assert out["learnt"]["categories_created"] == ["Groceries", "Movies", "Paycheque"]


def test_actuals_csv_only_teaches_once_the_budget_has_a_category_of_yours(app):
    categories(app, {"Everyday": ["Groceries"]})
    out = call(app, "import_files", replace=False, paths=[str(write(app.test_downloads, "Actual export.csv", ACTUAL_CSV))])
    assert out["learnt"]["categories_created"] == [] and out["learnt"]["skipped"] == 1
    assert [e[1:] for e in examples(app)] == [("Income", 150000, "actual"), ("Groceries", -8520, "actual")]
    assert "Movies" not in names(app)


def test_two_exports_at_once_add_up_in_one_toast(app):
    categories(app, {"Everyday": ["Groceries"], "Bills": ["Household"]})
    learnt = call(app, "import_files", replace=False, paths=[str(ynab_zip(app.test_downloads)), str(actual_zip(app.test_downloads))])["learnt"]
    assert learnt["filename"].count(".zip") == 2 and learnt["examples"] == len(examples(app))


def test_a_spreadsheet_isnt_called_a_zip(app):
    """An .xlsx is a zip inside: only a .zip goes to the export reader."""
    path = app.test_downloads / "Sample budget.xlsx"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", "<workbook/>")
    [error] = call(app, "import_files", replace=False, paths=[str(path)])["errors"]
    assert "zip" not in error["error"]


def test_ynabs_register_makes_its_categories_until_the_budget_has_one_of_yours(app):
    """Decided on #212: any old app's export makes the categories its transactions name while there are none of
    yours. Ready to Assign is Income; card payments, transfers and starting balances make nothing."""
    all_accounts = write(app.test_downloads, "All Accounts.csv", register())  # no plan: YNAB's All Accounts export
    out = call(app, "import_files", replace=False, paths=[str(all_accounts)])
    assert out["learnt"]["categories_created"] == ["Groceries", "Household", "Movies"] and not out["learnt"]["brought"]
    groups = {g["name"]: [c["name"] for c in g["categories"]] for g in call(app, "categories")}
    assert groups == {"Everyday": ["Groceries"], "Bills": ["Household"], "Fun": ["Movies"], "Income": ["Income"]}
    assert ("Sample Employer", "Income", 150000, "ynab") in examples(app)
    assert call(app, "undo_step")["undoes"].endswith("The 3 categories it made are deleted.")
    again = call(app, "import_files", replace=False, paths=[str(actual_zip(app.test_downloads))])["learnt"]  # now there are yours
    assert again["categories_created"] == []


def test_actuals_zip_brings_its_plan_over_while_the_budget_has_no_category_of_yours(app):
    out = call(app, "import_files", replace=False, paths=[str(actual_zip(app.test_downloads))])
    # The plan's categories (the deleted Old Food and the income ones left out); the split line in Movies teaches it.
    assert out["learnt"]["brought"].startswith("Brought over 1 category group and 2 categories from Actual Budget")
    assert out["learnt"]["categories_created"] == []
    assert {g["name"]: [c["name"] for c in g["categories"]] for g in call(app, "categories")}["Everyday"] == \
        ["Groceries", "Movies"]
    assert ("Sample Grocer", "Movies", -1250, "actual") in examples(app)


def test_a_group_the_app_keeps_for_itself_is_never_made():
    rows = [("Sample Chequing", "12/15/2026", "Sample Gym", "Hidden Categories: Gym", "Hidden Categories", "Gym", "",
             "$30.00", "$0.00")]
    import db as database
    import tempfile
    from pathlib import Path
    conn = database.Database(Path(tempfile.mkdtemp()) / "b.db").conn
    learnt = importer.learn_from_export(conn, importer._parse_ynab(register(rows)))
    assert learnt["categories_created"] == [] and learnt["skipped"] == 1


def test_a_province_code_counts_only_after_upper_case_text():
    assert importer._actual_description("Trip to ON cottage") == ""
    assert importer._actual_description("SAMPLE CAFE OTTAWA ON Coffee Shops") == "SAMPLE CAFE OTTAWA ON"


def test_keep_mine_says_so_and_counts_each_payee_once(app):
    """#212's validation: "Kept your categories · learnt 2 payees from YNAB", payees each once (Sample Grocer taught
    three examples), never "learnt 4 examples from <zip>"."""
    categories(app, {"Everyday": ["Groceries"], "Bills": ["Household"]})
    path = ynab_zip(app.test_downloads)
    assert call(app, "import_files", paths=[str(path)])["ask_replace"] == {"source": "YNAB", "paths": [str(path)]}
    learnt = call(app, "import_files", replace=False, paths=[str(path)])["learnt"]
    assert (learnt["kept"], learnt["payees"], learnt["examples"], learnt["source"]) == (True, 2, 4, "YNAB")
    again = call(app, "import_files", replace=False, paths=[str(path)])["learnt"]
    assert again["payees"] == 0  # "Kept your categories", nothing more


def test_the_same_apps_export_again_only_teaches_without_asking(app):
    """#212's validation, finding 4: once YNAB's categories came over, YNAB's export again (its register, say) only
    teaches payees, with no "Use YNAB's categories?"; another app's export still asks."""
    plan = write(app.test_downloads, "YNAB Export - Sample Plan as of 2026-12-16 1015 - Plan.csv", PLAN)
    assert call(app, "import_files", paths=[str(plan)])["learnt"]["brought"]  # no category of yours: brought over
    out = call(app, "import_files", paths=[str(ynab_zip(app.test_downloads))])
    assert "ask_replace" not in out
    learnt = out["learnt"]
    assert (learnt["brought"], learnt["kept"], learnt["categories_created"]) == (None, False, [])
    assert learnt["payees"] == 2 and names(app) == {"Groceries", "Income"}  # Household and Movies aren't made
    assert call(app, "undo_step")["label"] == "Learn from YNAB"
    assert call(app, "import_files", paths=[str(actual_zip(app.test_downloads))])["ask_replace"]["source"] == \
        "Actual Budget"


def test_the_same_app_is_known_by_its_name_in_any_case():
    import service
    assert service._same_app(" ynab ", "YNAB") and service._same_app("Actual", "Actual Budget")
    assert service._same_app("ACTUAL BUDGET", "Actual Budget") and not service._same_app("Spreadsheet", "YNAB")
    assert service._same_app("You Need A Budget", "YNAB") and not service._same_app("You Need A Budget", "Actual Budget")
    assert not service._same_app(None, "YNAB") and not service._same_app("YNAB", "Actual Budget")
