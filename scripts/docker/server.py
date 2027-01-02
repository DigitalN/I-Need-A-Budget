#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-only
"""I Need A Budget in a container: the app's own page and engine, used from a browser (docs/adr/0011).

Does what main.py does, without a window: serves Application Files/index.html, with bridge.js in place of
pywebview's bridge, and passes its requests to the same BudgetService.dispatch(). The Downloads watcher and the
budget folder's watcher run as in the app; as a container may never quit, a changed budget is also backed up once a
day. Stopping the container saves as quitting the app does. Nothing here goes online.

Everything is in /data (INAB_DATA_DIR):
    app/               this container's working copy, its settings and what browsers sent it
    I Need A Budget/   the budget folder it suggests, with Backups/ and Imported Files/
    Downloads/         bank files put here are imported, as from Downloads

The settings, in the container's environment:
    INAB_PASSWORD        the password browsers are asked for (any user name)
    INAB_PASSWORD_FILE   a file with the password in it, for Docker secrets
    INAB_NO_PASSWORD=1   no password: only when something in front of it asks
    INAB_HOSTS           with no password, the names browsers reach it by (budget.example.com, …)
    INAB_PORT            8765 unless set
    INAB_COMPUTER        this copy's name in "saved on …": Docker unless set
"""

import base64
import binascii
import hmac
import ipaddress
import json
import logging
import os
import shutil
import signal
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
APP_FILES = ROOT / "Application Files"
sys.path.insert(0, str(APP_FILES))
import computer  # noqa: E402

DATA = Path(os.environ.get("INAB_DATA_DIR") or "/data")
WATCH_EVERY = 4             # seconds between looks in Downloads and in the budget folder, as in main.py
KEEP_UPLOADS = 7 * 86400    # seconds what a browser sent is kept: a CSV may wait to be set up
TAB_GONE = 120              # seconds without a word from a tab before its events are dropped
MAX_BODY = 64 * 1024 * 1024
INTO_A_FOLDER = ("look_in_budget_folder", "move_budget_folder", "open_budget_folder")
WITHOUT_A_STEP = ("choose_and_import", "import_files", "undo", "undo_import")  # change the budget, but may give no undo step

log = logging.getLogger("inab")


class Container(computer.Computer):
    """The container, as computer.py's interface: only what the engine asks for without a window."""

    name = "windows"  # which wording the page starts with; bridge.js gives it the browser's own system

    def __init__(self, data=DATA):
        self.data = Path(data)

    def data_dir(self):
        return self.data / "app"

    def log_dir(self):
        return self.data / "app" / "Logs"

    def documents_dir(self):
        return self.data

    def downloads_dir(self):
        return self.data / "Downloads"

    def sync_folders(self):
        return []

    def machine_id(self):
        return None  # a container has none of its own: its data folder is what it is

    def computer_name(self):
        return "Docker"

    def lock(self, path):
        import fcntl

        handle = open(path, "a+")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            handle.close()
            return None
        return handle


class Tabs:
    """What main.py sends its one window, for each open tab: every tab gets every event, and "changed" when another
    tab changed the budget. A tab it doesn't know (new, or asleep so long that it was dropped) gets None: what it
    shows may be old."""

    def __init__(self, clock=time.monotonic):
        self._clock, self._lock, self._waiting = clock, threading.Lock(), {}

    def send(self, event, payload, but=None):
        with self._lock:
            now = self._clock()
            self._waiting = {tab: kept for tab, kept in self._waiting.items() if now - kept[0] < TAB_GONE}
            for tab, (_, events) in self._waiting.items():
                if tab != but:
                    events.append([event, payload])

    def take(self, tab):
        """What's waiting for `tab`, which is known from its first call."""
        with self._lock:
            events = self._waiting.get(tab, (0, None))[1]
            self._waiting[tab] = (self._clock(), [])
            return events


