# SPDX-License-Identifier: GPL-3.0-only
"""What a Mac or a Windows PC does differently, behind one interface (computer.py, issue #182).
Throwaway folders only: nothing here writes to the real data, Documents or Downloads folders."""

import inspect
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import computer
import budget_folder
import computer_mac
import computer_windows
from computer_mac import Mac
from computer_windows import Windows

APP_FILES = Path(__file__).resolve().parents[2] / "Application Files"
MAC_ONLY = re.compile(r"^\s*(import|from)\s+(AppKit|Foundation|WebKit|Quartz|objc|PyObjCTools|fcntl)\b"
                      r"|webview\.platforms\.cocoa|/usr/bin/|/usr/sbin/|/usr/libexec/|/bin/sh\b", re.M)
WINDOWS_ONLY = re.compile(r"^\s*(import|from)\s+(ctypes|msvcrt|winreg|winsound|_winapi)\b|windll", re.M)


def test_the_mac_and_windows_each_keep_to_their_own_file():
    """Issue #182: outside computer_mac.py, nothing uses AppKit, Foundation, objc, PyObjCTools or
    fcntl, or runs a command-line tool only a Mac has; outside computer_windows.py, nothing uses
    Windows' APIs."""
    for path in sorted(APP_FILES.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if path.name != "computer_mac.py":
            assert not MAC_ONLY.search(text), f"{path.name}: {MAC_ONLY.search(text).group(0)!r} is the Mac's"
        if path.name != "computer_windows.py":
            assert not WINDOWS_ONLY.search(text), f"{path.name}: {WINDOWS_ONLY.search(text).group(0)!r} is Windows'"


def test_the_system_is_picked_in_one_place():
    for path in sorted(APP_FILES.glob("*.py")):
        if path.name != "computer.py":
            assert "sys.platform" not in path.read_text(encoding="utf-8"), path.name
    assert isinstance(computer.this(), {"darwin": Mac, "win32": Windows}[sys.platform])
    assert computer.this() is computer.this()


def test_each_system_does_only_what_the_interface_has():
    """Nothing is called on one system that the other doesn't have, even as NotImplementedError."""
    interface = {name for name, _ in inspect.getmembers(computer.Computer) if not name.startswith("_")}
    for system in (Mac, Windows):
        extra = {name for name in vars(system) if not name.startswith("_")} - interface
        assert not extra, f"{system.__name__} has {sorted(extra)}, which computer.Computer doesn't"
    assert {name for name in vars(Mac) if not name.startswith("_")} == interface  # the Mac does it all


def test_one_copy_at_a_time(tmp_path):
    this = computer.this()
    first = this.lock(tmp_path / ".lock")
    assert first is not None
    assert this.lock(tmp_path / ".lock") is None  # a second copy, while the first is open
    first.close()                                  # the first one quit
    again = this.lock(tmp_path / ".lock")
    assert again is not None
    again.close()


@pytest.mark.skipif(sys.platform != "darwin", reason="AppKit is the Mac's")
def test_a_mac_quits_through_nsapp_on_its_main_thread(monkeypatch):
    """What test_backups' quit routes leave to the fake computer, on a real Mac."""
    import AppKit
    from PyObjCTools import AppHelper

    calls = []

    class NSApp:
        def terminate_(self, sender):
            calls.append("terminate")

    monkeypatch.setattr(AppKit, "NSApp", NSApp())
    monkeypatch.setattr(AppHelper, "callAfter", lambda fn, *args: calls.append("later") or fn(*args))
    mac = Mac()
    mac.on_main_thread(mac.quit)
    assert calls == ["later", "terminate"]


def test_a_macs_folders(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    mac = Mac()
    assert mac.data_dir() == tmp_path / "Library" / "Application Support" / "I Need A Budget"
    assert mac.log_dir() == tmp_path / "Library" / "Logs" / "I Need A Budget"
    assert mac.documents_dir() == tmp_path / "Documents"
    assert mac.downloads_dir() == tmp_path / "Downloads"
    assert list(tmp_path.iterdir()) == []  # working them out makes nothing


def test_windows_folders_are_where_windows_says(tmp_path, monkeypatch):
    """Never worked out from the home folder: OneDrive can move Documents, and `~/Documents` is then
    another, unsynced folder that backups would quietly go to."""
    import computer_windows

    said = {computer_windows.DOCUMENTS: tmp_path / "OneDrive" / "Documents",
            computer_windows.DOWNLOADS: tmp_path / "D" / "Downloads",
            computer_windows.LOCAL_APP_DATA: tmp_path / "AppData" / "Local"}
    monkeypatch.setattr(computer_windows, "known_folder", said.__getitem__)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    windows = Windows()
    assert windows.documents_dir() == tmp_path / "OneDrive" / "Documents"
    assert windows.downloads_dir() == tmp_path / "D" / "Downloads"
    assert windows.data_dir() == tmp_path / "AppData" / "Local" / "I Need A Budget"
    assert windows.log_dir() == windows.data_dir() / "Logs"
    assert list(tmp_path.iterdir()) == []  # working them out makes nothing


@pytest.mark.skipif(sys.platform != "win32", reason="asks Windows itself")
def test_windows_answers_for_each_folder():
    windows = Windows()
    for folder in (windows.documents_dir(), windows.downloads_dir()):
        assert folder.is_absolute() and folder.name
    assert windows.data_dir() == Path(os.environ["LOCALAPPDATA"]) / "I Need A Budget"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' own folders")
def test_a_folder_windows_doesnt_know_is_an_error_not_a_guess():
    from computer_windows import known_folder
    import uuid

    with pytest.raises(OSError, match="didn't say where"):
        known_folder(uuid.UUID(int=1))  # no folder of Windows' has this ID


def test_settings_default_to_the_systems_downloads_folder(tmp_path, monkeypatch):
    from settings import Settings

    monkeypatch.setattr(computer.this(), "downloads_dir", lambda: tmp_path / "Downloads from the system")
    assert Settings(tmp_path / "settings.json").downloads_dir() == tmp_path / "Downloads from the system"


def test_the_machines_own_id():
    """budget_folder.py makes this computer a new id in saves when the machine's isn't the one its
    data folder was made on (a copied data folder)."""
    printed = '  |   "IOPlatformUUID" = "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"\n'
    assert computer_mac.platform_uuid(printed) == "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE"
    assert computer_mac.platform_uuid("") is None
    found = computer.this().machine_id()
    assert found is None or (isinstance(found, str) and found)
    assert computer.this().machine_id() == found  # the same every time


def test_the_computers_name_is_the_one_its_settings_show(monkeypatch):
    """What the window says a budget was "saved on", and what this computer's files in the budget
    folder are named by: a Mac's Computer Name (System Settings → General → About), never its
    network name, which changes with the network; a Windows PC's device name."""
    ran = []

    def scutil(arguments, **kwargs):
        ran.append(arguments)
        return subprocess.CompletedProcess(arguments, 0, stdout="Sample's MacBook Air\n")

    monkeypatch.setattr(computer_mac, "_run", scutil)
    assert Mac().computer_name() == "Sample's MacBook Air"
    assert ran == [["/usr/sbin/scutil", "--get", "ComputerName"]]
    monkeypatch.setattr(computer_mac, "_run", lambda a, **k: subprocess.CompletedProcess(a, 1, stdout=""))
    assert Mac().computer_name() is None

    def missing(arguments, **kwargs):
        raise FileNotFoundError(arguments[0])

    monkeypatch.setattr(computer_mac, "_run", missing)
    assert Mac().computer_name() is None
    monkeypatch.setattr(computer_windows.platform, "node", lambda: "SAMPLE-PC")
    assert Windows().computer_name() == "SAMPLE-PC"


def test_this_computer_has_a_name_of_its_own():
    name = computer.this().computer_name()
    assert name is None or (isinstance(name, str) and name and name == name.strip())


def test_the_budget_folder_names_this_computer_as_its_settings_do(monkeypatch):
    """INAB_COMPUTER first (two copies on one budget folder), then the system's settings, then the
    network's name for it, without a Mac's ".local"."""
    monkeypatch.delenv("INAB_COMPUTER", raising=False)
    monkeypatch.setattr(computer.this(), "computer_name", lambda: "Sample's MacBook Air")
    assert budget_folder.this_computer() == "Sample's MacBook Air"
    monkeypatch.setenv("INAB_COMPUTER", "PC-B")
    assert budget_folder.this_computer() == "PC-B"
    monkeypatch.delenv("INAB_COMPUTER")
    monkeypatch.setattr(computer.this(), "computer_name", lambda: None)
    monkeypatch.setattr(budget_folder.platform, "node", lambda: "sample-mac.local")
    assert budget_folder.this_computer() == "sample-mac"
    assert budget_folder.computer_tag("Sample's MacBook Air", "abcdef123") == "Sample's MacBook Air abcdef"


# ── the Windows app (issue #187) ──

WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="asks Windows itself")


def test_a_windows_frame_is_kept_as_text_and_read_back():
    from computer_windows import frame_text, read_frame

    assert frame_text((192, 104, 2176, 1183), False) == "192 104 2176 1183"
    assert read_frame(frame_text((-1900, 20, 1400, 900), True)) == ((-1900, 20, 1400, 900), True)  # left of the main screen
    for nonsense in (None, "", "1 2 3", "1 2 3 4 5", "1 2 3 4 minimised", "a b c d", "0 0 0 900", "1 2 3 4 maximized x"):
        assert read_frame(nonsense) is None, nonsense


def test_a_windows_frame_is_kept_on_a_screen():
    from computer_windows import keep_on_a_screen

    main_screen, left_screen = (0, 0, 2560, 1392), (-1920, 0, 1920, 1032)  # each without its taskbar
    assert keep_on_a_screen((100, 80, 1600, 900), [main_screen, left_screen], main_screen) == (100, 80, 1600, 900)
    assert keep_on_a_screen((-1800, 50, 1600, 900), [main_screen, left_screen], main_screen) == (-1800, 50, 1600, 900)
    # The monitor on the left unplugged: back onto the main screen.
    assert keep_on_a_screen((-1800, 50, 1600, 900), [main_screen], main_screen) == (0, 50, 1600, 900)
    # Mostly on the left screen, too tall for it: moved and shrunk onto it.
    assert keep_on_a_screen((-1700, 100, 1600, 1200), [main_screen, left_screen], main_screen) == (-1700, 0, 1600, 1032)
    # Under the taskbar, or bigger than a laptop's screen: moved up, and shrunk to fit.
    laptop = (0, 0, 1536, 816)
    assert keep_on_a_screen((200, 300, 2176, 1183), [laptop], laptop) == (0, 0, 1536, 816)
    assert keep_on_a_screen((100, 400, 1000, 660), [laptop], laptop) == (100, 156, 1000, 660)


def test_a_windows_first_window_is_most_of_the_screen_in_the_middle():
    from computer_windows import centred, first_size

    assert first_size((1000, 660), 0.85, (2560, 1392), 96) == (2176, 1183)
    assert first_size((1000, 660), 0.85, (3840, 2088), 144) == (2176, 1183)  # 150%: pywebview scales it back up
    assert first_size((1000, 660), 0.85, (1024, 728), 96) == (1000, 660)     # never below the smallest size
    assert first_size((1000, 660), 0.85, (800, 560), 96) == (800, 560)       # unless the screen is smaller
    assert centred(2176, 1183, (0, 0, 2560, 1392)) == (192, 104, 2176, 1183)
    assert centred(1000, 660, (-1920, 40, 1920, 1032)) == (-1460, 226, 1000, 660)


def test_windows_opens_only_web_pages_in_the_browser():
    with pytest.raises(ValueError):
        Windows().open_web_page("file:///C:/Windows/System32/calc.exe")


def test_windows_knows_where_the_installed_app_is(monkeypatch, tmp_path):
    windows = Windows()
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert windows.installed_app() is None  # from source
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "Programs" / "I Need A Budget" / "I Need A Budget.exe"))
    assert windows.installed_app() == (tmp_path / "Programs" / "I Need A Budget").resolve()
    assert windows.moved_to_install_folder(windows.installed_app()) is False  # the installer put it there


