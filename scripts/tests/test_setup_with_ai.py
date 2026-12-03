# SPDX-License-Identifier: GPL-3.0-only
"""Setting up a budget from YNAB or Actual Budget with an AI assistant (issue #212, docs/adr/0010): the setup
file's reader, putting it in, Start budgeting with its months, and the Set up with AI folder. Made-up data only."""

import json
import re
from pathlib import Path

import pytest

import setup_file
from helpers import call, finish_setup

APP_FILES = Path(__file__).resolve().parents[2] / "Application Files"
SHIPPED = APP_FILES / setup_file.INSTRUCTIONS_NAME


def good(**top):
    """A setup file that keeps every rule; `top` replaces its top-level fields."""
    data = {"format": "I Need A Budget setup", "version": 1, "from": "YNAB", "months": ["2026-11", "2026-12"],
            "groups": [
                {"name": "Bills", "categories": [
                    {"name": "Rent", "budgeted": 150000, "note": "",
                     "months": {"2026-11": {"assigned": 150000, "spent": -150000, "available": 0},
                                "2026-12": {"assigned": 150000, "spent": 0, "available": 150000}}}]},
                {"name": "Everyday", "categories": [
                    {"name": "Groceries", "budgeted": 60000, "note": "Sample note",
                     "months": {"2026-11": {"assigned": 60000, "spent": -52000, "available": 15000},
                                "2026-12": {"assigned": 60000, "spent": -18000, "available": 57000}}},
                    {"name": "Vacation", "budgeted": None, "note": "YNAB target: have a balance of $3,000.00 by June 2027",
                     "months": {"2026-12": {"assigned": 25000, "spent": 0, "available": 25000}}}]}]}
    data.update(top)
    return data


def problems(data):
    setup, found = setup_file.read(json.dumps(data))
    assert setup is None
    return found


def category(data, name):
    return next(c for g in data["groups"] for c in g["categories"] if c["name"] == name)


# ── the reader ──

def test_the_shipped_instructions_example_goes_through_the_reader():
    """ADR 0010: the setup file is a contract between the app and the instructions it ships."""
    text = setup_file.instructions(SHIPPED.read_text(encoding="utf-8"), "/Some Folder/Set up with AI", "2026-12-02")
    assert "{{" not in text and "/Some Folder/Set up with AI" in text and "2026-12-02" in text
    example = re.search(r"```json\n(.*?)```", text, re.S).group(1)
    setup, found = setup_file.read(example)
    assert found == []
    assert setup_file.brought_over(setup) == "Brought over 2 category groups, 4 categories and 2 months of amounts from YNAB"
    # Its figures work out: each month's Available is what it carried in plus Assigned plus Spent.
    for cat in setup.categories:
        carried = 0
        for month in setup.months:
            assigned, spent, available = cat.months.get(month, (0, 0, 0))
            if month != setup.months[0]:
                assert available == max(0, carried) + assigned + spent, (cat.name, month)
            carried = available


def test_a_good_file_reads():
    setup, found = setup_file.read(json.dumps(good()))
    assert found == []
    assert (setup.source, setup.months) == ("YNAB", ["2026-11", "2026-12"])
    assert [g.name for g in setup.groups] == ["Bills", "Everyday"]
    groceries = setup.categories[1]
    assert (groceries.name, groceries.budgeted, groceries.note) == ("Groceries", 60000, "Sample note")
    assert groceries.months["2026-12"] == (60000, -18000, 57000)
    assert setup.categories[2].budgeted is None and "2026-11" not in setup.categories[2].months


def test_utf8_bytes_with_a_byte_order_mark_and_whole_floats_read():
    data = good()
    category(data, "Rent")["budgeted"] = 150000.0
    setup, found = setup_file.read(("﻿" + json.dumps(data, ensure_ascii=False)).encode("utf-8"))
    assert found == [] and setup.categories[0].budgeted == 150000


def test_a_newer_version_says_only_that():
    assert problems(good(version=2, format="something else")) == [setup_file.NEWER]


def test_format_version_and_from():
    found = problems(good(format="YNAB", version="1", **{"from": ""}))
    assert '"format" must be "I Need A Budget setup".' in found
    assert '"version" must be 1.' in found
    assert any(p.startswith('"from" must be') for p in found)
    assert any("at most 40 characters" in p for p in problems(good(**{"from": "x" * 41})))


