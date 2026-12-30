# SPDX-License-Identifier: GPL-3.0-only
"""Static checks on the page: every button action has code that handles it.

A button the click handler doesn't recognise does nothing at all when clicked, with no
error anywhere (the suggestion chips once did exactly that), so check it here.
"""

import json
import re
import shutil
import subprocess
import unicodedata
from pathlib import Path

import pytest

from banks import SUGGESTED

PAGE = (Path(__file__).resolve().parents[2] / "Application Files" / "index.html").read_text(encoding="utf-8")


# ── text from files and banks is never put in the page as HTML ─────────────────

_TEXT_FIELDS = re.compile(r"\b(filename|account_name|payee_name|raw_name|raw_memo|error|note|results|reason|memo|"
                          r"subscription_name|category_name|transfer_account_name|bank_category|name)\b")


def _skip_literal(js, i):
    """If a string, comment or regex literal starts at js[i], the index after it, else None."""
    c = js[i]
    if c in "'\"":
        j = i + 1
        while js[j] != c:
            j += 2 if js[j] == "\\" else 1
        return j + 1
    if js.startswith("//", i):
        return js.index("\n", i)
    if js.startswith("/*", i):
        return js.index("*/", i) + 2
    if c == "/":  # a regex literal, if what comes before can't end an expression
        before = js[:i].rstrip()[-1:]
        if before == "" or before in "(,=:[!&|?{};+-*%<>~^":
            j, in_class = i + 1, False
            while in_class or js[j] != "/":
                if js[j] == "\\":
                    j += 1
                elif js[j] == "[":
                    in_class = True
                elif js[j] == "]":
                    in_class = False
                j += 1
            return j + 1
    return None


def _parse_template(js, i):
    """(index after the closing backtick, (static text, [expressions])) for a template
    literal whose opening backtick is just before js[i]. An expression is (offset, its text
    with nested templates blanked, [nested templates])."""
    static, exprs = [], []
    while js[i] != "`":
        if js[i] == "\\":
            static.append(js[i:i + 2])
            i += 2
        elif js.startswith("${", i):
            start, depth, i, text, nested = i, 1, i + 2, [], []
            while True:
                c = js[i]
                if c == "`":
                    i, t = _parse_template(js, i + 1)
                    nested.append(t)
                    text.append("``")
                    continue
                skip = _skip_literal(js, i)
                if skip is not None:
                    text.append(js[i:skip])
                    i = skip
                    continue
                depth += (c == "{") - (c == "}")
                i += 1
                if depth == 0:
                    break
                text.append(c)
            exprs.append((start, "".join(text), nested))
        else:
            static.append(js[i])
            i += 1
    return i + 1, ("".join(static), exprs)


def _templates(js):
    """Every top-level template literal in the page's script."""
    found, i = [], 0
    while i < len(js):
        if js[i] == "`":
            i, t = _parse_template(js, i + 1)
            found.append(t)
            continue
        skip = _skip_literal(js, i)
        i = i + 1 if skip is None else skip
    return found


def _top_level(text):
    """(index, character) for each character of `text` outside brackets and literals."""
    depth, i = 0, 0
    while i < len(text):
        skip = _skip_literal(text, i)
        if skip is not None:
            i = skip
            continue
        c = text[i]
        if c in ")]}":
            depth -= 1
        if depth == 0:
            yield i, c
        if c in "([{":
            depth += 1
        i += 1


def _after_condition(item):
    """What a conditional can print: `a && b ? c : d` prints c or d, and `a && b` prints b."""
    ternary = last_and = None
    for i, c in _top_level(item):
        if ternary is None and c == "?" and item[i + 1:i + 2] not in (".", "?") and item[i - 1:i] != "?":
            ternary = i + 1
        elif ternary is None and item.startswith("&&", i):
            last_and = i + 2
    if ternary is not None:
        return item[ternary:]
    return item[last_and:] if last_and is not None else item


def _printed(expr):
    """The part of an expression whose value can reach the page: inside every bracket and at
    every comma, only what follows the condition."""
    flat, i = [], 0
    while i < len(expr):
        skip = _skip_literal(expr, i)
        if skip is not None:
            flat.append(expr[i:skip])
            i = skip
        elif expr[i] in "([{":
            depth, j = 1, i + 1
            while depth:
                skip = _skip_literal(expr, j)
                if skip is not None:
                    j = skip
                    continue
                depth += (expr[j] in "([{") - (expr[j] in ")]}")
                j += 1
            flat.append(expr[i] + _printed(expr[i + 1:j - 1]) + expr[j - 1])
            i = j
        else:
            flat.append(expr[i])
            i += 1
    flat = "".join(flat)
    cuts = [0] + [i + 1 for i, c in _top_level(flat) if c == ","] + [len(flat) + 1]
    return ",".join(_after_condition(flat[a:b - 1]) for a, b in zip(cuts, cuts[1:]))


def _without_esc(expr):
    """What of the expression can reach the page unescaped: its esc(…) calls are cut out,
    and so is what's only tested."""
    while True:
        m = re.search(r"\besc\(", expr)
        if not m:
            break
        depth, j = 1, m.end()
        while depth:
            skip = _skip_literal(expr, j)
            if skip is not None:
                j = skip
                continue
            depth += (expr[j] == "(") - (expr[j] == ")")
            j += 1
        expr = expr[:m.start()] + " " + expr[j:]
    return _printed(expr)


def _unescaped_text(templates, in_html=False):
    """Interpolations of a text field, without esc(), in a template that is HTML (it has a
    tag in it, or it's inside one that does)."""
    bad = []
    for static, exprs in templates:
        html = in_html or bool(re.search(r"<[a-zA-Z/]", static))
        for _, text, nested in exprs:
            if html and _TEXT_FIELDS.search(_without_esc(text)):
                bad.append(text.strip())
            bad += _unescaped_text(nested, html)
    return bad


def test_text_from_files_and_banks_is_escaped_before_it_becomes_html():
    """Issue #46: a file name, an import error ("Not an amount: '<cell>'"), a payee, a memo or
    a note can hold <img onerror=…>. Every interpolation of one in an HTML template goes
    through esc() (toasts and dialog titles are set as text, so they don't need it)."""
    templates = _templates(PAGE[PAGE.index("<script>"):PAGE.rindex("</script>")])
    assert sum(len(e) for _, e in templates) > 500  # the scan found the page's templates
    assert _unescaped_text(templates) == []


def test_the_escape_check_sees_what_it_should():
    html = _templates("const a = `<b>${ob.results}</b>`; const b = `<b>${esc(ob.results)}</b>`; "
                      "const c = `<b>${x.note ? `<i>${x.note}</i>` : ''}</b>`; const d = `${r.filename} 1`; "
                      "const e = `<td>${t.payee_name || t.raw_name}${t.note ? ` ${esc(t.note)}` : ''}</td>`; "
                      "const f = `<td>${t.note ? ` ${t.note}` : ''}${/['\"]/.test(a) ? '' : esc(t.name)}</td>`;")
    assert _unescaped_text(html) == ["ob.results", "x.note", "t.payee_name || t.raw_name", "t.note"]


def test_every_action_name_is_handled():
    acts = set(re.findall(r'data-act="([a-z-]+)"', PAGE))
    assert acts, "no actions found"
    unhandled = [a for a in acts if f"act === '{a}'" not in PAGE]
    assert unhandled == []


def test_clickable_data_attributes_are_listened_for():
    """Attributes that make a button do something must appear in a click selector."""
    on_buttons = set(re.findall(r'<button[^>]*?\b(data-[a-z-]+)=', PAGE))
    carry_values = {"data-id", "data-index", "data-i", "data-dir", "data-yes", "data-kind", "data-account",
                    "data-sub", "data-what", "data-amount", "data-group", "data-import", "data-payee", "data-on",
                    "data-hidden", "data-cat", "data-into"}  # read by the handler of the button's action, not clicked on
    selectors = " ".join(re.findall(r"closest\('([^']+)'\)", PAGE))
    handled_elsewhere = {"data-month", "data-theme-set", "data-confirm", "data-hide-cat",
                         "data-delete-cat", "data-delete-group", "data-split-cat", "data-split-del",
                         "data-split-add"}  # dataset checks in their own handlers
    missing = [a for a in on_buttons - carry_values - handled_elsewhere if f"[{a}" not in selectors]
    assert missing == []
    for attribute in handled_elsewhere:
        camel = re.sub(r"-([a-z])", lambda m: m.group(1).upper(), attribute[5:])
        assert f"dataset.{camel}" in PAGE or f"[{attribute}" in selectors, attribute


def test_suggestion_chips_file_the_card_when_clicked():
    assert re.search(r"closest\('\[data-act\], #main \[data-pick\]'\)", PAGE)
    assert "btn.dataset.pick" in PAGE


def test_a_categorys_monthly_amount_is_called_budgeted():
    """The maintainer's word for it is Budgeted, never "Each month"."""
    assert "Each month" not in PAGE
    assert '<th class="r">Budgeted</th><th class="r">Assigned</th>' in PAGE
    assert "Monthly Budgeted Amount" in PAGE and "data-copy-budget" in PAGE and "data-copy-spent" in PAGE