class App:
    def __init__(self, here):
        import budget_folder
        from db import Database
        from main import VERSION
        from service import BudgetService
        from settings import Settings

        self.version, self.tabs = VERSION, Tabs()
        self.all_data, self.data = here.data, here.data_dir()
        self.uploads = self.data / "Uploads"
        self.suggested = here.data / computer.APP_NAME
        here.downloads_dir().mkdir(parents=True, exist_ok=True)
        self.settings = Settings(self.data / "settings.json")
        self.name = budget_folder.this_computer()
        self._chosen = threading.local()   # the files sent with the request this thread is answering
        self._round = threading.Lock()     # one look at the budget folder at a time, and none once it's stopping
        self._stopping = threading.Event()
        self._backed_up_on = None
        folder = self.settings.get()["budget_folder"]
        self.service = BudgetService(
            Database(self.data / "budget.db", backup_dir=self._first_backups(folder),
                     backup_tag=budget_folder.tag_in(self.data, self.name) if folder else None),
            self.settings, self.data, computer_name=self.name, hooks={
                "app_info": self._app_info,
                "choose_files": lambda: getattr(self._chosen, "files", []),
                "update_state": self._updates,
                "check_updates": self._check_updates,
                "open_data": lambda: self._on_the_server(self.data),
                "open_imports": lambda: self._on_the_server(self.service.folder.imports_dir()),
                "show_budget_folder": lambda: self._on_the_server(self.service.folder.folder),
                "open_log": self._where_the_log_is,
                "open_folder": self._on_the_server,
                "trash": self._trash,
            })

    def _first_backups(self, folder):
        """Where the copy made before upgrading the database goes: as main.py's _backups_before_the_folder_says."""
        import backups
        import budget_folder

        if folder and Path(folder).is_dir():
            return Path(folder) / budget_folder.BACKUPS
        return self.data / backups.OLD_FOLDER_NAME

    # ── what the page asks its window for ──

    def _app_info(self):
        return {"version": self.version, "data_dir": str(self.data), "log_path": "", "updates": self._updates(),
                "platform": Container.name, "computer": self.name, "suggested_folder": str(self.suggested)}

    def _updates(self):
        return {"current": self.version, "unavailable": "this copy runs in Docker, so a newer image updates it"}

    def _check_updates(self):
        self.tabs.send("update", self._updates())
        return self._updates()

    def _on_the_server(self, path):
        from errors import UserError

        raise UserError(f"That folder is on the server: {path}")

    def _where_the_log_is(self):
        from errors import UserError

        raise UserError("The log is the container's: docker logs shows it.")

    def _trash(self, path):
        bin_ = self.data / "Trash" / time.strftime("%Y-%m-%d %H%M%S")
        bin_.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(bin_))

    # ── requests ──

    def keep_upload(self, name, body):
        """A file from the browser, under its own name in a folder of its own."""
        name = name.replace("\\", "/").rsplit("/", 1)[-1].replace("\0", "")
        folder = self.uploads / uuid.uuid4().hex
        folder.mkdir(parents=True)
        path = folder / (name if name not in ("", ".", "..") else "file")
        path.write_bytes(body)
        return str(path)

    def _outside(self, name, args):
        """Whether a budget folder someone typed isn't in /data: the container's other folders go with it."""
        path = (args.get("path") if isinstance(args, dict) else args[0] if args else None) if name in INTO_A_FOLDER else None
        everything = self.all_data.resolve()
        return isinstance(path, str) and everything not in Path(path.strip()).expanduser().resolve().parents

    def request(self, name, args=None, files=(), tab=None):
        """service.dispatch, with the files the browser's own file dialog chose (`files`: what keep_upload gave)."""
        if self._outside(name, args):
            return {"ok": False, "error": f"Choose a folder in {self.all_data}: anything else in the container is lost when it's updated."}
        uploads = self.uploads.resolve()
        self._chosen.files = [f for f in files if uploads in Path(f).resolve().parents]
        try:
            answer = self.service.dispatch(str(name), args)
            if answer["ok"] and (answer.get("step") is not None or name in WITHOUT_A_STEP):
                self.tabs.send("changed", None, but=tab)
            return answer
        finally:
            self._chosen.files = []

    # ── starting, watching and stopping ──

    def start(self):
        for what, step in (("Looking in the budget folder at launch", lambda: self.service.budget_folder_look(at_launch=True)),
                           ("Reading the imported files again", self.service.read_imported_files),
                           ("Reading the imported files' currency", self.service.read_currency)):
            self._try(what, step)  # as in main.py, none of them stops the app opening
        self._backed_up_on = self.service.today()
        threading.Thread(target=self._watch_downloads, name="downloads-watcher", daemon=True).start()
        threading.Thread(target=self._watch_folder, name="budget-folder-watcher", daemon=True).start()
        threading.Thread(target=self.service.dispatch, args=("recheck",), name="recheck", daemon=True).start()

    @staticmethod
    def _try(what, step):
        try:
            return step()
        except Exception:
            log.exception("%s failed", what)
            return None

    def _watch_downloads(self):
        while not self._stopping.wait(WATCH_EVERY):
            outcome = self._try("Watching Downloads", self.service.watch_downloads)
            if outcome:
                self.tabs.send("imported", outcome)

    def _watch_folder(self):
        shown = None
        while not self._stopping.wait(WATCH_EVERY):
            with self._round:
                if self._stopping.is_set():
                    return
                state = self._try("Watching the budget folder", self.service.budget_folder_look)
                self._once_a_day()
            now = state and {k: v for k, v in state.items() if k != "took"}
            if state and (state.get("took") or now != shown):
                shown = now
                self.tabs.send("budget_folder", state)

    def _once_a_day(self):
        """The app backs up as it quits; a container may run for months. Also clears old uploads."""
        import backups

        today = self.service.today()
        if today == self._backed_up_on:
            return
        self._backed_up_on = today
        with self.service.folder._lock:  # not while the budget is being moved
            self._try("Backing up", lambda: backups.at_quit(self.service.db))
        self._try("Clearing old uploads", self.clear_uploads)

    def clear_uploads(self, now=None):
        now = now or time.time()
        for folder in self.uploads.iterdir() if self.uploads.is_dir() else ():
            if now - folder.stat().st_mtime > KEEP_UPLOADS:
                shutil.rmtree(folder, ignore_errors=True)

    def stop(self):
        """As the app quits: a backup if the budget changed, then a save into the budget folder."""
        self._stopping.set()
        with self._round:
            self._try("Backing up and saving", self.service.budget_folder_at_quit)