@pytest.mark.parametrize("months, words", [
    (["2026-12", "2026-11"], "oldest to newest"),
    (["2026-10", "2026-12"], "no gap"),
    (["2026-11", "2026-11"], "more than once"),
    (["2026-13"], "isn't a month"),
    (["Dec 2026"], "isn't a month"),
    ("2026-12", "must be a list"),
])
def test_months_are_consecutive_yyyy_mm_oldest_first(months, words):
    data = good(months=months)
    for cat in [c for g in data["groups"] for c in g["categories"]]:
        cat["months"] = {}
    assert any(words in p for p in problems(data))


def test_no_months_at_all_is_fine():
    data = good(months=[])
    for g in data["groups"]:
        for c in g["categories"]:
            c["months"] = {}
    setup, found = setup_file.read(json.dumps(data))
    assert found == [] and setup.months == []
    assert setup_file.brought_over(setup) == "Brought over 2 category groups and 3 categories from YNAB"


def test_names_are_cleaned_and_unique_in_any_capitalization():
    data = good()
    data["groups"][0]["name"] = "  Bills \t Monthly "
    category(data, "Rent")["name"] = "  My   Rent "
    setup, found = setup_file.read(json.dumps(data))
    assert found == [] and setup.groups[0].name == "Bills Monthly" and setup.categories[0].name == "My Rent"
    data = good()
    data["groups"][1]["name"] = "BILLS"
    category(data, "Vacation")["name"] = "groceries"
    found = problems(data)
    assert any('Two category groups are called "BILLS"' in p for p in found)
    assert any('Two categories are called "groceries"' in p for p in found)
    data = good()
    category(data, "Rent")["name"] = "x" * 81
    data["groups"][1]["name"] = "   "
    found = problems(data)
    assert any("longer than 80 characters" in p for p in found)
    assert 'Category group 2 has an empty "name".' in found


def test_every_group_has_a_category():
    data = good()
    data["groups"][0]["categories"] = []
    assert "Category group Bills has no categories: every category group needs at least one." in problems(data)
    assert any(p.startswith('"groups" must be') for p in problems(good(groups=[])))


def test_budgeted_note_and_amounts():
    data = good()
    category(data, "Rent")["budgeted"] = 85.5
    category(data, "Groceries")["budgeted"] = -100
    category(data, "Vacation")["note"] = "x" * 5001
    category(data, "Groceries")["months"]["2026-12"]["spent"] = -180.5
    category(data, "Groceries")["months"]["2026-11"]["assigned"] = 100_000_000_001
    category(data, "Rent")["months"]["2026-11"]["available"] = True
    del category(data, "Rent")["months"]["2026-12"]["spent"]
    found = problems(data)
    assert 'Rent: "budgeted" isn\'t whole cents: write $85.00 as 8500, or null for none.' in found
    assert any(p.startswith('Groceries: "budgeted" is below zero') for p in found)
    assert 'Vacation: "note" is longer than 5,000 characters.' in found
    assert 'Groceries, 2026-12: "spent" isn\'t whole cents: write -$50.00 as -5000.' in found
    assert 'Groceries, 2026-11: "assigned" isn\'t whole cents: write -$50.00 as -5000.' in found
    assert 'Rent, 2026-11: "available" isn\'t whole cents: write -$50.00 as -5000.' in found
    assert 'Rent, 2026-12: "spent" is missing.' in found


def test_a_categorys_months_are_in_the_top_level_months():
    data = good()
    category(data, "Rent")["months"]["2027-01"] = {"assigned": 1, "spent": 0, "available": 1}
    assert 'Rent: "months" has "2027-01", which isn\'t in the top-level "months".' in problems(data)


def test_a_field_it_doesnt_know_is_a_problem_at_every_level():
    data = good(accounts=[])
    data["groups"][0]["hidden"] = False
    category(data, "Rent")["target"] = "monthly"
    category(data, "Rent")["months"]["2026-12"]["activity"] = 0
    found = problems(data)
    assert 'Leave out "accounts": the setup file has only format, version, from, months and groups.' in found
    assert 'Category group Bills: Leave out "hidden": a category group has only name and categories.' in found
    assert 'Rent: Leave out "target": a category has only name, budgeted, note and months.' in found
    assert 'Rent, 2026-12: Leave out "activity": a month has only assigned, spent and available.' in found


