# SPDX-License-Identifier: GPL-3.0-only
"""The budget folder as the window sees it (issue #189): budget_folder.py's one question, "The budget in
the folder is older than this one" or "This budget changed on two computers", with what each side changed
(service.budget_folder_question, from changes.py), answered Use it or Keep this. The window decides
nothing itself: a side with nothing to show is still asked about (ADR 0008's rules are the only ones).
Two data folders sharing one budget folder stand in for two computers. Made-up data, throwaway folders."""

import inspect
import json
import shutil
import threading

import backups
import service
from budget_folder import FILE_NAME, SAVES
from db import Database
from helpers import bank_csv, call, write
from service import BudgetService
from settings import Settings


def computer(tmp_path, name):
    data = tmp_path / name
    return BudgetService(Database(data / "budget.db"), Settings(data / "settings.json"), data, computer_name=name)


def add_category(service, name):
    with service.db.write("Add category") as c:
        found = c.execute("SELECT id FROM category_groups WHERE name = 'Everyday'").fetchone()
        group = found[0] if found else c.execute("INSERT INTO category_groups (name) VALUES ('Everyday')").lastrowid
        c.execute("INSERT INTO categories (group_id, name) VALUES (?, ?)", (group, name))


def remember_a_csv_layout(service):
    """A change the window has nothing to show for: what the app keeps for itself, here a set-up CSV's columns
    (changes.py never lists them; backups.digest counts them). None of your own actions is like that any more
    (test_every_change_shows.py): a group folded isn't a change at all."""
    with service.db.write(keep_undo=True) as c:
        c.execute("INSERT INTO csv_layouts (signature, date_col, desc_cols, amount_col) "
                  "VALUES ('date,description,amount', 0, '1', 2)")


def categories(service):
    with service.db.read() as c:
        return [r[0] for r in c.execute("SELECT name FROM categories ORDER BY id")]


def two_computers(tmp_path):
    """PC-A's budget in the folder, opened on PC-B; both with Groceries."""
    folder = tmp_path / "Budget"
    a, b = computer(tmp_path, "PC-A"), computer(tmp_path, "PC-B")
    call(a, "move_budget_folder", str(folder))
    add_category(a, "Groceries")
    a.budget_folder_look(now=True)
    call(b, "open_budget_folder", str(folder))
    assert categories(b) == ["Groceries"]
    return folder, a, b


def test_changed_on_two_computers_asks_with_what_each_side_changed(tmp_path):
    folder, a, b = two_computers(tmp_path)
    add_category(a, "Rent")
    a.budget_folder_look(now=True)
    add_category(b, "Fuel")
    state = b.budget_folder_look()
    assert state["state"] == "two_computers" and "took" not in state
    question = call(b, "budget_folder_question")
    assert question["state"] == "two_computers" and question["other"]["computer"] == "PC-A"
    assert question["can_show_changes"]
    assert question["this"]["changed"] and "Fuel" in json.dumps(question["this"]) and "Rent" not in json.dumps(question["this"])
    assert question["theirs"]["changed"] and "Rent" in json.dumps(question["theirs"])
    assert question["this"]["summary"] and question["this"]["sections"]  # the summary, and Show every change

    b.budget_folder_look()  # the next round asks the same question: worked out once
    assert call(b, "budget_folder_question") == question
    call(b, "keep_other_budget")  # Use it
    assert categories(b) == ["Groceries", "Rent"]
    assert call(b, "budget_folder_question") is None
    assert a.budget_folder_look()["state"] == "saved"  # PC-A takes the answer (rule 2), unasked


def test_keep_this_saves_this_side_and_the_other_takes_it(tmp_path):
    folder, a, b = two_computers(tmp_path)
    add_category(a, "Rent")
    a.budget_folder_look(now=True)
    add_category(b, "Fuel")
    assert b.budget_folder_look()["state"] == "two_computers"
    call(b, "keep_this_budget")
    assert call(b, "budget_folder_question") is None
    assert a.budget_folder_look()["took"]["computer"] == "PC-B"
    assert categories(a) == ["Groceries", "Fuel"]


def test_a_side_with_nothing_to_show_is_still_asked_about(tmp_path):
    """The window adds no rule of its own: a change changes.py doesn't list (the app's own memory of a CSV's columns)
    on one side still makes it changed on two computers, shown as nothing to see on that side."""
    folder, a, b = two_computers(tmp_path)
    add_category(a, "Rent")
    a.budget_folder_look(now=True)
    remember_a_csv_layout(b)
    assert b.budget_folder_look()["state"] == "two_computers"
    question = call(b, "budget_folder_question")
    assert question["can_show_changes"] and not question["this"]["changed"] and question["theirs"]["changed"]
    assert categories(b) == ["Groceries"]  # nothing taken until you choose
    call(b, "keep_other_budget")  # Use it
    assert categories(b) == ["Groceries", "Rent"]


