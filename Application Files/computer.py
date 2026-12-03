# SPDX-License-Identifier: GPL-3.0-only
"""What differs between a Mac and a Windows PC, behind one small interface (issue #182).

`this()` is the one place that picks: `computer_mac.Mac` on a Mac, `computer_windows.Windows`
on Windows. Nothing outside those two files imports AppKit, Foundation, objc, PyObjCTools,
fcntl or the Windows APIs, or runs a command-line tool only one system has. Both modules
import anywhere (what each system needs is imported inside the method that uses it), so the
pure parts are tested on either.

Everything that's the same on both (when to back up, asking the page before quitting, when
to check for updates, GitHub's answers, the token's shape) stays where it was: main.py,
updater.py, settings.py. A Windows method that raises NotImplementedError belongs to the
Windows app (#187). What both systems do with the sync folders each one finds (where the
window suggests the budget folder) is below the interface, pure.
"""

import json
import os
import re
import sys
from pathlib import Path
from typing import NamedTuple

APP_NAME = "I Need A Budget"


class SyncFolder(NamedTuple):
    """A folder a sync tool keeps on this computer and copies to the person's others: where the
    window suggests the budget folder (Computer.sync_folders)."""
    tool: str     # as the person knows it: "OneDrive", "Google Drive", "iCloud Drive", "Dropbox", "OneDrive - Contoso"
    folder: Path  # the folder it keeps
    place: Path   # the budget folder suggested in it: I Need A Budget there, or in Documents when the tool keeps Documents


class Computer:
    """The interface. Each method says what it's for; computer_mac.py has how a Mac does it."""

    name = None                  # "mac" or "windows"
    update_file = (None, None)   # what each release has for this system: (suffix, what it's called)
    update_signature = None      # what's added to that file's name to name its signature, when it has one beside it
    installs_after_quitting = False  # an installer puts the update in once the app has gone (so never while logging out)
    curl = None                  # the curl the updater runs, which uses the system's certificates
    no_window = {}               # how a command-line tool starts without a console window flashing up (Windows')
    gh = ()                      # where the GitHub CLI may be: an app opened from Finder or Start lacks the shell's PATH

    # ── folders ──

    def data_dir(self):
        """This computer's data folder: the budget, settings.json, Imported Files."""
        raise NotImplementedError

    def log_dir(self):
        raise NotImplementedError

    def documents_dir(self):
        """The person's Documents folder, as the system has it (where backups go)."""
        raise NotImplementedError

    def downloads_dir(self):
        """The person's Downloads folder, as the system has it (Settings' default)."""
        raise NotImplementedError

    def sync_folders(self):
        """The folders this computer's sync tools keep (OneDrive, Google Drive, iCloud Drive, Dropbox),
        as SyncFolder, best first (sync_folders_found): where the window suggests the budget folder.
        Only looks: it never makes or writes anything. Empty when there are none."""
        raise NotImplementedError

    def machine_id(self):
        """This machine's own id, which a data folder copied to another machine doesn't carry:
        budget_folder.py makes this computer a new id in saves when it no longer matches. A Mac's
        (IOPlatformUUID) is the hardware's, so Migration Assistant or a restored disk is caught.
        Windows' MachineGuid comes along with a cloned disk or a restored image: there only a data
        folder copied onto another Windows installation is. None when the system won't say."""
        raise NotImplementedError

    def computer_name(self):
        """This computer's name as the person knows it from the system's settings, for the window's
        "saved on …" and the names of its files in the budget folder (budget_folder.this_computer):
        never a network name, which changes with the network. None when the system won't say."""
        raise NotImplementedError

    # ── one copy at a time ──

    def lock(self, path):
        """Locks `path` for as long as the returned handle is kept; None when another copy
        has it."""
        raise NotImplementedError

    def already_running(self):
        """A second launch, just before it exits: whatever this system needs to bring the
        copy that's running forward."""
        raise NotImplementedError

    # ── the window ──

    def on_main_thread(self, fn, *args):
        """Runs fn(*args) on the window's thread, later; the window's calls must go there."""
        raise NotImplementedError

    def first_window_size(self, minimum, share):
        """(width, height) the first time the window opens: `share` of the screen, never
        below `minimum` unless the screen is smaller."""
        raise NotImplementedError

    def restore_window(self, native, name):
        """Just before the window first shows: puts it back the size and place it was left
        (remembered under `name`), kept on a screen. Returns (width, height), or None."""
        raise NotImplementedError

    def dark(self):
        """Whether the system is in Dark mode now."""
        raise NotImplementedError

    def set_theme(self, native, theme):
        """The window in "light", "dark" or the system's ("system")."""
        raise NotImplementedError

    def can_draw_the_page(self):
        """Before the window: whether this computer can draw the page. When it can't (Windows
        without Microsoft's WebView2), it has told the person what's missing and where to get it,
        and the app stops."""
        raise NotImplementedError

    def when_asked_to_quit(self, should_quit, called_off):
        """Every way the system asks the app to quit, besides the close button (⌘Q, Quit in
        the Dock, logging out, shutting down), calls `should_quit(logging_out)`: True quits
        now, False keeps the app open (the page is asking first). When the app said it may and
        the system then doesn't quit after all (Windows: another app stopped the log-off),
        `called_off()`."""
        raise NotImplementedError

    def quit(self):
        raise NotImplementedError

    def bring_forward(self):
        raise NotImplementedError

    # ── opening things ──

    def open_path(self, path):
        """A folder in the system's file manager, or a file in its default app."""
        raise NotImplementedError

    def open_web_page(self, url):
        """In the person's browser: the app itself never goes online but to update."""
        raise NotImplementedError

    def copy_text(self, text):
        """Puts text on the clipboard: Copy on Bring your budget over, when the page's own copy didn't (issue #212).
        Raises OSError when it can't."""
        raise NotImplementedError

    def trash(self, path):
        """A file or folder into the Trash (the Recycle Bin on Windows), where the person can take it back:
        Set up with AI once its setup file went in, or on Skip (issue #212). Raises OSError when it can't."""
        raise NotImplementedError

    # ── where the app is installed ──

    def installed_app(self):
        """The installed app this copy runs from, or None when it runs from source."""
        raise NotImplementedError

    def moved_to_install_folder(self, app):
        """Before the window: True when the app was somewhere it can't update itself, has
        been moved where it can and is relaunching from there (this copy then stops)."""
        raise NotImplementedError

    def relaunch(self, app):
        """Opens `app` once this process has exited (and an update swap_in started has gone in).
        The caller quits right after."""
        raise NotImplementedError

    # ── updates ──

    def saved_token(self):
        """The GitHub token saved from Settings, or None."""
        raise NotImplementedError

    def save_token(self, token):
        """Saves the token, or with "" removes it. Raises updater.UpdateError when it can't."""
        raise NotImplementedError

    def why_updates_off(self, app):
        """Why this installed copy can't update itself, or None when it can."""
        raise NotImplementedError

    def installed_version(self, app):
        raise NotImplementedError

    def folder_for_update(self, app):
        """A new empty folder to download an update into (on a Mac beside `app`, so it can be
        swapped in)."""
        raise NotImplementedError

    def take_update(self, download, app, folder):
        """Unpacks the downloaded update into `folder` and checks it's this app, intact and
        from the same developer. Returns (its version, what swap_in puts in place). Raises
        updater.UpdateError for anything else."""
        raise NotImplementedError

    def swap_in(self, app, update):
        """Puts the update where `app` is: in one step on a Mac, and on Windows by its installer,
        once this process has exited. Raises OSError when it can't."""
        raise NotImplementedError