@pytest.mark.parametrize("group", ["Income", "Debt Payments", "credit card payments", "Hidden Categories",
                                   "Internal Master Category", "Inflow"])
def test_the_groups_the_app_keeps_for_itself_are_refused(group):
    data = good()
    data["groups"][0]["name"] = group
    assert any(p.startswith(f'Leave out the category group "{group}": ') for p in problems(data))


@pytest.mark.parametrize("name", ["Income", "Ready to Assign", "Inflow: Ready to Assign", "starting balances"])
def test_the_categories_the_app_keeps_for_itself_are_refused(name):
    data = good()
    category(data, "Rent")["name"] = name
    assert any(p.startswith(f'Leave out the category "{name}": ') for p in problems(data))


def test_every_problem_is_listed_at_once():
    data = good(accounts=[])
    category(data, "Rent")["budgeted"] = "lots"
    data["groups"][1]["name"] = "Income"
    assert len(problems(data)) == 3


@pytest.mark.parametrize("text", ['{"format": "I Need A Budget setup", "groups": [', "", "not json", "NaN"])
def test_a_half_written_file_isnt_json(text):
    with pytest.raises(setup_file.NotWritten):
        setup_file.read(text)


def test_not_an_object():
    assert problems([1, 2]) and setup_file.read("[]")[1][0].startswith("The file must be one JSON object")


# ── in the app ──

@pytest.fixture
def ai(app, tmp_path_factory):
    """The app with a budget folder (outside its data folder) and a Trash of its own."""
    app.folder.move_to(tmp_path_factory.mktemp("sync") / "I Need A Budget")
    app.trashed = []

    def trash(path):
        app.trashed.append(Path(path))
        import shutil
        shutil.rmtree(path)

    app.hooks["trash"] = trash
    return app


def settle(app):
    """Waits for the Trash, which runs on a thread of its own (outside the budget's turn)."""
    if app._trashing:
        app._trashing.join(5)


def folder(app):
    return Path(app.folder.folder) / setup_file.FOLDER_NAME


def write_setup(app, data):
    path = folder(app) / setup_file.FILE_NAME
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
    return path


def tree(app):
    return [(g["name"], [c["name"] for c in g["categories"]]) for g in call(app, "categories")]


def test_yes_makes_the_folder_with_the_instructions_filled_in(ai, monkeypatch):
    monkeypatch.setenv("INAB_TODAY", "2026-12-02")
    assert call(ai, "look_for_setup_file")["state"] == "none"
    out = call(ai, "setup_with_ai")
    where = folder(ai)
    assert out["folder"] == str(where)
    assert out["prompt"] == (f'Read "{where / setup_file.INSTRUCTIONS_NAME}" and follow it. '
                             "Read and write only inside the Set up with AI folder.")
    text = (where / setup_file.INSTRUCTIONS_NAME).read_text(encoding="utf-8")
    assert f"This folder: `{where}`" in text and "Today: 2026-12-02" in text and "{{" not in text
    assert call(ai, "look_for_setup_file") == {"state": "waiting", "brought_over": False, "file": False}
    (where / "notes.txt").write_text("the assistant's own", encoding="utf-8")
    call(ai, "setup_with_ai")  # Yes again: the same folder, used again
    assert (where / "notes.txt").exists()


def test_yes_needs_a_budget_folder_and_setup_not_finished(app, ai):
    from db import Database
    from service import BudgetService
    from settings import Settings
    bare = BudgetService(Database(Path(app.data_dir).parent / "other.db"), Settings(Path(app.data_dir).parent / "o.json"),
                         Path(app.data_dir).parent / "other")
    assert bare.dispatch("setup_with_ai") == {"ok": False, "error": "Choose where your budget lives first."}
    finish_setup(ai, "2026-12")
    assert not ai.dispatch("setup_with_ai")["ok"]