def test_a_card_payment_row_sets_aside_what_you_owe_and_has_no_left_arrow():
    """Issue #166: a card's payment category has no ← (its Spent is card spending set aside
    less payments, not what it needs), and its → adds what isn't set aside yet, the Assigned
    figures.py worked out. Ordinary categories keep both arrows. Runs the page's own code in Node."""
    parts = [re.search(r"^const money = .*?^};$", PAGE, re.S | re.M).group(0)]
    parts += [re.search(rf"^const {name} = [^\n]*$", PAGE, re.M).group(0) for name in ("esc", "moneyPlain", "moneyOrBlank")]
    parts += [re.search(rf"^(async )?function {name}\(.*?^}}$", PAGE, re.S | re.M).group(0)
              for name in ("assignBox", "assignFromArrow")]
    rows = {
        # you owe $1,200.00, $300.00 set aside: → adds $900.00
        "short": {"id": 1, "debt_account_id": 7, "assigned": 10000, "activity": -45000, "available": 30000,
                  "owing": 120000, "owed_left": 90000, "owed_assigned": 100000, "monthly_budget": None},
        "covered": {"id": 2, "debt_account_id": 7, "assigned": 120000, "activity": -45000, "available": 120000,
                    "owing": 120000, "owed_left": 0, "owed_assigned": 120000, "monthly_budget": None},
        "overspent": {"id": 3, "debt_account_id": 7, "assigned": 0, "activity": -20000, "available": -20000,
                      "owing": 70000, "owed_left": 90000, "owed_assigned": 90000, "monthly_budget": None},
        "food": {"id": 4, "debt_account_id": None, "assigned": 10000, "activity": -15000, "available": -5000,
                 "monthly_budget": 20000},
    }
    script = "\n".join(parts) + f"""
const rows = {json.dumps(rows)};
const out = {{ html: Object.fromEntries(Object.entries(rows).map(([k, c]) => [k, assignBox(c)])), assigned: [] }};
const findCat = id => Object.values(rows).find(c => c.id === id);
const call = async (name, args) => out.assigned.push([name, ...args]);
const renderBudget = async () => {{}}, toast = () => {{}}, undoAction = null, shownMonth = () => '2026-10';
(async () => {{
  await assignFromArrow(1, 'owed');
  await assignFromArrow(2, 'owed');
  await assignFromArrow(4, 'spent');
  console.log(JSON.stringify(out));
}})();
"""
    got = _run_node(script)
    html = got["html"]
    assert 'data-copy-owed="1"' in html["short"] and 'title="Set aside what you owe, $900.00"' in html["short"]
    assert "data-copy-owed" not in html["covered"]
    assert 'title="Cover the overspending and set aside what you owe, $900.00"' in html["overspent"]
    for k in ("short", "covered", "overspent"):
        assert "data-copy-spent" not in html[k] and "data-copy-budget" not in html[k] and 'class="copy-gap"' in html[k]
    assert 'data-copy-budget="4"' in html["food"] and 'data-copy-spent="4"' in html["food"]
    assert "data-copy-owed" not in html["food"]
    assert got["assigned"] == [["set_assigned", "2026-10", 1, 100000], ["set_assigned", "2026-10", 4, 15000]]
    assert "e.target.closest('.btable [data-copy-owed]')" in PAGE  # the click reaches it


def test_amount_boxes_start_empty_and_redraws_keep_your_place():
    """An Assigned box with nothing in it is empty (0.00 is only its placeholder), clicking
    into an amount selects it, and redrawing the Budget page doesn't scroll it back up."""
    assert 'value="${moneyOrBlank(c.assigned)}" placeholder="0.00"' in PAGE
    assert "scrollIntoView({ inline: 'center'" not in PAGE  # it scrolled the page to the top
    assert "main.scrollTop = scrolled" in PAGE
    # selected on mouse-down, also in the box Return moved you to; a second click places the cursor
    assert "if (el === document.activeElement && el === clickedInto) return;" in PAGE


def test_used_categories_and_accounts_are_hidden_or_closed_not_deleted():
    """A category's ✕ (on every one you made) always asks: one never used is deleted, a
    used one can only be hidden. An empty group's ✕ asks too. An account's ✕ shows only
    for one never used; Edit… closes or reopens an account."""
    assert "${c.own ? NO_DELETE : `<button type=\"button\" class=\"icon-btn danger\" data-delete-cat=" in PAGE
    assert "It's never been used, so nothing else changes." in PAGE and "so it can't be deleted." in PAGE
    assert "(g.categories.length ? NO_DELETE : `<button type=\"button\" class=\"icon-btn danger\" data-delete-group=" in PAGE
    assert "Delete the group" in PAGE
    assert "${a.used ? '' : `<button class=\"icon-btn danger\" data-act=\"delete-account\"" in PAGE
    assert "label: 'Close account', value: 'close'" in PAGE and "label: 'Reopen account', value: 'reopen'" in PAGE
    assert "went back to the Inbox" not in PAGE


def test_the_inbox_groups_and_accepts_as_the_inbox_module_says():
    """Inbox.view gives each item its final group key and guess: the page has no
    exceptions of its own, and its calls are the module's (categorize, accept_all, recheck)."""
    assert "if (it.group) {" in PAGE and "filter(i => i.guess)" in PAGE
    assert "startsWith('Looks like a')" not in PAGE and "!i.similar_payee" not in PAGE
    for old in ("'approve'", "'approve_many'", "'refile'", "also_filed", "subscription_prompt"):
        assert old not in PAGE, old
    assert "call('categorize'" in PAGE and "call('accept_all'" in PAGE
    assert PAGE.count("if (r.question) ") >= 3  # "What's this for?" from the Inbox and the Transactions page


def test_amount_boxes_do_math():
    """Issue #28: in an Assigned box, +50 adds 50 to what's there (−, * and / too), and any
    amount box takes a sum. Elsewhere a leading minus is a negative amount. Runs the page's
    own parseMoney in Node, so it needs Node installed."""
    node = shutil.which("node")
    if not node:
        pytest.skip("needs Node")
    source = re.search(r"^const MAX_CENTS = [^\n]*$", PAGE, re.M).group(0) + "\n" + \
        re.search(r"^function parseMoney\(.*?^}$", PAGE, re.S | re.M).group(0)
    cases = [  # (typed, what the box had before, cents)
        ("120.00", None, 12000), ("1,234.56", None, 123456), ("$45", None, 4500), ("", None, None),
        ("-45", None, -4500), ("−45", None, -4500), ("+50", None, 5000), ("abc", None, "NaN"),
        ("120+35.50", None, 15550), ("3*45", None, 13500), ("300 / 4", None, 7500), ("(120+30)/2", None, 7500),
        ("100/3", None, 3333), ("1.005", None, 101), ("-0.004", None, 0),
        ("5/0", None, "NaN"), ("50+", None, "NaN"), ("(50", None, "NaN"), ("50)", None, "NaN"),
        ("+50", 12000, 17000), ("-20", 12000, 10000), ("−20", 12000, 10000), ("*2", 12000, 24000),
        ("/2", 12000, 6000), ("÷4", 12000, 3000), ("80", 12000, 8000), ("+10+5", 12000, 13500),
        ("-50", 0, -5000), ("+25.25", -1000, 1525),
        # Issue #69: a comma is only a thousands separator; 12,34 is no amount rather than $1,234.00
        ("12,34", None, "NaN"), ("1,234.56", None, 123456), ("1,234", None, 123400), ("1,23,4", None, "NaN"),
        ("1,234,567.89", None, 123456789), ("120,00+5", None, "NaN"), ("1,000+2,000", None, 300000),
        ("$1,234.56", None, 123456), ("-1,234.56", None, -123456),
        # ...and an amount has a ceiling: $1,000,000,000.00
        ("1000000000", None, 100000000000), ("1,000,000,000.01", None, "NaN"), ("90071992547409.93", None, "NaN"),
        ("-1000000000.01", None, "NaN"), ("999999999*2", None, "NaN"),
    ]
    script = (source + f"\nconsole.log(JSON.stringify({json.dumps(cases)}.map(([text, base]) => "
              "parseMoney(text, base === null ? undefined : base)).map(v => Number.isNaN(v) ? 'NaN' : v)));")
    got = json.loads(subprocess.run([node, "-e", script], capture_output=True, encoding="utf-8", check=True).stdout)
    assert [(text, base, value) for (text, base, _), value in zip(cases, got)] == cases


def _box_script(body):
    """Node script: the page's own amount-box helpers, a fake box, then `body`."""
    parts = [re.search(rf"^function {name}\(.*?^}}$", PAGE, re.S | re.M).group(0)
             for name in ("parseMoney", "putIn", "putBack", "noteBefore", "amountIn", "isMath")]
    parts += [re.search(rf"^const {name} = [^\n]*$", PAGE, re.M).group(0)
              for name in ("MAX_CENTS", "moneyPlain", "isRelative", "shownIn", "typedIn")]
    fake = """
function box(text, { relative = true } = {}) {  // an <input> the page drew with `text`
  return { value: text, defaultValue: text, dataset: {}, matches: s => relative && s === '[data-relative]' };
}
function focusIn(el) { noteBefore(el); }
function typeIn(el, text) { el.value = text; }
"""
    return "\n".join(parts) + fake + body


