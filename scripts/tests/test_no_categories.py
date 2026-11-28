# SPDX-License-Identifier: GPL-3.0-only
"""A budget always has a way to a category of yours. On the Budget page + is only on a row, so a
budget set up with no group of yours had no way to make one (the maintainer installed 1.5.0 and set
up with none: a blank Budget page). Setting up now needs one; a budget without any (all deleted, or
set up before) has the Budget page's Add a group, which is add_group with its first category, one
undo step. Deleting the last one isn't refused: that empty state is the way back. Made-up data only."""

from service import NEED_A_CATEGORY

from helpers import bank_csv, call, write


def refused(app, request, *args):
    result = app.dispatch(request, list(args))
    assert not result["ok"]
    return result["error"]


def own_groups(app):
    return [g for g in call(app, "month", "2026-11")["groups"] if g["role"] == "normal"]


def test_setting_up_needs_a_category_of_yours(app):
    assert refused(app, "finish_onboarding", "2026-11") == NEED_A_CATEGORY
    boot = call(app, "bootstrap")
    assert not boot["onboarded"] and boot["budget_start"] is None  # nothing of it happened

    # The app's own categories aren't yours: a file's interest makes Income, a fee Interest & Fees.
    path = write(app.test_downloads, "Chequing.CSV", bank_csv([
        ("11/26/2026", "INTEREST PAID", "INTEREST PAID", "1.25"),
        ("11/27/2026", "MONTHLY ACCOUNT FEE", "MONTHLY ACCOUNT FEE", "-4.00")]))
    call(app, "import_files", [str(path)])
    assert {g["role"] for g in call(app, "categories")} == {"income", "debt"}
    assert refused(app, "finish_onboarding", "2026-11") == NEED_A_CATEGORY

    # Nor is an empty group, or one whose only category is hidden.
    gid = call(app, "add_group", "Everyday")
    assert refused(app, "finish_onboarding", "2026-11") == NEED_A_CATEGORY
    food = call(app, "add_category", gid, "Food")
    call(app, "set_category_hidden", food, True)
    assert refused(app, "finish_onboarding", "2026-11") == NEED_A_CATEGORY

    call(app, "set_category_hidden", food, False)
    boot = call(app, "finish_onboarding", "2026-11")
    assert boot["onboarded"] and boot["budget_start"] == "2026-11"


def test_one_category_is_enough(app):
    call(app, "add_group", "Everyday", None, True)  # what onboarding's Add a group… makes
    assert call(app, "finish_onboarding", "2026-11")["onboarded"]


def test_the_starter_set_is_enough(app):
    call(app, "use_starter_categories")
    assert call(app, "finish_onboarding", "2026-11")["onboarded"]


def test_deleting_back_to_none_leaves_the_budget_page_a_way_to_make_one(app):
    """Deleting the last category, then its group, isn't refused (CLAUDE.md's rules for deleting
    stay as they are): the Budget page shows its empty state, whose Add a group makes a group with
    its "New Spending Category" in one step that undoes to none again."""
    gid = call(app, "add_group", "Everyday", None, True)
    call(app, "finish_onboarding", "2026-11")
    first = next(g for g in call(app, "categories") if g["id"] == gid)["categories"][0]["id"]
    call(app, "delete_category", first)
    call(app, "delete_group", gid)
    assert own_groups(app) == []

    bills = call(app, "add_group", "Bills", None, True)
    assert [(g["name"], [c["name"] for c in g["categories"]]) for g in own_groups(app)] == [("Bills", ["New Spending Category"])]
    step = call(app, "undo_step")
    assert (step["label"], step["big"], step["undoes"]) == ("Add group Bills", True, "Bills and its category are deleted.")
    call(app, "undo", step["step"])
    assert own_groups(app) == [] and all(g["id"] != bills for g in call(app, "categories"))


def test_the_first_group_goes_above_debt_payments(app):
    """With a card, Debt Payments is on the Budget page: the empty state is above it, and so is the
    group its Add a group makes (before the first group there is)."""
    call(app, "add_account", "Sample Card", "credit_card", -12000, "2026-11-01")
    debt = next(g["id"] for g in call(app, "month", "2026-11")["groups"] if g["role"] == "debt")
    assert own_groups(app) == []
    call(app, "add_group", "Everyday", debt, True)
    assert [g["role"] for g in call(app, "month", "2026-11")["groups"]] == ["normal", "debt"]