def test_a_good_file_goes_in_as_one_big_step_and_the_folder_goes_to_the_trash(ai):
    call(ai, "setup_with_ai")
    write_setup(ai, good())
    out = ai.dispatch("look_for_setup_file")
    assert out["result"] == {"state": "taken", "brought_over": True,
                             "message": "Brought over 2 category groups, 3 categories and 2 months of amounts from YNAB"}
    assert out["step"]  # its own undo step
    settle(ai)
    assert ai.trashed == [folder(ai)] and not folder(ai).exists()
    assert tree(ai) == [("Bills", ["Rent"]), ("Everyday", ["Groceries", "Vacation"]), ("Income", ["Income"])]
    cats = {c["name"]: c for g in call(ai, "categories") for c in g["categories"]}
    assert cats["Rent"]["monthly_budget"] == 150000 and cats["Vacation"]["monthly_budget"] is None
    with ai.db.read() as c:
        notes = dict(c.execute("SELECT name, note FROM categories").fetchall())
    assert notes["Groceries"] == "Sample note" and notes["Vacation"].startswith("YNAB target")
    step = call(ai, "undo_step")
    assert step == {"step": out["step"], "label": "Bring over from YNAB", "big": True,
                    "undoes": "The categories brought over from YNAB are deleted."}
    call(ai, "undo")
    assert tree(ai) == [] and ai.db.get_meta("brought_over") is None
    assert call(ai, "look_for_setup_file")["brought_over"] is False  # the question comes back


def test_the_question_isnt_asked_again_once_a_file_went_in_and_another_is_ignored(ai):
    call(ai, "setup_with_ai")
    write_setup(ai, good())
    call(ai, "look_for_setup_file")
    settle(ai)
    call(ai, "setup_with_ai")
    write_setup(ai, good(**{"from": "Actual Budget"}))
    assert call(ai, "look_for_setup_file") == {"state": "waiting", "brought_over": True, "file": False}
    assert len(tree(ai)) == 3


def test_a_file_with_problems_lists_them_and_the_app_looks_again(ai):
    call(ai, "setup_with_ai")
    data = good()
    category(data, "Groceries")["months"]["2026-12"]["spent"] = -180.5
    write_setup(ai, data)
    look = call(ai, "look_for_setup_file")
    assert look["state"] == "problems" and look["file"]
    assert look["problems"] == ['Groceries, 2026-12: "spent" isn\'t whole cents: write -$50.00 as -5000.']
    assert look["copy"] == ("I Need A Budget couldn't use the setup file. Fix these, then write the file again:\n"
                            '- Groceries, 2026-12: "spent" isn\'t whole cents: write -$50.00 as -5000.')
    assert tree(ai) == [] and folder(ai).exists()
    write_setup(ai, good())
    assert call(ai, "look_for_setup_file")["state"] == "taken"


def test_a_half_written_file_waits_one_look_until_its_unchanged(ai):
    call(ai, "setup_with_ai")
    write_setup(ai, '{"format": "I Need A Budget setup", "groups": [')
    assert call(ai, "look_for_setup_file") == {"state": "waiting", "brought_over": False, "file": True}
    look = call(ai, "look_for_setup_file")
    assert look["state"] == "problems" and look["problems"] == [
        "The file isn't whole JSON yet (line 1, column 48). Write the whole file again."]  # no Python words after it
    # The same file again: its problem stays (it flickered back to waiting every other look, the second pass of #212)
    assert [call(ai, "look_for_setup_file")["state"] for _ in range(3)] == ["problems"] * 3
    write_setup(ai, '{"format": "I Need A Budget setup", "groups": [{')  # still being written: waits again
    assert call(ai, "look_for_setup_file")["state"] == "waiting"
    write_setup(ai, good())
    assert call(ai, "look_for_setup_file")["state"] == "taken"


def test_names_this_budget_keeps_for_itself_are_problems(ai):
    import ledger
    with ai.db.write() as c:
        account = c.execute("INSERT INTO accounts (name, kind) VALUES ('Sample Visa', 'credit_card')").lastrowid
        ledger.ensure_payment_envelope(c, account)
    call(ai, "setup_with_ai")
    data = good()
    category(data, "Vacation")["name"] = "sample visa payment"
    write_setup(ai, data)
    look = call(ai, "look_for_setup_file")
    assert look["state"] == "problems"
    assert look["problems"] == ['Leave out the category "sample visa payment": it\'s the payment category of a card in this '
                                'budget, which the app makes from the card\'s bank file.']


