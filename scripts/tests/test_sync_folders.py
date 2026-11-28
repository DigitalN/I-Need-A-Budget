# SPDX-License-Identifier: GPL-3.0-only
"""Where the window suggests the budget folder: in a folder a sync tool keeps (OneDrive, Google Drive,
iCloud Drive, Dropbox), found by computer.sync_folders on each system, in Documents when the tool keeps
Documents. Made-up folders only: every test points the home folder, the environment and Windows' own
answers at a throwaway folder, so no real sync folder is ever looked at, and nothing is written."""

import importlib.util
import json
import os
from pathlib import Path

import pytest

import budget_folder
import computer
import computer_windows
from computer import APP_NAME, SyncFolder
from computer_mac import Mac
from computer_windows import Windows
from db import Database
from helpers import call
from service import BudgetService
from settings import Settings

MAIN = Path(__file__).resolve().parents[2] / "Application Files" / "main.py"


def folders(*paths):
    for path in paths:
        path.mkdir(parents=True)
    return paths


def tree(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


# ── what both systems do with what they found ──

def test_only_folders_that_are_there_count_each_once(tmp_path):
    onedrive, dropbox = folders(tmp_path / "OneDrive", tmp_path / "Dropbox")
    found = computer.sync_folders_found([("OneDrive", onedrive), ("OneDrive", tmp_path / "OneDrive"),
                                         ("Google Drive", tmp_path / "G" / "My Drive"), ("Dropbox", dropbox)])
    assert found == [SyncFolder("OneDrive", onedrive, onedrive / APP_NAME),
                     SyncFolder("Dropbox", dropbox, dropbox / APP_NAME)]
    assert computer.sync_folders_found([]) == []


def test_a_tool_keeping_documents_comes_first_and_suggests_documents(tmp_path):
    """Windows' Documents moved into OneDrive: the budget folder is suggested where it always was, in
    Documents, which people know, and named as OneDrive's."""
    dropbox, onedrive, documents = folders(tmp_path / "Dropbox", tmp_path / "OneDrive", tmp_path / "OneDrive" / "Documents")
    found = computer.sync_folders_found([("Dropbox", dropbox), ("OneDrive", onedrive)], documents)
    assert found == [SyncFolder("OneDrive", onedrive, documents / APP_NAME),
                     SyncFolder("Dropbox", dropbox, dropbox / APP_NAME)]
    elsewhere = folders(tmp_path / "home" / "Documents")[0]  # Documents in no sync folder: nothing moves
    assert [f.place for f in computer.sync_folders_found([("Dropbox", dropbox), ("OneDrive", onedrive)], elsewhere)] \
        == [dropbox / APP_NAME, onedrive / APP_NAME]


def test_icloud_drive_keeping_a_macs_documents_suggests_documents(tmp_path):
    """Desktop & Documents in iCloud Drive: iCloud Drive's Documents is a link to ~/Documents."""
    documents, icloud = folders(tmp_path / "Documents", tmp_path / "Mobile Documents" / "com~apple~CloudDocs")
    try:
        (icloud / "Documents").symlink_to(documents, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this computer won't make a link here")
    found = computer.sync_folders_found([("iCloud Drive", icloud)], documents)
    assert found == [SyncFolder("iCloud Drive", icloud, documents / APP_NAME)]


@pytest.mark.parametrize("name, tool", [
    ("OneDrive", "OneDrive"), ("OneDrive - Personal", "OneDrive"), ("OneDrive-Personal", "OneDrive"),
    ("OneDrive - Sample School", "OneDrive - Sample School"), ("OneDrive-Sample School", "OneDrive - Sample School"),
    ("Cloud files", "OneDrive"),  # moved and renamed: still OneDrive's
])
def test_a_onedrive_is_named_as_the_person_knows_it(name, tool):
    assert computer.onedrive_name(name) == tool


def test_dropbox_says_where_its_folders_are(tmp_path):
    info = tmp_path / "info.json"
    info.write_text(json.dumps({"business": {"path": "/made-up/Dropbox (Sample Team)"},
                                "personal": {"path": "/made-up/Dropbox", "host": 1}}), encoding="utf-8")
    assert computer.dropbox_folders(info) == ["/made-up/Dropbox", "/made-up/Dropbox (Sample Team)"]
    for text in ("", "not json", "[]", '{"personal": {"path": 4}}', '{"personal": "x"}'):
        info.write_text(text, encoding="utf-8")
        assert computer.dropbox_folders(info) == []
    assert computer.dropbox_folders(tmp_path / "none.json") == []


# ── each system's own ──

def test_a_mac_finds_icloud_drive_first_then_cloudstorage(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    storage = tmp_path / "Library" / "CloudStorage"
    icloud, = folders(tmp_path / "Library" / "Mobile Documents" / "com~apple~CloudDocs")
    folders(storage / "OneDrive-Personal", storage / "OneDrive-Sample School",
            storage / "OneDrive-SharedLibraries-Sample School", storage / "GoogleDrive-someone@example.com" / "My Drive",
            storage / "Dropbox", tmp_path / "Documents")
    before = tree(tmp_path)
    found = Mac().sync_folders()
    assert [(f.tool, f.folder) for f in found] == [
        ("iCloud Drive", icloud), ("OneDrive", storage / "OneDrive-Personal"),
        ("Google Drive", storage / "GoogleDrive-someone@example.com" / "My Drive"), ("Dropbox", storage / "Dropbox"),
        ("OneDrive - Sample School", storage / "OneDrive-Sample School")]  # never SharedLibraries: other people's
    assert all(f.place == f.folder / APP_NAME for f in found)
    assert tree(tmp_path) == before  # only looks


def test_a_mac_finds_an_older_dropbox_and_none_at_all(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert Mac().sync_folders() == [] and list(tmp_path.iterdir()) == []
    elsewhere, = folders(tmp_path / "Elsewhere" / "Dropbox")
    (tmp_path / ".dropbox").mkdir()
    (tmp_path / ".dropbox" / "info.json").write_text(json.dumps({"personal": {"path": str(elsewhere)}}), encoding="utf-8")
    assert [(f.tool, f.folder) for f in Mac().sync_folders()] == [("Dropbox", elsewhere)]


@pytest.fixture
def a_pc(tmp_path, monkeypatch):
    """A made-up Windows PC in tmp_path: its home folder, environment, Documents and drives."""
    home = tmp_path / "home"
    for variable in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    documents = {computer_windows.DOCUMENTS: home / "Documents"}
    monkeypatch.setattr(computer_windows, "known_folder", lambda which: documents[which])
    monkeypatch.setattr(computer_windows, "_drives", lambda: [])
    return home, documents


def test_windows_finds_onedrive_first_and_documents_in_it(a_pc, monkeypatch):
    home, documents = a_pc
    own, work = home / "OneDrive", home / "OneDrive - Sample School"
    documents[computer_windows.DOCUMENTS] = own / "Documents"
    folders(own / "Documents", work, home / "My Drive", home / "iCloudDrive", home / "Dropbox")
    monkeypatch.setenv("OneDrive", str(own))
    monkeypatch.setenv("OneDriveConsumer", str(own))
    monkeypatch.setenv("OneDriveCommercial", str(work))
    before = tree(home)
    found = Windows().sync_folders()
    assert [(f.tool, f.place) for f in found] == [
        ("OneDrive", own / "Documents" / APP_NAME), ("Google Drive", home / "My Drive" / APP_NAME),
        ("iCloud Drive", home / "iCloudDrive" / APP_NAME), ("Dropbox", home / "Dropbox" / APP_NAME),
        ("OneDrive - Sample School", work / APP_NAME)]
    assert tree(home) == before  # only looks


def test_windows_finds_dropbox_by_its_info_and_none_at_all(a_pc):
    home, _ = a_pc
    assert Windows().sync_folders() == []
    team, = folders(home / "Dropbox (Sample Team)")
    (home / "AppData" / "Local" / "Dropbox").mkdir(parents=True)
    (home / "AppData" / "Local" / "Dropbox" / "info.json").write_text(
        json.dumps({"business": {"path": str(team)}}), encoding="utf-8")
    assert [(f.tool, f.folder) for f in Windows().sync_folders()] == [("Dropbox", team)]


def test_onedrives_environment_variables_name_each_folder_once():
    environ = {"OneDrive": r"C:\Users\Sample\OneDrive - Sample School", "OneDriveConsumer": r"C:\Users\Sample\OneDrive",
               "OneDriveCommercial": r"c:\users\sample\onedrive - sample school\\"}
    assert computer_windows.onedrives(environ) == [("OneDrive", r"C:\Users\Sample\OneDrive"),
                                                    ("OneDrive - Sample School", r"C:\Users\Sample\OneDrive - Sample School")]
    assert computer_windows.onedrives({"OneDrive": " "}) == [] == computer_windows.onedrives({})


def test_google_drive_is_looked_for_on_this_pcs_own_drives_only():
    assert computer_windows.drive_letters(0b10000101) == ["A", "C", "H"]
    fixed, remote, removable, cd = 3, 4, 2, 5
    drives = [("A", removable), ("C", fixed), ("D", cd), ("G", remote), ("H", fixed), ("Z", remote)]
    assert computer_windows.my_drive_letters(drives) == ["C", "G", "H"]  # G: is Drive for desktop's own letter


# ── the app's side: never a real one while trying it out ──

def test_made_up_sync_folders_come_only_from_inab_sync_folders(tmp_path, monkeypatch):
    onedrive, icloud = folders(tmp_path / "x OneDrive", tmp_path / "x iCloud")
    monkeypatch.delenv("INAB_SYNC_FOLDERS", raising=False)
    assert budget_folder.made_up_sync_folders() == []
    monkeypatch.setenv("INAB_SYNC_FOLDERS", os.pathsep.join(
        [f"OneDrive={onedrive}", f" iCloud Drive = {icloud} ", "Dropbox=" + str(tmp_path / "not there"), "junk", "="]))
    assert budget_folder.made_up_sync_folders() == [SyncFolder("OneDrive", onedrive, onedrive / APP_NAME),
                                                    SyncFolder("iCloud Drive", icloud, icloud / APP_NAME)]


def test_which_sync_tool_keeps_a_folder(tmp_path):
    onedrive, documents, other = folders(tmp_path / "OneDrive", tmp_path / "Documents", tmp_path / "Elsewhere")
    found = [SyncFolder("OneDrive", onedrive, onedrive / APP_NAME), SyncFolder("iCloud Drive", tmp_path / "iCloud", documents / APP_NAME)]
    assert budget_folder.synced_by(onedrive / "Budget", found) == "OneDrive"
    assert budget_folder.synced_by(onedrive, found) == "OneDrive"
    assert budget_folder.synced_by(documents / APP_NAME, found) == "iCloud Drive"  # Documents, kept by iCloud Drive
    assert budget_folder.synced_by(other, found) is None and budget_folder.synced_by(other, []) is None
    assert budget_folder.places(found, onedrive / APP_NAME) == found[1:]  # Move… never offers where it is
    assert budget_folder.places(found) == found


def a_service(tmp_path, found=None):
    data = tmp_path / "data"
    hooks = {"sync_folders": lambda: found} if found is not None else {}
    return BudgetService(Database(data / "budget.db"), Settings(data / "settings.json"), data, hooks=hooks,
                         computer_name="PC-A")


def test_the_window_is_offered_each_sync_folder_and_told_which_keeps_a_folder(tmp_path, caplog):
    onedrive, dropbox, other = folders(tmp_path / "OneDrive", tmp_path / "Dropbox", tmp_path / "Elsewhere")
    found = computer.sync_folders_found([("OneDrive", onedrive), ("Dropbox", dropbox)])
    service = a_service(tmp_path, found)
    caplog.set_level("INFO", logger="inab")
    assert call(service, "budget_folder_places") == [{"tool": "OneDrive", "folder": str(onedrive / APP_NAME)},
                                                     {"tool": "Dropbox", "folder": str(dropbox / APP_NAME)}]
    assert "Sync folders on this computer: OneDrive, Dropbox" in caplog.text  # their names, never where
    assert call(service, "look_in_budget_folder", str(other))["synced_by"] is None
    assert call(service, "look_in_budget_folder", str(dropbox / "Mine"))["synced_by"] == "Dropbox"
    call(service, "move_budget_folder", str(onedrive / APP_NAME))
    assert call(service, "budget_folder_places") == [{"tool": "Dropbox", "folder": str(dropbox / APP_NAME)}]


def test_the_page_says_when_only_this_computer_has_the_budget():
    """Said once the budget is there, never asked, and up long enough to read (toast's `long`)."""
    page = (MAIN.parent / "index.html").read_text(encoding="utf-8")
    assert "if (look.synced_by) toast(`Your budget is in ${where}`);" in page
    assert ("else toast(`Your budget is in ${where}. That folder isn't in OneDrive, Google Drive, iCloud Drive or "
            "Dropbox: only this computer has it.`, { long: true });") in page
    assert "buttons.length || opts.long ? 7000" in page
    assert page.count("call('budget_folder_places')") == 3  # setting up, the 1.5.0 pop-up, Move…


def test_without_the_hook_nothing_is_looked_for(tmp_path, monkeypatch):
    monkeypatch.setattr(computer.Computer, "sync_folders", lambda self: pytest.fail("looked for real ones"))
    service = a_service(tmp_path)
    assert call(service, "budget_folder_places") == []
    assert call(service, "look_in_budget_folder", str(tmp_path))["synced_by"] is None
    broken = a_service(tmp_path / "broken", None)
    broken.hooks["sync_folders"] = lambda: 1 / 0
    assert call(broken, "budget_folder_places") == []  # logged; the window suggests its usual folder


def test_with_inab_data_dir_the_app_only_suggests_made_up_sync_folders(tmp_path, monkeypatch):
    """The suggestion stays `<data> budget folder` when none is made up, and the real ones aren't looked for."""
    made_up, = folders(tmp_path / "x OneDrive")
    monkeypatch.setenv("INAB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("INAB_SYNC_FOLDERS", f"OneDrive={made_up}")
    spec = importlib.util.spec_from_file_location("inab_main_for_sync_folders", MAIN)
    main = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(main)
    assert main.SUGGESTED_FOLDER == tmp_path / "data budget folder" and not main.REAL_SYNC_FOLDERS
    app = main.BudgetApp.__new__(main.BudgetApp)
    app._computer = type("Computer", (), {"sync_folders": lambda self: pytest.fail("looked for real ones")})()
    assert app._sync_folders() == [SyncFolder("OneDrive", made_up, made_up / APP_NAME)]
    monkeypatch.delenv("INAB_SYNC_FOLDERS")
    assert app._sync_folders() == []