@pytest.fixture
def windows_for_tests(monkeypatch):
    """A Windows whose settings are its own, not the app's: removed afterwards."""
    import winreg

    windows = Windows()
    monkeypatch.setattr(windows, "_settings_key", r"Software\I Need A Budget tests")
    yield windows
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, windows._settings_key)
    except OSError:
        pass


@WINDOWS
def test_windows_keeps_the_window_in_this_computers_settings(windows_for_tests):
    assert windows_for_tests._setting("Main window") is None
    windows_for_tests._set_setting("Main window", "192 104 2176 1183 maximized")
    assert windows_for_tests._setting("Main window") == "192 104 2176 1183 maximized"


@WINDOWS
def test_the_copy_holding_the_lock_tells_the_installer_its_running(tmp_path, real_copy):
    """The installer's AppMutex: it waits for the app to be closed rather than replace it while it
    runs. A real copy's mutex is the installer's; a test's copy holds one of its own (conftest.py)."""
    import ctypes

    from computer_windows import RUNNING_MUTEX

    assert real_copy.mutex == RUNNING_MUTEX
    windows = Windows()
    held = windows.lock(tmp_path / ".lock")
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenMutexW.restype = ctypes.c_void_p
    found = kernel32.OpenMutexW(0x00100000, False, windows._running_mutex)  # SYNCHRONIZE: what Inno Setup asks for
    assert found
    kernel32.CloseHandle(ctypes.c_void_p(found))
    held.close()