def test_a_setup_file_with_categories_of_yours_asks_before_replacing_them(ai):
    """Decided on #212's third round: the starter set, ones you made, an earlier import's: a setup file arriving asks
    "Use your setup file's categories?" first. Use them replaces yours in one step; ⌘Z brings yours back."""
    import ledger
    gid = call(ai, "add_group", "Mine")
    call(ai, "add_category", gid, "Groceries")
    call(ai, "add_category", gid, "Mine Only")
    with ai.db.write() as c:
        ledger.debt_group(c)
    call(ai, "setup_with_ai")
    write_setup(ai, good())
    look = call(ai, "look_for_setup_file")
    assert look["state"] == "replace" and look["source"] == "YNAB"
    assert [name for name, _ in tree(ai)] == ["Mine", "Debt Payments"]  # nothing changed until you answer
    out = ai.dispatch("look_for_setup_file", {"replace": True})
    assert out["result"]["state"] == "taken"
    assert tree(ai) == [("Bills", ["Rent"]), ("Everyday", ["Groceries", "Vacation"]), ("Debt Payments", []),
                        ("Income", ["Income"])]
    step = call(ai, "undo_step")
    assert step == {"step": out["step"], "label": "Bring over from YNAB", "big": True,
                    "undoes": "YNAB's categories are deleted, and yours come back."}
    call(ai, "undo")
    assert dict(tree(ai))["Mine"] == ["Groceries", "Mine Only"]


def test_keep_mine_sets_the_setup_file_aside(ai):
    call(ai, "use_starter_categories")
    call(ai, "setup_with_ai")
    write_setup(ai, good())
    assert call(ai, "look_for_setup_file")["state"] == "replace"
    call(ai, "skip_setup_with_ai")  # Keep mine: the folder to the Trash, and setup goes on
    settle(ai)
    assert not folder(ai).exists() and "Vacation" not in {n for _, cats in tree(ai) for n in cats}


def test_interest_and_fees_becomes_the_apps_own(ai):
    import ledger
    data = good()
    data["groups"][0]["categories"].append({"name": "Interest & Fees", "budgeted": 500, "note": "", "months": {}})
    call(ai, "setup_with_ai")
    write_setup(ai, data)
    call(ai, "look_for_setup_file")
    cats = {c["name"]: c for g in call(ai, "categories") for c in g["categories"]}
    assert cats["Interest & Fees"]["own"]
    with ai.db.write() as c:
        assert ledger.interest_category(c) == cats["Interest & Fees"]["id"]  # a fee's import makes no second one


def test_interest_and_fees_an_import_made_already_moves_into_the_files_group(ai):
    import ledger
    with ai.db.write() as c:
        own = ledger.interest_category(c)
    data = good()
    data["groups"][0]["categories"].append({"name": "interest & fees", "budgeted": None, "note": "", "months": {}})
    call(ai, "setup_with_ai")
    write_setup(ai, data)
    assert call(ai, "look_for_setup_file")["state"] == "taken"
    assert dict(tree(ai))["Bills"] == ["Rent", "Interest & Fees"]
    with ai.db.read() as c:
        assert ledger.own_category_ids(c) >= {own}


def test_the_trash_failing_is_logged_and_leaves_the_folder(ai, caplog):
    def refuse(path):
        raise OSError("no Trash here")
    ai.hooks["trash"] = refuse
    call(ai, "setup_with_ai")
    write_setup(ai, good())
    assert call(ai, "look_for_setup_file")["state"] == "taken"
    settle(ai)
    assert folder(ai).exists() and "Couldn't move" in caplog.text and "no Trash here" in caplog.text


def test_skip_moves_the_folder_to_the_trash(ai):
    call(ai, "setup_with_ai")
    call(ai, "skip_setup_with_ai")
    settle(ai)
    assert ai.trashed == [folder(ai)] and not folder(ai).exists()
    call(ai, "skip_setup_with_ai")  # nothing there: nothing happens
    settle(ai)
    assert len(ai.trashed) == 1