def _run_node(script):
    """What the script prints, as JSON. Node reads it from stdin: Windows allows a command line 32,767 characters,
    fewer than every suggested bank's file names take."""
    node = shutil.which("node")
    if not node:
        pytest.skip("needs Node")
    return json.loads(subprocess.run([node, "-"], input=script, capture_output=True, encoding="utf-8", check=True).stdout)


def test_a_negative_assigned_amount_is_an_amount_until_you_type():
    """Issue #45: an Assigned box drawn with -50.00 is an amount, not "subtract 50": clicking
    in and out, Tab, Escape or quitting leave it at -$50.00. Only text you typed is math."""
    got = _run_node(_box_script("""
const out = {};
let a = box('-50.00');                                   // untouched, never focused
out.untouched = [amountIn(a), isMath(a)];
a = box('-50.00'); focusIn(a);                           // clicked into, nothing typed
out.focused = [amountIn(a), isMath(a)];
a = box('-50.00'); focusIn(a); typeIn(a, '+10');
out.plus = amountIn(a);
a = box('-50.00'); focusIn(a); typeIn(a, '-10');
out.minus = amountIn(a);
a = box('-50.00'); focusIn(a); typeIn(a, '-10'); putBack(a);
out.escape = [a.value, amountIn(a), isMath(a)];
a = box('-50.00'); focusIn(a); typeIn(a, '*2');
out.times = amountIn(a);
a = box(''); focusIn(a); typeIn(a, '-50');
out.empty = amountIn(a);
a = box('120.00'); focusIn(a); typeIn(a, '-20');
out.food = amountIn(a);
a = box('120.00'); focusIn(a); typeIn(a, '120+35.50');
out.sum = [amountIn(a), isMath(a)];
// the page puts a resolved amount in the box: a later pass starts from it
a = box('-50.00'); focusIn(a); typeIn(a, '+10'); putIn(a, moneyPlain(-4000), -4000); focusIn(a);
out.resolved = [amountIn(a), isMath(a)];
a = box('-40.00'); focusIn(a); typeIn(a, '-10');
out.resolvedThenMinus = amountIn(a);
console.log(JSON.stringify(out));
"""))
    assert got["untouched"] == [-5000, False]
    assert got["focused"] == [-5000, False]
    assert got["plus"] == -4000
    assert got["minus"] == -6000
    assert got["escape"] == ["-50.00", -5000, False]
    assert got["times"] == -10000
    assert got["empty"] == -5000
    assert got["food"] == 10000
    assert got["sum"] == [15550, True]
    assert got["resolved"] == [-4000, False]
    assert got["resolvedThenMinus"] == -5000


def test_use_puts_an_amount_in_the_budgeted_box_even_when_negative():
    """Issue #45: Use with a negative average (refunds make one) puts that amount in the
    Budgeted box. It isn't "take 12 off what was there"."""
    got = _run_node(_box_script("""
const budgeted = box('100.00'); focusIn(budgeted);
putIn(budgeted, moneyPlain(-1200), -1200);               // what the Use button does
const out = { used: [budgeted.value, amountIn(budgeted), isMath(budgeted)] };
const cleared = box('100.00'); focusIn(cleared);
putIn(cleared, '', 0);                                   // Clear
out.cleared = [cleared.value, amountIn(cleared)];
const plain = box('100.00', { relative: false }); typeIn(plain, '-45');
out.plain = amountIn(plain);
console.log(JSON.stringify(out));
"""))
    assert got["used"] == ["-12.00", -1200, False]
    assert got["cleared"] == ["", None]
    assert got["plain"] == -4500


def test_relative_boxes_and_escape():
    """Assigned, Budgeted and Assign money…'s Assign column work from what's in them;
    leaving a box with math in it shows the amount; Escape puts an Assigned box back."""
    assert 'data-assign="${c.id}" data-relative' in PAGE
    assert 'id="monthly-input"' in PAGE and re.search(r'id="monthly-input"[^>]*data-relative', PAGE)
    assert 'data-i="${i}" data-relative' in PAGE
    assert "const cents = amountIn(input);" in PAGE and "const cents = amountIn(monthlyInput);" in PAGE
    assert "amount: amountIn(el) || 0" in PAGE
    assert "amount: amountIn(b) || 0" in PAGE and "call('assign_left'" in PAGE  # Left over is Python's
    assert "putBack(e.target);" in PAGE


def test_categories_are_edited_on_the_budget_page():
    """No Edit categories… pop-up: categories are dragged (⋮⋮), added (+) and renamed (✎)
    on the Budget page, each group its own <tbody> so dragging one takes its categories
    along. Onboarding keeps its own list, bound to an element made each time it's drawn
    (bound to the shared pop-up, its handlers piled up and one Return added a category
    once per opening)."""
    assert "edit-categories" not in PAGE and "openCategoryEditor" not in PAGE
    assert '<tbody class="grp" data-group="${g.id}" data-role="${g.role}">' in PAGE
    for tool in ("data-drag-group", "data-drag-cat", "data-group-plus", "data-cat-plus", "data-group-pencil", "data-cat-pencil",
                 "data-group-x"):
        assert tool in PAGE, tool
    assert ".btable tr:hover .tool, .btable tr:focus-within .tool { opacity: 1; transition: none;" in PAGE  # the row you're on
    assert ".btable .tool { opacity: 0; transition: opacity .5s ease;" in PAGE  # fading over 0.5 s
    assert "nearTools" not in PAGE  # no reach around the pointer: too busy
    assert "beginDrag(e, { root: () => $('.btable'), redraw: renderBudget })" in PAGE
    assert "bindCategoryEditor($('#ob-cats'), " in PAGE and "body.dataset.bound" not in PAGE


def test_no_category_of_yours_always_has_a_way_forward():
    """+ is only on a Budget page row, so a budget with no group of yours had no way to make one
    (the maintainer set up 1.5.0 with none: a blank page). Onboarding's Continue stays and says why
    in a line under its list, with finish_onboarding's words, until there's a category of yours;
    the Budget page then shows an empty state whose Add a group makes one as + does, above Debt
    Payments if there is one; the category picker says where they're made."""
    import service
    assert f"const NEED_A_CATEGORY = '{service.NEED_A_CATEGORY}';" in PAGE
    assert "ob.needCategory = ob.step === 1 && !hasOwnCategory();" in PAGE and "if (!ob.needCategory) { ob.step += 1;" in PAGE
    assert '<p class="small neg" id="ob-need" style="margin:8px 0 0">${esc(NEED_A_CATEGORY)}</p>' in PAGE
    assert "$('#ob-need').hidden = !ob.needCategory;" in PAGE  # it goes as soon as there's one
    assert "ob.step = Math.max(0, ob.step - 1); ob.needCategory = false;" in PAGE  # Back still works
    empty = re.search(r"if \(!view\.groups\.some\(g => g\.role === 'normal'\)\) \{\s*bodies\.unshift\(`(.*?)`\);", PAGE, re.S)
    assert empty and re.findall(r'data-act="([a-z-]+)"', empty.group(1)) == ["first-group"]
    assert "else if (act === 'first-group') newGroupAbove(null);" in PAGE
    assert "call('add_group', [name, before, true])" in PAGE  # with its "New Spending Category", one undo step
    assert "if (!q && !hasOwnCategory()) html += '<div class=\"o faint\">Add your categories on the Budget page.</div>';" in PAGE


def test_a_category_of_yours_is_a_shown_one_in_a_group_of_yours():
    """What onboarding's Continue and the category picker look for, as finish_onboarding does:
    the app's own Income and Interest & Fees don't count, nor an empty group or hidden ones."""
    rule = _run_node(_js("hasOwnCategory") + """
const cases = {
  none: [],
  apps_own: [{ role: 'income', categories: [{ hidden: 0 }] }, { role: 'debt', categories: [{ hidden: 0 }] }],
  empty_group: [{ role: 'normal', categories: [] }],
  hidden_only: [{ role: 'normal', categories: [{ hidden: 1 }] }],
  one: [{ role: 'normal', categories: [] }, { role: 'normal', categories: [{ hidden: 1 }, { hidden: 0 }] }],
};
const state = {};
console.log(JSON.stringify(Object.fromEntries(Object.entries(cases).map(([k, v]) => { state.categories = v; return [k, hasOwnCategory()]; }))));
""")
    assert rule == {"none": False, "apps_own": False, "empty_group": False, "hidden_only": False, "one": True}


def test_keys_the_page_acts_on_are_marked_handled():
    """A key the page acts on calls preventDefault: otherwise the app's window (WebKit)
    passes it on, nothing takes it, and macOS plays its warning sound. It did for Escape
    closing the category pop-over."""
    lines = PAGE.splitlines()
    for i, line in enumerate(lines):
        if "key === 'Escape'" in line:
            assert "preventDefault" in " ".join(lines[i:i + 3]), f"line {i + 1}: {line.strip()}"


# ── the page on Windows (issue #185) ──────────────────────────────────────────

def _js(*names):
    """The page's own top-level `const NAME = …;` lines and `function NAME(…) {…}` blocks."""
    parts = []
    for name in names:
        found = re.search(rf"^const {name} = [^\n]*$", PAGE, re.M) or re.search(rf"^function {name}\(.*?^}}$", PAGE, re.S | re.M)
        assert found, name
        parts.append(found.group(0))
    return "\n".join(parts) + "\n"