def test_no_test_takes_a_real_copys_lock_or_mutex(real_copy):
    """conftest.py's guard. A test holding the real data folder's lock would keep the app from
    opening; one holding RUNNING_MUTEX keeps Windows' installer and uninstaller from running."""
    import computer_windows

    this = computer.this()
    assert real_copy.lock == (this.data_dir() / ".lock").resolve()
    for system in (Mac, Windows):
        assert hasattr(system.lock, "__wrapped__")  # guarded, so the real lock is never reached below
    with pytest.raises(AssertionError, match="real copy's lock"):
        this.lock(this.data_dir() / ".lock")
    assert Windows._running_mutex != real_copy.mutex == computer_windows.RUNNING_MUTEX
    assert hasattr(computer_windows._create_mutex, "__wrapped__")
    with pytest.raises(AssertionError, match="real copy's mutex"):
        computer_windows._create_mutex(computer_windows.RUNNING_MUTEX)



def test_a_windows_windows_smallest_size_fits_its_screen():
    """The page's smallest size, with the frame around it, unless the screen is smaller: a 1920×1080
    laptop at 150% leaves about 672 of the page's pixels' height without the taskbar."""
    from computer_windows import keep_on_a_screen, screen_for, smallest_window

    big, laptop = (0, 0, 2560, 1392), (0, 0, 1280, 672)
    assert smallest_window((1000, 660), (16, 39), big) == (1016, 699)
    assert smallest_window((1000, 660), (16, 39), laptop) == (1016, 672)
    left = (-1920, 0, 1920, 1032)
    assert screen_for((-1800, 50, 1600, 900), [big, left], big) == left
    assert screen_for((-1800, 50, 1600, 900), [big], big) == big  # that screen's gone
    frame = keep_on_a_screen((100, 200, 1016, 699), [laptop], laptop)
    assert frame == (100, 0, 1016, 672) and frame[3] >= smallest_window((1000, 660), (16, 39), laptop)[1]