def test_once_setup_is_finished_a_setup_file_is_ignored(ai):
    call(ai, "setup_with_ai")
    finish_setup(ai, "2026-12")
    settle(ai)
    folder(ai).mkdir()  # the assistant wrote again afterwards
    write_setup(ai, good())
    assert call(ai, "look_for_setup_file") == {"state": "finished", "brought_over": False}
    call(ai, "skip_setup_with_ai")
    settle(ai)
    assert folder(ai).exists() and ai.trashed == [folder(ai)]  # only Start budgeting's
    assert [name for name, _ in tree(ai)] == ["Spending", "Income"]


def test_start_budgeting_tries_the_trash_once_more(ai):
    """A folder left behind (the Trash refused it, or the assistant wrote again after its file went in) doesn't
    stay in the synced budget folder for good."""
    ai.hooks["trash"], working = (lambda path: (_ for _ in ()).throw(OSError("held"))), ai.hooks["trash"]
    bring(ai, good())
    settle(ai)
    assert folder(ai).exists()
    ai.hooks["trash"] = working
    finish_setup(ai, "2026-12")
    settle(ai)
    assert not folder(ai).exists()


def test_the_trash_runs_outside_the_budgets_turn(ai):
    """Windows may take its time over the Recycle Bin: nothing holding the budget waits on it (a log-off's backup
    and save wait for the requests under way)."""
    import threading
    release, started = threading.Event(), threading.Event()

    def slow(path):
        started.set()
        release.wait(5)
    ai.hooks["trash"] = slow
    call(ai, "setup_with_ai")
    write_setup(ai, good())
    assert call(ai, "look_for_setup_file")["state"] == "taken"  # back while the Trash still works
    assert started.wait(5)
    with ai.turns.alone():  # what a log-off's save takes: not kept waiting by the Trash
        pass
    assert call(ai, "counts")
    release.set()
    settle(ai)


def test_open_uses_the_computers_open_a_folder(ai):
    opened = []
    ai.hooks["open_folder"] = lambda path: opened.append(path) or True
    assert not ai.dispatch("open_setup_folder")["ok"]  # no folder yet
    call(ai, "setup_with_ai")
    assert call(ai, "open_setup_folder") is True and opened == [folder(ai)]


def test_the_budget_folders_code_leaves_set_up_with_ai_alone(ai, tmp_path_factory):
    """A budget written into Set up with AI by mistake is never read, and a move leaves the folder where it was."""
    call(ai, "setup_with_ai")
    old = Path(ai.folder.folder)
    stray = folder(ai) / "Budget.inab"
    stray.write_bytes((old / "Budget.inab").read_bytes())
    assert ai.folder.check(wait=False)["state"] == "saved"
    assert [save.name for save in ai.folder._read_folder(old)[0]] == ["Budget.inab"]
    new = tmp_path_factory.mktemp("elsewhere") / "I Need A Budget"
    ai.folder.move_to(new)
    assert stray.exists() and not (new / setup_file.FOLDER_NAME).exists()
    assert not (new / "Backups" / "Budget.inab").exists()


# ── Start budgeting ──

def assigned(app):
    with app.db.read() as c:
        names = dict(c.execute("SELECT id, name FROM categories").fetchall())
        return {(names[r["category_id"]], r["month"]): r["assigned"] for r in c.execute("SELECT * FROM budget")}


def bring(app, data):
    call(app, "setup_with_ai")
    write_setup(app, data)
    assert call(app, "look_for_setup_file")["state"] == "taken"
    settle(app)


def test_the_first_month_gets_what_was_carried_in_plus_its_assigned(ai):
    """The issue's example: December shows Emergency Fund Assigned $200, Spent −$50, Available $5,150. With the
    budget starting in October and only December in the file, December's Assigned is $5,200."""
    data = good(months=["2026-12"], groups=[{"name": "Saving", "categories": [
        {"name": "Emergency Fund", "budgeted": None, "note": "",
         "months": {"2026-12": {"assigned": 20000, "spent": -5000, "available": 515000}}}]}])
    bring(ai, data)
    finish_setup(ai, "2026-10")
    assert assigned(ai) == {("Emergency Fund", "2026-12"): 520000}
    assert ai.db.get_meta("brought_over") is None