def test_one_key_shortcuts_ignore_a_key_pressed_with_ctrl_alt_or_cmd():
    """The Inbox's one-key shortcuts are that key alone: Ctrl+S split the item, Ctrl+1 filed it.
    With Ctrl, Alt or ⌘ a key is another shortcut, but one typed with AltGr (which Windows reports
    as Ctrl+Alt) is a character, so it's the key. Shift is part of the key too: some layouts type
    / or the digits with it (French). Runs the page's own inboxKeys in Node."""
    assert "|| withModifier(e)) return;" in PAGE
    got = _run_node(_js("withModifier", "inboxKeys") + """
const calls = [];
const state = { page: 'inbox', blocks: [{ items: [1] }], inboxSel: 0 };
const chip = n => ({ dataset: { pick: String(n) } });
const card = {
  querySelector: s => s === '[data-pick]' ? chip(7) : { act: (s.match(/"(\\w+)"/) || [])[1], click: () => calls.push('other') },
  querySelectorAll: () => [chip(7), chip(8)],
};
const $ = () => card;
function markSelected() { calls.push('move'); }
function fileBlock(i, category) { calls.push('file ' + category); }
function inboxAction(button) { calls.push(button.act); }
function press(key, mods = {}) {
  calls.length = 0;
  let handled = false;
  inboxKeys({ key, ctrlKey: false, altKey: false, metaKey: false, shiftKey: false, ...mods, target: { closest: () => null },
              preventDefault: () => { handled = true; }, getModifierState: m => m === 'AltGraph' && !!mods.altGraph });
  return [calls.join(','), handled];
}
console.log(JSON.stringify({
  s: press('s'), ctrlS: press('s', { ctrlKey: true }), cmdS: press('s', { metaKey: true }), altS: press('s', { altKey: true }),
  t: press('t'), ctrlT: press('t', { ctrlKey: true }),
  one: press('1'), ctrlOne: press('1', { ctrlKey: true }), cmdTwo: press('2', { metaKey: true }),
  enter: press('Enter'), ctrlEnter: press('Enter', { ctrlKey: true }),
  j: press('j'), down: press('ArrowDown'), altDown: press('ArrowDown', { altKey: true }), cmdJ: press('j', { metaKey: true }),
  slash: press('/'), altGrSlash: press('/', { ctrlKey: true, altKey: true, altGraph: true }), ctrlAltSlash: press('/', { ctrlKey: true, altKey: true }),
  shiftSlash: press('/', { shiftKey: true }), shiftOne: press('1', { shiftKey: true }), shiftDown: press('ArrowDown', { shiftKey: true }),
  ctrlShiftSlash: press('/', { ctrlKey: true, shiftKey: true }),
}));
""")
    for key in ("ctrlS", "cmdS", "altS", "ctrlT", "ctrlOne", "cmdTwo", "ctrlEnter", "altDown", "cmdJ", "ctrlAltSlash", "ctrlShiftSlash"):
        assert got[key] == ["", False], key  # nothing done, and left to the window
    assert got["s"] == ["split", True] and got["t"] == ["transfer", True]
    assert got["one"] == ["file 7", True] and got["enter"] == ["file 7", True]
    assert got["j"] == ["move", True] and got["down"] == ["move", True]
    assert got["slash"] == ["other", True] and got["altGrSlash"] == ["other", True]
    assert got["shiftSlash"] == ["other", True] and got["shiftOne"] == ["file 7", True] and got["shiftDown"] == ["move", True]


def test_the_browsers_own_keys_dont_reach_the_window_on_windows():
    """F5 and Ctrl+R reloaded the page, losing what you were doing; printing, finding and zooming
    the page aren't the app's. On Windows only: on the Mac the window has none of them, and Ctrl+F
    and Ctrl+P move the cursor in a text box there. Editing keys and the app's own (Ctrl+Z) pass.
    On a layout that types no Latin letters, a letter is the one at the key's place (Ctrl+к is Ctrl+R)."""
    assert "if (onWindows()) keepBrowserKeysOut();" in PAGE
    assert "window.addEventListener('wheel', e => { if (e.ctrlKey) e.preventDefault(); }, { passive: false });" in PAGE
    got = _run_node(_js("BROWSER_KEYS", "BROWSER_CTRL_KEYS", "BROWSER_CTRL_CODES", "ctrlLetter", "browserKey") + """
const k = (key, code = '', mods = {}) => browserKey({ key, code, ctrlKey: false, altKey: false, metaKey: false, shiftKey: false, ...mods });
const ctrl = { ctrlKey: true };
console.log(JSON.stringify({
  kept: {
    F5: k('F5', 'F5'), ctrlF5: k('F5', 'F5', ctrl), ctrlR: k('r', 'KeyR', ctrl), hardReload: k('R', 'KeyR', { ctrlKey: true, shiftKey: true }),
    print: k('p', 'KeyP', ctrl), find: k('f', 'KeyF', ctrl), F3: k('F3', 'F3'), findNext: k('g', 'KeyG', ctrl), savePage: k('s', 'KeyS', ctrl),
    zoomIn: k('=', 'Equal', ctrl), zoomInPlus: k('+', 'Equal', { ctrlKey: true, shiftKey: true }), zoomInGerman: k('+', 'BracketRight', ctrl),
    zoomOut: k('-', 'Minus', ctrl), zoomOutPad: k('-', 'NumpadSubtract', ctrl), zoomReset: k('0', 'Digit0', ctrl), zoomResetFrench: k('à', 'Digit0', ctrl),
    back: k('ArrowLeft', 'ArrowLeft', { altKey: true }), forward: k('ArrowRight', 'ArrowRight', { altKey: true }), backKey: k('BrowserBack'),
    cyrillicReload: k('к', 'KeyR', ctrl), cyrillicFind: k('а', 'KeyF', ctrl), cyrillicPrint: k('з', 'KeyP', ctrl), greekReload: k('ρ', 'KeyR', ctrl),
    dvorakPrint: k('p', 'KeyR', ctrl), dvorakReload: k('r', 'KeyO', ctrl),  // a Latin layout goes by the letter, not its place
  },
  passed: {
    undo: k('z', 'KeyZ', ctrl), copy: k('c', 'KeyC', ctrl), paste: k('v', 'KeyV', ctrl), cut: k('x', 'KeyX', ctrl), all: k('a', 'KeyA', ctrl),
    r: k('r', 'KeyR'), zero: k('0', 'Digit0'), minus: k('-', 'Minus'), altGrBrace: k('}', 'Digit0', { ctrlKey: true, altKey: true }),
    ctrlAltR: k('r', 'KeyR', { ctrlKey: true, altKey: true }), cmdR: k('r', 'KeyR', { metaKey: true }), cmdF: k('f', 'KeyF', { metaKey: true }),
    left: k('ArrowLeft', 'ArrowLeft'), wordLeft: k('ArrowLeft', 'ArrowLeft', ctrl), tab: k('Tab', 'Tab'), enter: k('Enter', 'Enter'), escape: k('Escape', 'Escape'),
    cyrillicCopy: k('с', 'KeyC', ctrl), cyrillicUndo: k('я', 'KeyZ', ctrl), cyrillicR: k('к', 'KeyR'), dvorakAtF: k('u', 'KeyF', ctrl),
    noKey: browserKey({ code: '', ctrlKey: true, altKey: false, metaKey: false }),
  },
}));
""")
    assert [key for key, kept in got["kept"].items() if not kept] == []
    assert [key for key, kept in got["passed"].items() if kept] == []


_MAC_WORDS = re.compile(r"⌘|\bReturn\b|\bMacs?\b|macOS|Finder|Keychain|TextEdit")
_STRING = r"""('[^'\\]*(?:\\.[^'\\]*)*'|"[^"\\]*(?:\\.[^"\\]*)*"|`[^`\\]*(?:\\.[^`\\]*)*`)"""
_MAC_BRANCH = re.compile(rf"onWindows\(\) \? {_STRING} : {_STRING}")


def _mac_words_on_windows(page):
    """Lines (outside comments) with a Mac word that Windows would show: the page as it is on Windows,
    each `onWindows() ? '…' : '…'` read as its Windows branch."""
    page = re.sub(r"<!--.*?-->|/\*.*?\*/", "", page, flags=re.S)
    found = []
    for line in page.splitlines():
        code = _MAC_BRANCH.sub(lambda m: m.group(1), re.sub(r"(^|\s)//.*$", "", line))
        if _MAC_WORDS.search(code):
            found.append(line.strip())
    return found