def page():
    """index.html for a browser: bridge.js instead of pywebview's bridge, and connections to this server allowed.
    Each change is checked, so a page that no longer has one of these lines stops the build's tests, not a budget."""
    html = (APP_FILES / "index.html").read_text(encoding="utf-8")
    bridge = (Path(__file__).resolve().parent / "bridge.js").read_text(encoding="utf-8")
    for old, new in (("connect-src 'none'", "connect-src 'self'"),
                     ("<script>\n'use strict';", f"<script>\n{bridge}</script>\n<script>\n'use strict';"),
                     # reloading, finding, printing and zooming are a browser's own: only the app's window goes without
                     ("function keepBrowserKeysOut() {", "function keepBrowserKeysOut() {\n  return;")):
        if html.count(old) != 1:
            raise RuntimeError(f"index.html has {old!r} {html.count(old)} times, not once: scripts/docker/server.py needs to follow it")
        html = html.replace(old, new)
    return html


def password_from(environ):
    """The password browsers are asked for, or None when it's said there's none. Never neither: a budget must not be
    open to the network because a setting was forgotten."""
    path = environ.get("INAB_PASSWORD_FILE")
    password = Path(path).read_text(encoding="utf-8").strip() if path else environ.get("INAB_PASSWORD", "")
    if password:
        return password
    if environ.get("INAB_NO_PASSWORD") == "1":
        return None
    raise SystemExit("Set INAB_PASSWORD to the password your browser will be asked for "
                     "(or INAB_NO_PASSWORD=1 if something in front of this asks for one).")


def hosts_from(environ):
    return {name.strip().lower() for name in environ.get("INAB_HOSTS", "").split(",") if name.strip()}


def known_host(header, hosts):
    """Whether a browser asked for this server by an address or a name it's known by. Without a password, another
    website could otherwise point its own name here and read the budget as if it were its own page."""
    name = header.strip().lower()
    name = name[1:].partition("]")[0] if name.startswith("[") else name.partition(":")[0]
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return name == "localhost" or name in hosts