def test_a_start_at_the_files_first_month(ai):
    bring(ai, good())
    finish_setup(ai, "2026-11")
    # Groceries in November: carried in 15000 − 60000 + 52000 = 7000, plus 60000. December gets its own Assigned.
    assert assigned(ai) == {("Rent", "2026-11"): 150000, ("Rent", "2026-12"): 150000,
                            ("Groceries", "2026-11"): 67000, ("Groceries", "2026-12"): 60000,
                            ("Vacation", "2026-12"): 25000}


def test_a_start_inside_the_files_months(ai):
    bring(ai, good())
    finish_setup(ai, "2026-12")
    # December: Groceries carried in 57000 − 60000 + 18000 = 15000; Rent 0; Vacation 0 (it began in December).
    assert assigned(ai) == {("Rent", "2026-12"): 150000, ("Groceries", "2026-12"): 75000,
                            ("Vacation", "2026-12"): 25000}


def test_a_start_after_the_files_months_assigns_nothing(ai):
    bring(ai, good())
    finish_setup(ai, "2027-01")
    assert assigned(ai) == {} and ai.db.get_meta("brought_over") is None


def test_a_negative_carried_in_counts_as_nothing(ai):
    data = good(months=["2026-12"], groups=[{"name": "Everyday", "categories": [
        {"name": "Fun", "budgeted": None, "note": "",
         "months": {"2026-12": {"assigned": 10000, "spent": -5000, "available": -2000}}}]}])
    bring(ai, data)
    finish_setup(ai, "2026-12")
    assert assigned(ai) == {("Fun", "2026-12"): 10000}


def test_future_months_get_their_own_assigned(ai, monkeypatch):
    monkeypatch.setenv("INAB_TODAY", "2026-12-02")
    data = good(months=["2026-12", "2027-01", "2027-02"], groups=[{"name": "Bills", "categories": [
        {"name": "Rent", "budgeted": 150000, "note": "",
         "months": {"2026-12": {"assigned": 150000, "spent": 0, "available": 150000},
                    "2027-02": {"assigned": 150000, "spent": 0, "available": 150000}}}]}])
    bring(ai, data)
    finish_setup(ai, "2026-12")
    assert assigned(ai) == {("Rent", "2026-12"): 150000, ("Rent", "2027-02"): 150000}


def test_no_months_assigns_nothing_but_keeps_the_categories(ai):
    data = good(months=[])
    for g in data["groups"]:
        for c in g["categories"]:
            c["months"] = {}
    bring(ai, data)
    finish_setup(ai, "2026-12")
    assert assigned(ai) == {} and len(tree(ai)) == 3


def test_a_category_deleted_while_setting_up_gets_nothing(ai):
    bring(ai, good())
    cats = {c["name"]: c["id"] for g in call(ai, "categories") for c in g["categories"]}
    call(ai, "delete_category", cats["Vacation"])
    finish_setup(ai, "2026-12")
    assert ("Vacation", "2026-12") not in assigned(ai) and len(assigned(ai)) == 2


def test_start_budgeting_with_figures_leaves_no_step_to_replay_over_them(ai):
    """Issue #42's class of bug: undoing Bring over after its amounts were assigned would delete the categories
    under them. The assignment clears ⌘Z instead."""
    bring(ai, good())
    finish_setup(ai, "2026-12")
    assert call(ai, "undo_step") is None


def test_the_build_ships_the_instructions_on_both_systems():
    import service
    spec = (APP_FILES / "INeedABudget.spec").read_text(encoding="utf-8")
    line = next(l for l in spec.splitlines() if l.startswith("datas = "))  # outside the Mac's and Windows' own parts
    assert f"('{setup_file.INSTRUCTIONS_NAME}', '.')" in line
    assert (service.APP_FILES / setup_file.INSTRUCTIONS_NAME).is_file()


def test_copy_falls_back_to_the_computers_clipboard(ai):
    """When the page's own copy and the Clipboard API both fail, Copy asks the computer (computer.copy_text)."""
    assert ai.dispatch("copy_text", ["prompt"]) == {
        "ok": False, "error": "Couldn't copy it: select the text and copy it yourself."}
    copied = []
    ai.hooks["copy_text"] = copied.append
    assert call(ai, "copy_text", "Read the instructions") is True and copied == ["Read the instructions"]

    def refuse(text):
        raise OSError("another app has the clipboard open")
    ai.hooks["copy_text"] = refuse
    assert not ai.dispatch("copy_text", ["x"])["ok"]