def test_on_windows_the_page_never_mentions_the_mac():
    """Ctrl+Z and Enter on Windows, ⌘Z and Return on the Mac; never the Mac, Finder or the
    Keychain there. "On your Mac" is "on this computer" on both. A Mac word outside a comment
    is only ever the Mac's side of `onWindows() ? … : …`."""
    assert _mac_words_on_windows(PAGE) == []
    assert "on your Mac" not in PAGE and "on this computer" in PAGE
    assert "const undoKey = () => onWindows() ? 'Ctrl+Z' : '⌘Z';" in PAGE
    assert "const returnKey = () => onWindows() ? 'Enter' : 'Return';" in PAGE
    assert "press ${returnKey()}" in PAGE and "${undoKey()} undo" in PAGE
    # Windows' fonts only on Windows (Segoe UI Variable by the name WebView2 finds it); the Mac's as they were
    assert 'font: 13px/1.45 -apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", sans-serif;' in PAGE
    assert ':root[data-platform="windows"] body { font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif; }' in PAGE
    assert PAGE.count('"Segoe') == 2  # nowhere else
    assert re.search(r'--mono: [^;]*"Cascadia Mono", Consolas', PAGE)
    assert PAGE.count("ui-monospace") == 1  # every monospace text uses --mono


def test_the_mac_words_check_sees_what_it_should():
    """The check above reads a line as Windows shows it: only the Mac's branch may say a Mac word."""
    fine = ["const undoKey = () => onWindows() ? 'Ctrl+Z' : '⌘Z';",
            "toast(onWindows() ? `Saved` : `Saved in the Keychain`);",
            "// ⌘Z undoes it", "/* on the Mac */ x()", "<!-- the Mac's -->"]
    caught = ["toast((onWindows() ? 'a' : 'b') + ' in Finder');",
              "toast(onWindows() ? 'Open it in Finder' : 'Open it');",
              "toast(onWindows() ? 'a' : 'b'); toast('Press Return');",
              "x = 'on your Mac';", "help(`⌘Z undo`);", "x = onWindows() && 'Keychain';"]
    assert _mac_words_on_windows("\n".join(fine)) == []
    assert _mac_words_on_windows("\n".join(caught)) == caught


def test_tab_goes_from_box_to_box_on_the_budget_page():
    """WebKit leaves buttons out of the Tab order and WebView2 doesn't: the row tools (+, ✎, ✕)
    and the arrows by an Assigned box are out of it, so Tab goes from Assigned box to Assigned box
    on Windows too, as the help under the table says."""
    for tool in ("data-group-plus", "data-group-pencil", "data-group-x", "data-cat-plus", "data-cat-pencil",
                 "data-copy-owed", "data-copy-budget", "data-copy-spent"):
        drawn = re.findall(rf'<button [^>]*{tool}="[^"]*"[^>]*>', PAGE)
        assert drawn and all('tabindex="-1"' in b for b in drawn), tool



def test_quitting_saves_what_you_are_typing_and_asks_only_when_it_cant():
    """The close button and ⌘Q don't ask "Quit?": the page saves the box you're in, and
    asks only about a pop-up with changes or an entry that can't be saved."""
    main = (Path(__file__).resolve().parents[2] / "Application Files" / "main.py").read_text(encoding="utf-8")
    assert "NSAlert" not in main and "Quit {APP_NAME}?" not in main
    assert "window.quitRequested" in main and "def quit(self)" in main and "def asking_before_quit(self)" in main
    assert "window.quitRequested = () =>" in PAGE
    # "finish", not "save": nothing suggests what isn't asked about might not be saved
    assert "You need to finish this before quitting" in PAGE and "${esc(d.quitCheck.label)} and quit" in PAGE
    for label in ("Keep editing", "Quit anyway", "Go back"):
        assert label in PAGE, label
    # a refused name stays in its box to fix, rather than going back
    assert "input.commitTyping = () => finish('enter')" in PAGE and "nameInput.commitTyping = () => saveName(true)" in PAGE
    # a pop-up without changes doesn't ask; a category picked counts as a change
    assert "fields() !== opened" in PAGE and "openDialog.dataset.picked = '1'" in PAGE
    # call() and tryCall() are tracked, so quitting waits for their answers
    assert "await track(api.call(" in PAGE and "await track(window.pywebview.api.call(" in PAGE


def test_an_imports_errors_and_skipped_accounts_are_toasted():
    """Issue #76: a dropped file's errors show in its toast (they used to show nothing); from Downloads only a file
    in another currency does, with Open Inbox, where it waits (#47: the others are logged and skipped); an account
    left out of a file for its currency is in the file's toast. Runs the page's own code in Node."""
    parts = [re.search(rf"^const {name} = [^\n]*$", PAGE, re.M).group(0) for name in ("plural", "balanceNotes", "skippedNote")]
    parts += [re.search(rf"^function {name}\(.*?^}}$", PAGE, re.S | re.M).group(0) for name in ("importMessage", "summarizeImport")]
    refused = {"filename": "Savings USD.qfx", "error": "This file is in USD; your budget is in CAD.", "currency": "USD",
               "budget": "CAD", "path": "/x/Savings USD.qfx"}
    unreadable = {"filename": "notes.csv", "error": "This doesn't look like a bank file: no column of dates and amounts."}
    rbc = {"filename": "RBC.csv", "account_name": "RBC Chequing", "added": 12, "duplicates": 0, "balance_note": ""}
    skipped = {"filename": "RBC.csv", "account": "RBC US Dollar ••5678", "currency": "USD", "budget": "CAD"}
    payloads = {
        "dropped": {"results": [], "errors": [refused, unreadable], "counts": {"inbox": 0}},
        "auto": {"auto": True, "results": [], "errors": [refused, unreadable], "counts": {"inbox": 1}},
        "auto_unreadable": {"auto": True, "results": [], "errors": [unreadable], "counts": {"inbox": 0}},
        "skipped": {"results": [rbc], "errors": [], "skipped": [skipped], "counts": {"inbox": 0}},
        # dropped beside a file that asked "new account?": what the first import said comes with the pop-up's outcome
        "carried": {"results": [rbc], "errors": [], "counts": {"inbox": 0},
                    "before": {"text": "Savings USD.qfx: This file is in USD; your budget is in CAD.", "error": True}},
    }
    script = "\n".join(parts) + f"""
const payloads = {json.dumps(payloads)};
const out = Object.fromEntries(Object.entries(payloads).map(([k, p]) => [k, importMessage(p)]));
out.summary = summarizeImport(payloads.skipped);
console.log(JSON.stringify(out));
"""
    got = _run_node(script)
    assert got["dropped"] == {"text": "Savings USD.qfx: This file is in USD; your budget is in CAD. · notes.csv: This "
                                      "doesn't look like a bank file: no column of dates and amounts.", "error": True}
    assert got["auto"] == {"text": "Savings USD.qfx is in USD; your budget is in CAD.", "inbox": True}
    assert got["auto_unreadable"] is None
    assert got["skipped"]["text"] == "Imported 12 new transactions from RBC.csv · RBC US Dollar ••5678 skipped: it's in " \
                                     "USD; your budget is in CAD"
    assert got["summary"] == "RBC.csv: 12 new · RBC US Dollar ••5678 skipped: it's in USD; your budget is in CAD"
    assert got["carried"] == {"text": "Savings USD.qfx: This file is in USD; your budget is in CAD. · Imported 12 new "
                                      "transactions from RBC.csv", "error": True}
    assert "const message = importMessage(payload);" in PAGE  # what appEvent('imported') shows
    assert "setupFiles(waiting, message);" in PAGE  # a dropped file's: after its pop-ups, not hidden under them


def test_a_file_in_another_currency_waits_in_the_inbox_with_dont_import():
    notice = re.search(r"f\.needs === 'currency' \? `(.*?)` :", PAGE, re.S).group(1)
    assert "<b>${esc(f.filename)}</b> is in ${esc(f.currency)}; your budget is in ${esc(f.budget)}." in notice
    assert re.findall(r'data-act="([a-z-]+)"', notice) == ["ignore-file"] and "Don't import" in notice
    assert "act === 'ignore-file'" in PAGE


def test_every_onboarding_action_is_handled():
    """Every data-ob button does something in onboardingAction (issue #212 added the AI assistant's)."""
    acts = set(re.findall(r'data-ob="([a-z-]+)"', PAGE))
    assert {"way-export", "ai-yes", "ai-no", "ai-notice", "ai-open", "ai-copy", "ai-copy-problems", "ai-skip",
            "ai-back", "files-back", "step", "export-back", "export-rescan", "export-bring", "ai-choose"} <= acts
    assert [a for a in acts if f"a === '{a}'" not in PAGE] == []


def test_the_ai_assistants_two_screens_say_what_the_issue_says():
    for words in ("Coming from another budgeting app?", "YNAB or Actual Budget",
                  "Bring your categories, amounts and payees over from its export.", "Another app or a spreadsheet",
                  "Bring your categories and amounts over with an AI assistant, like Claude.", "No, start from scratch",
                  "YNAB's export doesn't have your targets. To bring them over as Budgeted, use an AI assistant instead.",
                  "Use an AI assistant", "Bring your budget over from YNAB or Actual Budget",
                  "Download your old budget's export: in YNAB, your plan's name → Export Plan; in Actual, Settings → Export "
                  "data. It shows below once it's in Downloads, or drop it on this window.", "No export in Downloads yet",
                  "Bring it over",
                  "Bring your budget over with an AI assistant", "No bank files in Downloads yet",
                  "1. Open an AI assistant that can work with files on this computer, like Claude.",
                  "2. Give your AI access to edit this folder:", "3. Paste this in:", "Copy for your assistant", "Waiting for your assistant…",
                  "What you share with your AI assistant goes to the company that makes it. It only needs your categories "
                  "and amounts: never share account numbers or passwords."):
        assert words in PAGE, words
    assert "document.execCommand('copy')" in PAGE and "navigator.clipboard.writeText" in PAGE
    assert "window.pywebview.api.call('copy_text', [text])" in PAGE  # the computer's clipboard, last