def make_handler(app, password, hosts=frozenset()):
    guessing = threading.Lock()  # wrong passwords wait in one line, however many are tried at once
    html, license_text = page(), (ROOT / "LICENSE").read_text(encoding="utf-8")

    class Handler(BaseHTTPRequestHandler):
        server_version, sys_version = "INeedABudget", ""
        timeout = 60

        def _send(self, code, body, content_type="application/json", **headers):
            payload = (json.dumps(body) if content_type == "application/json" else body).encode("utf-8")
            self.send_response(code)
            for name, value in {"Content-Type": f"{content_type}; charset=utf-8", "Content-Length": str(len(payload)),
                                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", **headers}.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)

        def _let_in(self):
            if password is None:
                if known_host(self.headers.get("Host", ""), hosts):
                    return True
                self._send(403, "Without a password, the name you use for this server has to be in INAB_HOSTS.", "text/plain")
                return False
            kind, _, value = self.headers.get("Authorization", "").partition(" ")
            try:
                given = base64.b64decode(value, validate=True).partition(b":")[2] if kind.lower() == "basic" else b""
            except (binascii.Error, ValueError):
                given = b""
            if hmac.compare_digest(given, password.encode("utf-8")):
                return True
            if given:
                log.warning("A wrong password from %s", self.client_address[0])
                with guessing:
                    time.sleep(1)
            self._send(401, "A password is needed.", "text/plain", **{"WWW-Authenticate": 'Basic realm="I Need A Budget", charset="UTF-8"'})
            return False

        def _body(self):
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY:
                self.close_connection = True
                self._send(413, "Too big, or no length given.", "text/plain")
                return None
            return self.rfile.read(length)

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, "ok", "text/plain")
            if not self._let_in():
                return None
            if self.path in ("/", "/index.html"):
                return self._send(200, html, "text/html")
            if self.path == "/license":
                return self._send(200, license_text, "text/plain")
            return self._send(404, "Not found", "text/plain")

        def do_POST(self):
            if not self._let_in():
                return None
            # Another website can make a browser send a form or plain text here, password and all, but JSON (and PUT)
            # only once this server has said it may, which it never does.
            if self.headers.get_content_type() != "application/json":
                return self._send(415, "Only JSON.", "text/plain")
            body = self._body()
            if body is None:
                return None
            try:
                asked = json.loads(body)
                if not isinstance(asked, dict):
                    raise ValueError
            except ValueError:
                return self._send(400, "That isn't JSON.", "text/plain")
            if self.path == "/api":
                return self._send(200, app.request(asked.get("name"), asked.get("args"), asked.get("files") or (),
                                                   tab=str(asked.get("tab"))[:64]))
            if self.path == "/events":
                return self._send(200, app.tabs.take(str(asked.get("tab"))[:64]))
            if self.path == "/log":
                log.warning("Page error: %s", str(asked.get("message"))[:2000])
                return self._send(200, True)
            return self._send(404, "Not found", "text/plain")

        def do_PUT(self):
            """A file for the next request: /upload/<its name>."""
            if not self._let_in():
                return None
            if not self.path.startswith("/upload/"):
                return self._send(404, "Not found", "text/plain")
            body = self._body()
            return None if body is None else self._send(200, app.keep_upload(unquote(self.path[len("/upload/"):]), body))

        def log_message(self, *args):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):  # a tab closed half-way
            log.exception("A request failed")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(message)s", stream=sys.stdout)
    password = password_from(os.environ)
    here = computer._this = Container()  # what computer.this() answers from here on
    try:
        here.data_dir().mkdir(parents=True, exist_ok=True)
        lock = here.lock(here.data_dir() / ".lock")
    except PermissionError:
        sys.exit(f"{here.data} can't be written by user {os.getuid()}: give it to that user (chown), or run the container as its owner.")
    if lock is None:
        sys.exit(f"Another container is using {here.data}.")
    app = App(here)
    app.start()
    server = Server(("", int(os.environ.get("INAB_PORT") or 8765)), make_handler(app, password, hosts_from(os.environ)))
    stopped = threading.Event()
    for sign in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sign, lambda *_: stopped.set())
    threading.Thread(target=server.serve_forever, name="server", daemon=True).start()
    log.info("%s %s is on port %d%s", computer.APP_NAME, app.version, server.server_port,
             "" if password else ", without a password")
    stopped.wait()
    server.shutdown()
    app.stop()
    log.info("Stopped")


if __name__ == "__main__":
    main()