def pywebviews_windows_side(monkeypatch, side):
    """What importing pywebview's Windows side gives: a module, or None for an import that fails."""
    import webview.platforms

    monkeypatch.delattr(webview.platforms, "winforms", raising=False)
    monkeypatch.setitem(sys.modules, "webview.platforms.winforms", side)


def test_without_webview2_windows_says_what_is_missing_instead_of_failing(monkeypatch):
    """Without WebView2 pywebview goes for Internet Explorer's engine (is_chromium false), which the
    build leaves out, so importing its Windows side fails. The app says what's missing, offers
    Microsoft's page, and stops before the window."""
    from types import SimpleNamespace

    import computer_windows

    asked, opened = [], []
    pywebviews_windows_side(monkeypatch, SimpleNamespace(is_chromium=False))  # from source, the fallback there
    monkeypatch.setattr(computer_windows, "_ask", lambda text, yes_or_no=True: asked.append(text) or True)
    windows = Windows()
    monkeypatch.setattr(windows, "open_web_page", opened.append)
    assert windows.can_draw_the_page() is False
    assert "needs Microsoft Edge WebView2" in asked[0]
    assert opened == ["https://developer.microsoft.com/microsoft-edge/webview2/"]

    monkeypatch.setattr(computer_windows, "_ask", lambda text, yes_or_no=True: False)  # No: nothing opens
    assert windows.can_draw_the_page() is False and len(opened) == 1