def test_an_export_that_teaches_nothing_says_why_and_a_setup_files_toast_has_undo():
    assert "for categories you don't have" in PAGE
    assert "saidWithUndo(look.message);" in PAGE  # a notice on 1. Files, and the toast with Undo


def test_learnt_0_isnt_said_and_one_files_is_bank_files_only():
    assert "if (r.learnt) parts.push(learntText(r.learnt, r.rechecked));" in PAGE and "learnt ${plural(r.learnt.examples" not in PAGE
    assert "Coming from YNAB or Actual Budget? Drop its export here too" not in PAGE  # the export has its own screen
    assert "Your old budget" not in PAGE


def test_the_steps_bar_goes_back_only_to_steps_reached():
    """Only a dot before the current step is clickable: each step's Continue does work (imports, balances)."""
    assert "${steps.map((s, i) => i < ob.step" in PAGE and 'data-ob="step" data-step="${i}"' in PAGE
    assert "ob.step = Math.min(ob.step, Number(btn.dataset.step)); ob.needCategory = false;" in PAGE
    assert '<button class="btn" data-ob="files-back">Back</button>' in PAGE  # always there: it asks once something came over


def test_back_after_something_came_over_asks_before_starting_over():
    assert "title: 'Start over?'" in PAGE and "await call('start_over');" in PAGE
    assert "is removed: its categories, amounts and the payees it taught. Your bank files stay." in PAGE
    # red, as Delete is; the toast has Undo and the question screen says it too
    assert "{ label: 'Keep it', value: 'keep' }, { label: 'Start over', value: 'over', danger: true }" in PAGE
    assert "saidWithUndo(`Removed what came over from ${from}.`);" in PAGE


def test_the_export_screen_has_a_radio_per_export_and_waits_for_a_pick():
    assert 'type="radio" name="ob-old" data-old="${i}"' in PAGE and 'data-old=""' not in PAGE  # no None
    assert "const chosen = old.length === 1 ? old[0].i : null;" in PAGE
    assert "data-ob=\"export-bring\" ${chosen === null ? 'disabled' : ''}" in PAGE
    assert "importAsking(ob.files.files[Number(picked.dataset.old)].paths)" in PAGE  # a loose YNAB pair together


def test_replacing_categories_of_yours_asks_first():
    assert "`Use ${source}'s categories?`" in PAGE and "'Use your setup file\\'s categories?'" in PAGE
    assert "Your budget has categories already." in PAGE and "replace them, with their amounts. Your bank files stay." in PAGE
    assert "{ label: 'Keep mine', value: 'keep' }" in PAGE
    assert "if (payload.ask_replace) {" in PAGE and "if (look.state === 'replace'" in PAGE


def test_a_file_dropped_while_setting_up_redraws_its_step():
    assert "if (!$('#onboard').hidden && !ob.ai && !payload.auto) {" in PAGE


def test_the_page_script_parses():
    """A brace left out once stopped every page (the third round of #212): node reads the whole script."""
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node isn't installed")
    script = "\n".join(re.findall(r"<script>([\s\S]*?)</script>", PAGE))
    subprocess.run([node, "-e", "new Function(require('fs').readFileSync(0, 'utf8'))"], input=script, text=True,
                   check=True)


def test_closing_the_setup_files_question_is_not_now():
    """✕ once asked again every 3 seconds: now that file waits with a line and Choose…, and a changed one asks."""
    assert "ob.declined = look.signature; ob.aiLook = look;" in PAGE
    assert "if (look.signature === ob.declined) {" in PAGE
    assert "Your setup file is ready. Its categories would replace yours." in PAGE
    assert '<span class="spacer"></span><button class="btn small" data-ob="ai-choose">Choose…</button>' in PAGE



def test_an_export_dropped_on_the_new_screens_is_bring_it_over():
    """#212's validation: a drop on the question, the export screen or the AI screen brought the categories over and
    stayed put. Now it moves on to 1. Files with a toast that has Undo (the drop's step), the AI folder to the Trash."""
    assert "if (!$('#onboard').hidden && payload.learnt && ['ask', 'export', 'wait'].includes(ob.ai) && !payload.auto) {" in PAGE
    assert "if (ob.ai === 'wait') call('skip_setup_with_ai');" in PAGE
    assert "lastStep = 'step' in payload ? payload.step : null;" in PAGE


def test_choose_files_asks_before_replacing_categories_of_yours():
    assert "let r = await call('choose_and_import');\n    if (r && r.ask_replace) {" in PAGE


def test_closing_use_their_categories_keeps_the_pick():
    assert "if (!r) { btn.disabled = false; btn.textContent = 'Bring it over'; return; }" in PAGE


def test_the_new_screens_buttons_sit_where_setups_others_do():
    # The AI screen: Back first at the bottom left, Skip plain on the right; no "Waiting…" while the ready line shows
    assert '<div class="row" style="margin-top:16px"><button class="btn" data-ob="ai-back">Back</button>' in PAGE
    assert "${look.state === 'replace' ? '' : '<span class=\"muted\">Waiting for your assistant…</span>'}" in PAGE
    # The export screen: Look again in the bottom row beside Back, always
    assert ('<button class="btn" data-ob="export-back">Back</button><button class="btn" data-ob="export-rescan">'
            'Look again</button>') in PAGE
    # Buttons inside notices are small, at the right
    assert '<span class="spacer"></span><button class="btn small" data-ob="ai-copy-problems">' in PAGE


def test_one_files_says_continue_unless_a_ticked_file_will_be_imported_and_tags_qfx():
    assert "!f.already_imported && !f.refused && !f.needs_setup) ? 'Import and continue' : 'Continue'" in PAGE
    assert "$$('input[data-file]', root).some(b => b.checked) ? 'Import and continue' : 'Continue'" in PAGE
    assert "({ '.qfx': 'QFX', '.qbo': 'QBO' })" in PAGE


def test_what_an_export_did_counts_payees_and_says_keep_mine():
    """#212's validation, part 2: payees learnt, each once, never "learnt 0 examples from <zip>"."""
    got = _run_node(_js("plural", "learntText") + """
const cases = [
  { brought: 'Brought over 2 category groups, 5 categories and 3 months of amounts from YNAB', payees: 12 },
  { brought: 'Brought over 1 category group, 1 category and 1 month of amounts from YNAB', payees: 0 },
  { kept: true, payees: 12, source: 'YNAB', skipped: 40 },
  { kept: true, payees: 0, source: 'YNAB' },
  { payees: 1, source: 'Actual Budget' },
  { payees: 0, source: 'YNAB' },
  { payees: 3, source: 'YNAB', skipped: 2 },
];
console.log(JSON.stringify(cases.map(c => learntText(c))));
""")
    assert got == ["Brought over 2 category groups, 5 categories and 3 months of amounts from YNAB · learnt 12 payees",
                   "Brought over 1 category group, 1 category and 1 month of amounts from YNAB",
                   "Kept your categories · learnt 12 payees from YNAB", "Kept your categories",
                   "Learnt 1 payee from Actual Budget", "Nothing new to learn from YNAB",
                   "Learnt 3 payees from YNAB · 2 rows for categories you don't have"]


def test_step_4_says_when_the_old_budgets_assigned_amounts_go_in():
    """The first of the old budget's months at or after the start (service._assign_brought_over's F)."""
    got = _run_node(_js("monthLong", "assignedFrom") + """
const os = { brought_from: 'YNAB', brought_months: ['2026-10', '2026-11', '2026-12'], current: '2026-12' };
console.log(JSON.stringify([assignedFrom(os, '2026-09'), assignedFrom(os, '2026-11'), assignedFrom(os, '2026-12'),
  assignedFrom({ ...os, brought_months: ['2026-10'] }, '2026-11'), assignedFrom({ brought_from: null, brought_months: [] }, '2026-11'),
  assignedFrom({ brought_from: 'YNAB', brought_months: [], current: '2026-12' }, '2026-11'),
  assignedFrom({ ...os, brought_from: 'Spreadsheet' }, '2026-09'), assignedFrom({ ...os, brought_from: ' actual ' }, '2026-09'),
  assignedFrom({ ...os, brought_from: 'You Need A Budget' }, '2026-09')]));
""")
    assert got == ["YNAB's Assigned amounts go in from October 2026 on.",
                   "YNAB's Assigned amounts go in from November 2026 on.",
                   "YNAB's Assigned amounts go in from this month on.", "", "", "",
                   "The Assigned amounts brought over go in from October 2026 on.",
                   "Actual Budget's Assigned amounts go in from October 2026 on.",
                   "YNAB's Assigned amounts go in from October 2026 on."]
    assert "line.textContent = assignedFrom(ob.os, ob.start); line.hidden = !line.textContent;" in PAGE


