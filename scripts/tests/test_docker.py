# SPDX-License-Identifier: GPL-3.0-only
"""The Docker edition's server (scripts/docker/server.py): the real page and engine over HTTP, with made-up files.
The image itself is built and run by .github/workflows/tests.yml."""

import base64
import importlib.util
import json
import os
import re
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

import backups
import computer

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "sample pass:word é"


def _server():
    spec = importlib.util.spec_from_file_location("inab_docker_server", ROOT / "scripts" / "docker" / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def running(tmp_path, monkeypatch):
    """The server on a throwaway /data, without its watchers: a test looks when it wants to."""
    module = _server()
    here = module.Container(tmp_path / "data")
    monkeypatch.setattr(computer, "_this", here)
    here.data_dir().mkdir(parents=True)
    app = module.App(here)
    app.service.budget_folder_look(at_launch=True)
    server = module.Server(("127.0.0.1", 0), module.make_handler(app, PASSWORD))
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(path, body=None, method=None, password=PASSWORD, kind="application/json"):
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", data=data, method=method)
        if data is not None:
            request.add_header("Content-Type", kind)
        if password is not None:
            request.add_header("Authorization", "Basic " + base64.b64encode(f"me:{password}".encode()).decode())
        try:
            with urllib.request.urlopen(request, timeout=20) as answer:
                text = answer.read().decode()
                return answer.status, json.loads(text) if "json" in answer.headers["Content-Type"] else text
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    yield SimpleNamespace(module=module, app=app, ask=ask, data=here.data,
                          call=lambda name, *args, files=(): ask("/api", {"name": name, "args": list(args), "files": list(files)})[1])
    server.shutdown()
    server.server_close()
    app.service.db.conn.close()


def bank_file():
    return (b"OFXHEADER:100\nDATA:OFXSGML\nVERSION:102\n\n<OFX><BANKMSGSRSV1><STMTTRNRS><STMTRS><CURDEF>CAD"
            b"<BANKACCTFROM><BANKID>SAMPLE<ACCTID>000111<ACCTTYPE>CHECKING</BANKACCTFROM><BANKTRANLIST>"
            b"<STMTTRN><TRNTYPE>DEBIT<DTPOSTED>20261005<TRNAMT>-12.34<FITID>sample-1<NAME>SAMPLE CAFE CALGARY AB</STMTTRN>"
            b"</BANKTRANLIST><LEDGERBAL><BALAMT>100.00<DTASOF>20261006</LEDGERBAL></STMTRS></STMTTRNRS></BANKMSGSRSV1></OFX>")


def test_nothing_is_given_without_the_password(running):
    for path, body, method in (("/", None, "GET"), ("/license", None, "GET"), ("/api", {"name": "bootstrap"}, "POST"),
                               ("/events", {"tab": "a"}, "POST"), ("/upload/a.ofx", b"x", "PUT")):
        assert running.ask(path, body, method, password=None)[0] == 401, path
    assert running.ask("/", password="wrong")[0] == 401
    assert running.ask("/health", password=None) == (200, "ok")  # says nothing about the budget
    assert not (running.app.uploads).exists()


def test_the_page_is_the_apps_with_the_bridge_for_a_browser(running):
    status, html = running.ask("/")
    assert status == 200
    assert "connect-src 'self'" in html and "connect-src 'none'" not in html
    assert html.index("window.pywebview = { api:") < html.index("'use strict';")  # there before the page looks for it
    assert re.search(r"function keepBrowserKeysOut\(\) \{\s+return;", html)       # F5 and Ctrl+F are the browser's


def test_a_page_that_changed_is_an_error_not_a_broken_budget(tmp_path, monkeypatch):
    module = _server()
    (tmp_path / "index.html").write_text("<script>\n'use strict';", encoding="utf-8")
    monkeypatch.setattr(module, "APP_FILES", tmp_path)
    with pytest.raises(RuntimeError, match="connect-src"):
        module.page()


def test_another_website_cant_use_the_password_the_browser_remembers(running):
    """A form or plain text goes to any server without asking it first; JSON and PUT don't."""
    body = json.dumps({"name": "bootstrap"}).encode()
    for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x"):
        assert running.ask("/api", body, "POST", kind=kind)[0] == 415, kind
    assert running.ask("/api", method="OPTIONS")[0] == 501  # so the browser never sends the real one


def test_a_password_must_be_set_or_declined(tmp_path):
    module = _server()
    with pytest.raises(SystemExit, match="INAB_PASSWORD"):
        module.password_from({})
    with pytest.raises(SystemExit):
        module.password_from({"INAB_PASSWORD": "", "INAB_NO_PASSWORD": "0"})
    assert module.password_from({"INAB_NO_PASSWORD": "1"}) is None
    assert module.password_from({"INAB_PASSWORD": "sample", "INAB_NO_PASSWORD": "1"}) == "sample"
    (tmp_path / "secret").write_text("from a file\n", encoding="utf-8")
    assert module.password_from({"INAB_PASSWORD_FILE": str(tmp_path / "secret")}) == "from a file"


def test_a_budget_is_set_up_and_a_chosen_file_imported(running):
    app = running.call("bootstrap")["result"]["app"]
    assert app["computer"] == "Docker" and Path(app["suggested_folder"]) == running.data / "I Need A Budget"
    assert running.call("move_budget_folder", app["suggested_folder"])["ok"]
    assert (running.data / "I Need A Budget" / "Budget.inab").is_file()
    path = running.ask("/upload/SAMPLE%20bank.ofx", bank_file(), "PUT")[1]
    assert Path(path).name == "SAMPLE bank.ofx"
    outcome = running.call("choose_and_import", files=[path])
    assert outcome["ok"] and outcome["result"]["results"][0]["added"] == 1
    assert running.call("choose_and_import") == {"ok": True, "result": None}  # the dialog closed, nothing chosen
    assert running.call("transactions")["result"]["count"] == 1


def test_only_files_the_browser_sent_can_be_chosen(running):
    outside = running.data / "outside.ofx"
    outside.write_bytes(bank_file())
    sneaky = str(running.app.uploads / ".." / ".." / "outside.ofx")
    for path in (str(outside), sneaky):
        assert running.call("choose_and_import", files=[path])["result"] is None
    for name in ("..%2F..%2Fevil.ofx", "..%5C..%5Cevil.ofx", "..", "%00"):
        path = Path(running.ask(f"/upload/{name}", b"x", "PUT")[1])
        assert path.is_file() and path.resolve().parents[1] == running.app.uploads.resolve(), name


def test_every_tab_hears_every_event(running):
    clock = [0.0]
    tabs = running.module.Tabs(clock=lambda: clock[0])
    assert tabs.take("a") is None and tabs.take("b") is None  # new to it
    tabs.send("imported", 1)
    assert tabs.take("a") == [["imported", 1]] and tabs.take("a") == []
    assert tabs.take("b") == [["imported", 1]]
    clock[0] = running.module.TAB_GONE + 1  # both closed long ago
    tabs.send("imported", 2)
    assert tabs.take("a") is None  # so it knows to start again


def test_a_change_in_one_tab_is_told_to_the_others(running):
    for tab in ("a", "b"):
        running.ask("/events", {"tab": tab})
    path = running.ask("/upload/a.ofx", bank_file(), "PUT")[1]
    running.ask("/api", {"name": "choose_and_import", "files": [path], "tab": "a"})
    running.ask("/api", {"name": "transactions", "tab": "b"})
    assert running.ask("/events", {"tab": "a"})[1] == []
    assert running.ask("/events", {"tab": "b"})[1] == [["changed", None]]


def test_the_budget_stays_in_the_data_folder(running, tmp_path):
    for path in (str(tmp_path / "elsewhere"), str(running.data / ".." / "elsewhere"), str(running.data)):
        for name in ("move_budget_folder", "open_budget_folder", "look_in_budget_folder"):
            for args in ([path], {"path": path}):
                assert "is lost" in running.ask("/api", {"name": name, "args": args})[1]["error"], (name, args)
    assert not (tmp_path / "elsewhere").exists()
    assert running.call("move_budget_folder", str(running.data / "Mine"))["ok"]


def test_without_a_password_only_known_names_are_answered(running):
    known = running.module.known_host
    for name in ("192.168.1.5:8765", "[fd00::1]:8765", "localhost:8765", "127.0.0.1", "Budget.example.com"):
        assert known(name, {"budget.example.com"}), name
    for name in ("", "evil.example", "evil.example:8765", "192.168.1.5.evil.example", "budget.example.com.evil.example"):
        assert not known(name, {"budget.example.com"}), name
    assert running.module.hosts_from({"INAB_HOSTS": " Budget.example.com, other "}) == {"budget.example.com", "other"}


def test_a_changed_budget_is_backed_up_once_a_day(running, monkeypatch):
    app = running.app
    running.call("move_budget_folder", str(app.suggested))
    kept = app.suggested / "Backups"
    app._backed_up_on = app.service.today()
    running.call("choose_and_import", files=[running.ask("/upload/a.ofx", bank_file(), "PUT")[1]])
    before = len(backups.found(kept))
    app._once_a_day()
    assert len(backups.found(kept)) == before  # not a new day yet
    monkeypatch.setenv("INAB_TODAY", "2026-10-13")
    app._once_a_day()
    assert len(backups.found(kept)) == before + 1
    app._once_a_day()
    assert len(backups.found(kept)) == before + 1


def test_old_uploads_go_and_new_ones_stay(running):
    old, new = (Path(running.ask(f"/upload/{n}.ofx", b"x", "PUT")[1]) for n in ("old", "new"))
    long_ago = old.stat().st_mtime - running.module.KEEP_UPLOADS - 60
    os.utime(old.parent, (long_ago, long_ago))
    running.app.clear_uploads()
    assert not old.exists() and new.is_file()


def test_stopping_saves_the_budget_in_its_folder(running):
    running.call("move_budget_folder", str(running.app.suggested))
    saved = running.app.suggested / "Budget.inab"
    before = saved.read_bytes()
    running.call("choose_and_import", files=[running.ask("/upload/a.ofx", bank_file(), "PUT")[1]])
    running.app.stop()
    assert saved.read_bytes() != before


def test_what_only_a_window_can_do_says_why(running):
    assert "docker logs" in running.call("window_action", "open_log")["error"]
    assert str(running.app.data) in running.call("window_action", "open_data")["error"]
    assert "newer image" in running.call("window_action", "update_state")["result"]["unavailable"]


def test_the_bridge_answers_everything_the_page_asks_its_window(running):
    bridge = (ROOT / "scripts" / "docker" / "bridge.js").read_text(encoding="utf-8")
    page = (ROOT / "Application Files" / "index.html").read_text(encoding="utf-8")
    asked = set(re.findall(r"pywebview\.api\.(\w+)\(", page)) | {"choose_folder"}
    # look_before_quit: the page does without it, and a tab closes without asking
    assert {name for name in asked if not re.search(rf"^    {name}\b", bridge, re.M)} <= {"look_before_quit"}
    actions = set(re.findall(r"open\('(\w+)'\)", page)) | set(re.findall(r'data-what="(\w+)"', page))
    known = set(running.app.service.hooks) | set(re.findall(r"(open_\w+):", bridge))
    assert actions <= known, f"nothing answers {sorted(actions - known)}"