def test_when_what_both_started_from_is_gone_it_asks_without_the_changes(tmp_path):
    folder, a, b = two_computers(tmp_path)
    add_category(a, "Rent")
    a.budget_folder_look(now=True)
    add_category(b, "Fuel")
    shutil.rmtree(tmp_path / "PC-B" / SAVES)
    assert b.budget_folder_look()["state"] == "two_computers"
    question = call(b, "budget_folder_question")
    assert question["can_show_changes"] is False and question["this"] is None and question["theirs"] is None


def test_a_backup_copied_in_asks_older_once_and_the_others_take_the_answer(tmp_path):
    """Restoring: quit everywhere, copy a backup in as Budget.inab. It's an old save: the first computer
    to look asks "older" (Use it), with what this computer changed since; the other takes the answer."""
    folder, a, b = two_computers(tmp_path)
    backup = backups.at_quit(a.db)  # PC-A quits with Groceries
    add_category(a, "Rent")
    a.budget_folder_look(now=True)
    assert b.budget_folder_look()["state"] == "saved" and categories(b) == ["Groceries", "Rent"]
    shutil.copyfile(backup, folder / FILE_NAME)  # the backup put back

    assert a.budget_folder_look()["state"] == "older"
    question = call(a, "budget_folder_question")
    assert question["state"] == "older" and question["other"]["computer"] is None  # nothing kept about saves
    assert question["can_show_changes"] and "Rent" in json.dumps(question["this"])
    call(a, "keep_other_budget")  # Use it
    assert categories(a) == ["Groceries"]
    assert b.budget_folder_look()["took"] and categories(b) == ["Groceries"]


def test_the_question_is_none_until_it_is_worked_out(tmp_path):
    """The window asks only once the look that found it has worked out what each side changed."""
    folder, a, b = two_computers(tmp_path)
    assert call(b, "budget_folder_question") is None
    add_category(a, "Rent")
    a.budget_folder_look(now=True)
    add_category(b, "Fuel")
    assert b.folder.check()["state"] == "two_computers"  # a look that isn't the window's
    assert call(b, "budget_folder_question") is None
    b.budget_folder_look()
    assert call(b, "budget_folder_question")["state"] == "two_computers"


WAIT = 10  # seconds at most for what waits on another thread


def test_an_open_file_dialog_holds_nothing_up_and_what_is_chosen_is_imported_in_its_turn(tmp_path):
    """Choose… and Learn from Actual open the system's file dialog (service.CHOOSING_REQUESTS), which waits on
    the window's thread, so their turn (budget_folder.Turns) comes once it's closed: while it's open, the
    watcher's look takes another computer's save, which waits for the requests under way. What's chosen is
    then imported sharing the budget like any request: no take lands in the middle of it."""
    folder, a, b = two_computers(tmp_path)
    add_category(a, "Rent")
    a.budget_folder_look(now=True)
    chosen = write(tmp_path, "Chequing.CSV", bank_csv([("10/05/2026", "SAMPLE BAKERY", "SAMPLE BAKERY", "-4.50")]))
    opened, closing = threading.Event(), threading.Event()

    def dialog():
        opened.set()
        closing.wait(WAIT)
        return [str(chosen)]

    importing, shared = b.import_files, []

    def import_files(paths, archive=True):  # a take waits for it
        def take():
            with b.turns.alone():
                pass
        taking = threading.Thread(target=take, daemon=True)
        taking.start()
        taking.join(0.3)
        shared.append(taking.is_alive())
        return importing(paths, archive)

    b.hooks["choose_files"], b.import_files = dialog, import_files
    answers, looks = [], []
    choosing = threading.Thread(target=lambda: answers.append(b.dispatch("choose_and_import")), daemon=True)
    choosing.start()
    assert opened.wait(WAIT)
    looking = threading.Thread(target=lambda: looks.append(b.budget_folder_look()), daemon=True)
    looking.start()
    looking.join(WAIT)
    assert looks and looks[0]["took"]["computer"] == "PC-A" and categories(b) == ["Groceries", "Rent"]
    assert not closing.is_set()  # taken with the dialog still open

    closing.set()
    choosing.join(WAIT)
    assert answers[0]["ok"] and shared == [True]
    with b.db.read() as c:
        assert c.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1


def test_only_the_requests_that_take_their_turn_after_it_open_the_file_dialog():
    """A request opening it while sharing the budget would hold up every save and take as long as it's open, and
    a log-off with it open could never back up or save (main.py's _back_up)."""
    source = inspect.getsource(service)
    opening = {name for name, fn in service.EXPOSED.items() if "_choose_files(" in inspect.getsource(fn)}
    assert opening == service.CHOOSING_REQUESTS
    assert source.count('hooks.get("choose_files")') == 1  # only in _choose_files