def test_a_step_says_what_it_did_once():
    """One rule for results: a notice on the screen you land on, and a toast too only with Undo (#212's validation)."""
    assert "function saidWithUndo(text) {\n  ob.results = text;\n  if (lastStep !== null) toast(text, { long: true, action: undoAction });" in PAGE
    assert "toast(ob.results" not in PAGE and "toast(said" not in PAGE
    # Import and continue: on 2. Your categories, which shows it
    assert "saidWithUndo(summarizeImport(await call('import_files', [paths])));" in PAGE
    assert "ob.results = 'Kept your categories';" in PAGE  # Keep mine on a setup file


def test_no_start_from_scratch_says_choose_like_the_other_rows():
    assert '<button class="btn" data-ob="ai-no">Choose</button>' in PAGE
    assert "'Use your setup file\\'s categories'" in PAGE and "'Your setup file\\'s'" in PAGE


def test_every_setup_screen_shows_what_a_drop_did():
    """A file dropped while setting up says so in a notice (ob.results), not a toast: every screen draws it, or a drop
    on 3. Balances or 4. Start said nothing (the review of #212's validation, part 2)."""
    start = PAGE.index("async function renderOnboarding() {")
    body = PAGE[start:PAGE.index("  root.innerHTML = `<div class=\"inner\">${head}${body}</div>`;", start)]
    screens = re.split(r"\n  (?:if|\} else if|\} else) ", body)[1:]
    named = {re.search(r"<h3>([^<]+)</h3>", s).group(1): s for s in screens if "<h3>" in s}
    for title in ("Coming from another budgeting app?", "Bring your budget over from YNAB or Actual Budget",
                  "1. Bring in your bank files", "2. Your categories", "3. Balances", "4. When should the budget start?"):
        assert "esc(ob.results)" in named[title], title


def test_every_screen_change_in_setup_clears_or_sets_the_notice():
    """The second pass of #212: a drop's notice on 3. Balances carried over to 4. Start. Each action that moves to
    another screen sets ob.results (saidWithUndo) or clears it, on its line or just before."""
    start = PAGE.index("async function onboardingAction(btn) {")
    lines = PAGE[start:PAGE.index("\n}\n", start)].splitlines()
    for i, line in enumerate(lines):
        if re.search(r"ob\.(step|ai) = (?!=)", line):
            near = " ".join(lines[max(0, i - 6):i + 2])
            assert "ob.results" in near or "saidWithUndo" in near, line.strip()
    assert "ob.step = 3; ob.results = null;" in PAGE


def test_settings_learns_from_either_apps_export_and_handles_a_bank_file():
    """The second pass of #212: the row says both apps; what it learnt reads as setup's (learntText, skipped rows
    too); a bank file chosen there is asked about (setupFiles) or said, as a dropped one is."""
    assert "row('Learn from YNAB or Actual Budget', 'Which payees went to which category, from its export.'" in PAGE
    assert "Learn from an Actual Budget export" not in PAGE
    start = PAGE.index("else if (act === 'learn-actual') {")
    handler = PAGE[start:PAGE.index("\n  }\n", start)]
    assert "importMessage(r)" in handler and "learntText(r.learnt, r.rechecked)" in handler
    assert "await setupFiles(waiting," in handler and "lastStep = null;" in handler
    # An export alone has Undo (or no button), never Open Inbox for what was waiting already (the third pass of #212)
    assert ("else if (text && r.learnt && !(r.results || []).length) toast(text, lastStep !== null ? "
            "{ long: true, action: undoAction } : {});") in handler
    assert handler.index("r.learnt && !(r.results") < handler.index("importToast(")


def test_what_an_export_did_says_what_the_recheck_categorized():
    """The visual pass of #212: ", and categorized 6 waiting transactions" was lost; it follows the payees."""
    got = _run_node(_js("plural", "learntText") + """
const b = 'Brought over 1 category group, 1 category and 1 month of amounts from YNAB';
console.log(JSON.stringify([
  learntText({ payees: 2, source: 'YNAB', skipped: 4 }, 6), learntText({ brought: b, payees: 11 }, 6),
  learntText({ kept: true, payees: 2, source: 'YNAB' }, 1), learntText({ payees: 0, source: 'YNAB' }, 6),
  learntText({ brought: b, payees: 0 }, 2), learntText({ kept: true, payees: 0, source: 'YNAB' }, 3),
  learntText({ payees: 0, source: 'YNAB' }, 0)]));
""")
    assert got == ["Learnt 2 payees from YNAB, and categorized 6 waiting transactions · 4 rows for categories you don't have",
                   "Brought over 1 category group, 1 category and 1 month of amounts from YNAB · learnt 11 payees, "
                   "and categorized 6 waiting transactions",
                   "Kept your categories · learnt 2 payees from YNAB, and categorized 1 waiting transaction",
                   "Categorized 6 waiting transactions",
                   "Brought over 1 category group, 1 category and 1 month of amounts from YNAB · categorized 2 waiting transactions",
                   "Kept your categories · categorized 3 waiting transactions", "Nothing new to learn from YNAB"]


def test_setup_screens_open_at_their_top_and_clear_a_toast():
    """The visual pass of #212: a new screen kept the last one's scroll (title and steps bar out of sight), and a
    two-line toast covered 1. Files' bottom row once the list scrolled."""
    assert "if (root.dataset.screen !== screen) { root.dataset.screen = screen; root.scrollTop = 0; }" in PAGE
    assert ".onboard .inner { max-width: 760px; margin: 0 auto; padding: 40px 30px 110px; }" in PAGE


def _set_up(files, banks=None):
    """[(type, "Money out shows as")] each file starts on in the page's own Set up… window, without importing it.
    A file is (name, what the app says about it: csv_setup's balance_sign, mostly_positive…).
    `banks` is the bank list the window loads: the ones the app suggests unless given."""
    setup = PAGE[PAGE.index("const KIND_OPTIONS ="):PAGE.index("async function chooseAccounts(")]
    return [tuple(x) for x in _run_node(_js("esc") + setup + f"""
const files = {json.dumps(files)}, banks = {json.dumps(SUGGESTED if banks is None else banks)};""" + r"""
let about;
const call = async name => name === 'bank_names' ? banks : [];
const tryCall = async (_, [filename]) => ({ok: true, result: {
  filename, layout: {date_col: 0, desc_cols: [1], amount_col: 2, negate: false}, header: ['Date', 'Details', 'Amount'],
  sample: [], saved: false, balance_sign: null, mostly_positive: false, ...about,
}});
const started = [];
async function dialog({body}) {
  const selected = id => body.match(new RegExp(`<select id="${id}">([^]*?)</select>`))[1].match(/<option value="([^"]+)" selected>/)[1];
  started.push([selected('su-kind'), selected('su-negate') === '1' ? 'Positive' : 'Negative']);
}
(async () => {
  for (const [file, more] of files) { about = more; await setupFile(file); }
  console.log(JSON.stringify(started));
})();
""")]


def _types(names, banks=None, **about):
    """{file name: the type Set up… starts on}, the app saying `about` each what csv_setup would."""
    return {name: kind for name, (kind, _) in zip(names, _set_up([(name, about) for name in names], banks))}


def _money_out(names, banks=None, **about):
    """{file name: what "Money out shows as" starts on}, likewise."""
    return {name: shows for name, (_, shows) in zip(names, _set_up([(name, about) for name in names], banks))}


def test_csv_setup_guesses_the_account_type_from_the_file_name_and_balance():
    """The type selected in Set up, without importing the file (issue #214)."""
    names = {"Sample Credit Union export.csv": "chequing", "sample_credit_union_savings.csv": "savings",
             "Sample Credit Union Visa.csv": "credit_card", "Sample credit card.csv": "credit_card",
             "Sample creditunion.csv": "chequing", "Sample Credit-Union.csv": "chequing"}
    assert _types(names) == names
    rising = {"Sample Credit Union savings.csv": "credit_card"}
    assert _types(rising, balance_sign=-1) == rising


def test_a_banks_own_name_never_decides_the_type_in_set_up():
    """The bank's name is taken out of the file's name first; what's left decides (issue #223)."""
    names = {"Sample.Credit.Union.csv": "chequing", "Cardinal Credit Union.csv": "chequing",
             "Coast Capital Savings chequing.csv": "chequing", "Alterna Savings export.csv": "chequing",
             "Coast Capital Savings savings.csv": "savings", "Cardinal Credit Union card.csv": "credit_card",
             "CardActivity.csv": "credit_card"}
    assert _types(names) == names


def test_a_file_named_as_a_line_of_credit_starts_on_line_of_credit():
    """Even with a balance that goes up as money goes out, which makes any other file a card's (issues #223 and #159).
    A card's brand comes first, and LOC is only a word of its own."""
    names = {"Sample line of credit.csv": "line_of_credit", "sample_line_of_credit.csv": "line_of_credit",
             "SampleLineOfCredit.csv": "line_of_credit", "Sample credit-line.csv": "line_of_credit",
             "Sample LOC.csv": "line_of_credit", "sample_loc_export.csv": "line_of_credit", "LOC.csv": "line_of_credit",
             "Sample Visa line of credit.csv": "credit_card",
             "block.csv": "chequing", "Local export.csv": "chequing", "Sample Bloc.csv": "chequing"}
    assert _types(names) == names
    rising = {"Sample export.csv": "credit_card", "Sample savings.csv": "credit_card",
              "Sample line of credit.csv": "line_of_credit", "sample_loc.csv": "line_of_credit",
              "Sample Visa line of credit.csv": "credit_card"}
    assert _types(rising, balance_sign=-1) == rising
    falling = {"Sample export.csv": "chequing", "Sample savings.csv": "savings"}
    assert _types(falling, balance_sign=1) == falling  # a balance that goes down as money goes out says nothing