def test_what_import_error_means_webview2_is_missing():
    from computer_windows import webview2_missing

    left_out = ImportError("cannot import name 'mshtml' from 'webview.platforms'", name="webview.platforms")
    left_out.name_from = "mshtml"  # what Python 3.12 and later say for `from . import mshtml`
    assert webview2_missing(left_out)
    assert webview2_missing(ModuleNotFoundError("No module named 'webview.platforms.mshtml'",
                                                name="webview.platforms.mshtml"))
    assert not webview2_missing(ModuleNotFoundError("No module named 'clr'", name="clr"))
    assert not webview2_missing(ImportError("import of webview.platforms.winforms halted",
                                            name="webview.platforms.winforms"))


def test_a_copy_missing_something_else_says_its_damaged_not_webview2(monkeypatch):
    """A broken build (pythonnet missing, say) isn't a reason to send the person to Microsoft."""
    import computer_windows

    told = []
    pywebviews_windows_side(monkeypatch, None)  # importing it fails, and not for WebView2
    monkeypatch.setattr(computer_windows, "_ask", lambda text, yes_or_no=True: told.append((text, yes_or_no)))
    windows = Windows()
    monkeypatch.setattr(windows, "open_web_page", lambda url: pytest.fail("not Microsoft's page"))
    assert windows.can_draw_the_page() is False
    assert told == [("I Need A Budget can't open its window: part of it is missing or damaged.\n\n"
                     "Install it again from its latest release.", False)]


def test_a_mac_can_always_draw_the_page():
    assert Mac().can_draw_the_page() is True


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' clipboard")
def test_windows_copies_text_to_the_clipboard_for_real():
    """Copy's last resort on Windows (issue #212), read back as Windows has it, emoji included."""
    import ctypes
    from ctypes import wintypes

    text = "Read the instructions in Set up with AI 🙂"
    Windows().copy_text(text)
    user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes, kernel32.GlobalLock.restype = [wintypes.HGLOBAL], ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    assert user32.OpenClipboard(None)
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        assert ctypes.wstring_at(kernel32.GlobalLock(handle)) == text
        kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows' Recycle Bin")
def test_windows_moves_a_folder_to_the_recycle_bin_for_real(tmp_path):
    """Never a dialog: one would keep the thread waiting, and the timeout makes that a failure, not a hang."""
    import threading

    folder = tmp_path / "Set up with AI"
    folder.mkdir()
    (folder / "Setup for I Need A Budget.json").write_text("{}", encoding="utf-8")
    failed = []

    def run():
        try:
            Windows().trash(folder)
        except OSError as e:
            failed.append(e)
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(30)
    assert not thread.is_alive(), "the Recycle Bin is waiting on something: a dialog?"
    assert failed == [] and not folder.exists()