# ── sync folders (pure: what both systems' sync_folders do with what each one found) ──

def sync_folders_found(found, documents=None):
    """SyncFolder for each `(tool, folder)` a system found, best first: only folders that are
    there, each once (OneDrive's environment variables name one folder two ways), and first the
    one whose tool keeps `documents` (Windows' Documents moved into OneDrive, a Mac's Desktop &
    Documents in iCloud Drive), which suggests the budget folder in Documents, where people look."""
    kept = []
    for tool, folder in found:
        folder = Path(folder)
        if not _is_dir(folder) or any(_same(folder, k.folder) for k in kept):
            continue
        keeps = documents is not None and _keeps(folder, Path(documents))
        kept.append(SyncFolder(tool, folder, (Path(documents) if keeps else folder) / APP_NAME))
    return sorted(kept, key=lambda k: documents is None or k.place.parent != Path(documents))


def onedrive_name(name):
    """What a OneDrive folder's name says it is: "OneDrive" for the person's own ("OneDrive",
    Windows' "OneDrive - Personal", a Mac's "OneDrive-Personal"), "OneDrive - Contoso" for a work or
    school one ("OneDrive - Contoso", a Mac's "OneDrive-Contoso")."""
    match = re.fullmatch(r"OneDrive\s*-\s*(.+)", str(name).strip(), re.IGNORECASE)
    org = match[1].strip() if match else ""
    return "OneDrive" if org.lower() in ("", "personal") else f"OneDrive - {org}"


def dropbox_folders(info_file):
    """The folders Dropbox's info.json at `info_file` names, the person's own first, then a team's:
    [] when it isn't there or isn't one."""
    try:
        info = json.loads(Path(info_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(info, dict):
        return []
    accounts = [info.get(kind) for kind in ("personal", "business")]
    return [a["path"] for a in accounts if isinstance(a, dict) and isinstance(a.get("path"), str) and a["path"]]


def _is_dir(path):
    try:
        return Path(path).is_dir()
    except OSError:  # a drive that won't answer
        return False


def _same(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _keeps(folder, documents):
    """Whether a sync tool's `folder` keeps Documents: Documents is inside it (Windows' Known Folder
    moved into OneDrive), or it has Documents itself under that name (iCloud Drive's Documents is a
    link to a Mac's ~/Documents)."""
    try:
        where = documents.resolve()
        return where.is_relative_to(folder.resolve()) or (folder / documents.name).resolve() == where
    except (OSError, RuntimeError):
        return False


_this = None


def this():
    """This computer: the one place the system is picked."""
    global _this
    if _this is None:
        if sys.platform == "darwin":
            from computer_mac import Mac
            _this = Mac()
        elif sys.platform == "win32":
            from computer_windows import Windows
            _this = Windows()
        else:
            raise RuntimeError(f"{APP_NAME} runs on a Mac or a Windows PC, not {sys.platform}.")
    return _this