def test_the_types_are_looked_for_in_order():
    """A line of credit, then a card, then savings, wherever each is in the name (issue #223)."""
    names = {"Sample savings credit card.csv": "credit_card", "Sample card savings.csv": "credit_card",
             "Sample LOC credit card.csv": "line_of_credit", "Sample credit card LOC.csv": "line_of_credit",
             "Sample savings line of credit.csv": "line_of_credit"}
    assert _types(names) == names


def test_every_bank_the_app_suggests_starts_on_the_right_type():
    """The app's own list, so a bank added later is covered; however its name is written (issue #223)."""
    named = {"export": "chequing", "chequing": "chequing", "savings": "savings", "Visa": "credit_card",
             "credit card": "credit_card", "line of credit": "line_of_credit"}
    names = {(bank + " " + what).replace(" ", between) + ".csv": kind
             for bank in SUGGESTED for between in (" ", ".", "_", "-", "") for what, kind in named.items()}
    assert len(names) == len(SUGGESTED) * 5 * len(named)
    got = _types(names)
    assert {name: kind for name, kind in got.items() if kind != names[name]} == {}


def test_a_bank_name_you_typed_counts_as_the_banks_name():
    """Free text: a type word in it, regex characters, accents, an apostrophe, nothing at all (issue #223)."""
    for bank, name, kind in [
            ("Sample Town Savings", "Sample Town Savings export.csv", "chequing"),
            ("Sample Town Savings", "sample_town_savings_savings.csv", "savings"),
            ("Sample Town Savings", "SAMPLETOWNSAVINGS.csv", "chequing"),
            ("SampleTownSavings", "Sample Town Savings.csv", "chequing"),
            ("Sample Savings (Calgary) [1+1]*", "Sample Savings (Calgary) [1+1]*.csv", "chequing"),
            ("Sample Savings (Calgary", "Sample savings calgary.csv", "chequing"),
            ("Sample $& Savings \\", "sample-savings.csv", "chequing"),
            ("Sample & Savings", "Sample & Savings visa.csv", "credit_card"),
            ("Épargne Crédit Sample", "epargne_credit_sample.csv", "chequing"),
            ("Epargne Credit Sample", "E\u0301pargne Cre\u0301dit Sample.csv", "chequing"),
            ("Sample's Savings", "Samples Savings.csv", "chequing"),
            ("Samples Savings", "Sample\u2019s Savings.csv", "chequing")]:
        assert _types([name], [bank, *SUGGESTED]) == {name: kind}, bank
    for bank in ("", "   ", "&", "()", "\u0301", "'", ".*", "|"):
        names = {"Sample savings.csv": "savings", "Sample credit card.csv": "credit_card", "Sample export.csv": "chequing",
                 "Sample | line of credit.csv": "line_of_credit"}
        assert _types(names, [bank, *SUGGESTED]) == names, bank


def test_a_typed_bank_named_with_type_words_is_still_a_bank():
    """Cardinal and "credit union" name a bank, so a name with one says more than a type (issue #223)."""
    for bank, name in [("Cardinal Savings", "Cardinal Savings chequing.csv"), ("Cardinal Credit", "Cardinal Credit chequing.csv"),
                       ("Savings Credit Union", "Savings Credit Union.csv"),
                       ("Credit Union Savings", "Credit Union Savings chequing.csv")]:
        assert _types([name], [bank, *SUGGESTED]) == {name: "chequing"}, bank


def test_an_accented_word_is_no_type_word():
    """"Crédit" isn't "credit", in either Unicode form; a bank's name matches with or without its accents (issue #223)."""
    names = {form: "chequing" for name in ("Crédit Agricole.csv", "Coopérative de crédit Sample.csv", "carte de crédit.csv",
                                           "Crédit Union.csv", "Déloc.csv", "Loć.csv")
             for form in (name, unicodedata.normalize("NFD", name))}
    assert len(names) == 12
    assert _types(names) == names
    assert _money_out(names, mostly_positive=True) == dict.fromkeys(names, "Negative")
    typed = {"Crédit Agricole savings.csv": "savings", "Credit Agricole.csv": "chequing", "crédit_agricole card.csv": "credit_card"}
    assert _types(typed, ["Crédit Agricole", *SUGGESTED]) == typed
    assert _types(typed, ["Credit Agricole", *SUGGESTED]) == typed
    # "Crédit" alone in the Bank box is still only a type
    assert _types(["Sample credit.csv"], ["Crédit", *SUGGESTED]) == {"Sample credit.csv": "credit_card"}


def test_the_longest_bank_name_is_taken_out_first():
    """One bank's name can start with another's, in whatever order the list has them (issue #223)."""
    for banks in (["Sample", "Sample Savings"], ["Sample Savings", "Sample"], ["Coast Capital", *SUGGESTED]):
        names = {"Sample Savings.csv": "chequing", "Sample Savings savings.csv": "savings"} if len(banks) == 2 else \
                {"Coast Capital Savings.csv": "chequing", "Coast Capital savings.csv": "chequing"}
        assert _types(names, banks) == names


def test_taking_a_bank_name_out_never_breaks_a_type_word():
    """A short name inside a type word, or beginning or ending in one, isn't the bank's (issue #223)."""
    for bank, names in {
            "ING": {"savings.csv": "savings", "Sample savings.csv": "savings", "INGsavings.csv": "savings",
                    "ING_savings.csv": "savings", "INGchequing.csv": "chequing", "INGcredit card.csv": "credit_card",
                    "ING line of credit.csv": "line_of_credit", "INGLOC.csv": "line_of_credit", "INGcard.csv": "credit_card"},
            "Car": {"card.csv": "credit_card", "CardActivity.csv": "credit_card", "Car card.csv": "credit_card",
                    "Cardinal Credit Union.csv": "chequing"},
            "Cred": {"credit.csv": "credit_card", "Sample credit card.csv": "credit_card", "line of credit.csv": "line_of_credit"},
            "Red": {"credit.csv": "credit_card", "Sample Credit Union.csv": "chequing"},
            "It": {"credit.csv": "credit_card", "Sample Credit Union.csv": "chequing"},
            "S": {"savings.csv": "savings", "S savings.csv": "savings", "Sample export.csv": "chequing"},
            "Lo": {"LOC.csv": "line_of_credit", "Lo LOC.csv": "line_of_credit"},
            "Al": {"Local export.csv": "chequing"},
            "BC": {"b card.csv": "credit_card", "BC card.csv": "credit_card"},
            "Uni": {"Sample Credit Union.csv": "chequing", "Uni savings.csv": "savings"},
            "Union Savings": {"Sample Credit Union Savings.csv": "savings", "Union Savings export.csv": "chequing"},
            "Island Credit": {"Island Credit Union.csv": "chequing", "Island Credit export.csv": "chequing",
                              "Island Credit line of credit.csv": "line_of_credit"},
            "Sample Line": {"Sample line of credit.csv": "line_of_credit"},
            "Discover Card": {"DiscoverCardsavings.csv": "savings"}, "Shoreline Credit": {"savingShorelineCredit.csv": "savings"},
            # Only type words: a type put in the Bank box, nobody's bank
            "Card": {"Sample card.csv": "credit_card"}, "Savings": {"Sample savings.csv": "savings"},
            "Credit Card": {"Sample credit card.csv": "credit_card"}, "Credit Cards": {"Sample credit cards.csv": "credit_card"},
            "Savings LOC": {"Sample savings LOC.csv": "line_of_credit"},
            "Line of credit": {"Sample line of credit.csv": "line_of_credit"}, "LOC": {"Sample LOC.csv": "line_of_credit"}}.items():
        assert _types(names, [bank, *SUGGESTED]) == names, bank


def test_taking_a_bank_name_out_never_joins_the_words_beside_it():
    """(issue #223)"""
    names = {"Sav Sample Town ing.csv": "chequing", "Sample credit Sample Town line.csv": "credit_card",
             "savSampleTowning.csv": "chequing", "car.Sample.Town.d.csv": "chequing", "lo Sample Town c.csv": "chequing"}
    assert _types(names, ["Sample Town", *SUGGESTED]) == names


def test_money_out_follows_the_type_the_name_suggests():
    """For a file of mostly positive amounts: a card's or a line of credit's are its purchases (issue #223)."""
    names = {"Sample credit card.csv": "Positive", "Sample Visa.csv": "Positive", "Sample line of credit.csv": "Positive",
             "Sample.Credit.Union.csv": "Negative", "Coast Capital Savings chequing.csv": "Negative"}
    assert _money_out(names, mostly_positive=True) == names
    # The name's type, not the balance's
    assert _set_up([("Sample export.csv", {"mostly_positive": True, "balance_sign": -1})]) == [("credit_card", "Negative")]


def test_the_page_has_no_regex_lookbehind():
    """A syntax error before Safari 16.4: on macOS 12 the whole page wouldn't load."""
    assert "(?<=" not in PAGE and "(?<!" not in PAGE