def test_one_files_back_is_offered_only_until_categories_come_over(ai):
    """1. Files' Back to the question: gone once categories have come over, as the question isn't asked again."""
    assert call(ai, "scan_downloads")["brought_over"] is False
    bring(ai, good())
    assert call(ai, "scan_downloads")["brought_over"] is True



def test_the_setup_files_question_names_the_file_by_its_signature(ai):
    """The page asks once per file: ✕ waits for a changed one (its time and size)."""
    call(ai, "use_starter_categories")
    call(ai, "setup_with_ai")
    path = write_setup(ai, good())
    first = call(ai, "look_for_setup_file")["signature"]
    assert call(ai, "look_for_setup_file")["signature"] == first
    import os
    os.utime(path, (os.path.getmtime(path) + 5, os.path.getmtime(path) + 5))
    assert call(ai, "look_for_setup_file")["signature"] != first



def test_start_over_refuses_when_nothing_has_come_over(app):
    """A backstop for the page: Start over never removes your own categories when nothing came over."""
    call(app, "use_starter_categories")
    out = app.dispatch("start_over", [])
    assert out == {"ok": False, "error": "Nothing has come over from an old budget to start over from."}
    assert "Emergency Fund" in {n for _, cats in tree(app) for n in cats}


def test_choose_files_without_the_apps_file_dialog_says_so(app):
    assert app.dispatch("choose_and_import", []) == {"ok": False,
                                                     "error": "That only works in the app, not in the preview."}


def test_the_instructions_say_where_the_folder_goes_on_windows_too():
    assert "to the Trash (the Recycle Bin on Windows)" in SHIPPED.read_text(encoding="utf-8")


def _ynab_export(app):
    from test_learn_exports import ynab_zip
    return str(ynab_zip(app.test_downloads))


def test_ynabs_export_after_ynabs_setup_file_only_teaches(ai):
    """#212's validation: the setup file brought YNAB's categories (and its targets); YNAB's export then teaches its
    payees with no question (instructions' step 7.3)."""
    call(ai, "setup_with_ai")
    write_setup(ai, good())
    assert call(ai, "look_for_setup_file")["state"] == "taken"
    out = call(ai, "import_files", paths=[_ynab_export(ai)])
    assert "ask_replace" not in out and out["learnt"]["payees"] == 2 and not out["learnt"]["kept"]
    assert [n for _, cats in tree(ai) for n in cats if n == "Household"] == []  # nothing made, nothing replaced


def test_ynabs_export_after_a_spreadsheets_setup_file_asks(ai):
    call(ai, "setup_with_ai")
    write_setup(ai, good(**{"from": "Spreadsheet"}))
    assert call(ai, "look_for_setup_file")["state"] == "taken"
    assert call(ai, "import_files", paths=[_ynab_export(ai)])["ask_replace"]["source"] == "YNAB"


def test_a_setup_file_after_ynabs_export_is_ignored_as_before(ai):
    """The same-app rule is for exports only: a setup file is ignored once categories have come over, as it was."""
    from test_learn_exports import PLAN
    from helpers import write
    plan = write(ai.test_downloads, "YNAB Export - Sample Plan as of 2026-12-16 1015 - Plan.csv", PLAN)
    assert call(ai, "import_files", paths=[str(plan)])["learnt"]["brought"]
    call(ai, "setup_with_ai")
    write_setup(ai, good())
    assert call(ai, "look_for_setup_file")["state"] == "waiting"  # ignored once categories came over, as before


def test_step_4_knows_the_old_budgets_months(ai):
    """Step 4's "YNAB's Assigned amounts go in from … on." works from these."""
    state = call(ai, "onboarding_state")
    assert (state["brought_from"], state["brought_months"]) == (None, [])
    call(ai, "setup_with_ai")
    write_setup(ai, good())
    call(ai, "look_for_setup_file")
    state = call(ai, "onboarding_state")
    assert (state["brought_from"], state["brought_months"]) == ("YNAB", ["2026-11", "2026-12"])
    assert state["current"] == state["months"][-1]
