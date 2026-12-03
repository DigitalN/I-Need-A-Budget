# SPDX-License-Identifier: GPL-3.0-only
"""The dev preview never reads or moves files from the real Downloads folder. Made-up files only,
in a throwaway HOME."""

import importlib.util
import json
from pathlib import Path

import pytest

import computer

SCRIPT = Path(__file__).resolve().parents[1] / "preview.py"


def _preview():
    spec = importlib.util.spec_from_file_location("inab_preview", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    (home / "Downloads" / "SAMPLE statement.csv").write_text("Date,Description,Amount\n2026-10-01,SAMPLE,-1.00\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Windows' home folder
    monkeypatch.setattr(computer.this(), "downloads_dir", lambda: home / "Downloads")  # where Windows says it is
    return home


def test_a_preview_without_a_downloads_folder_gets_its_own_empty_one(home, tmp_path):
    """Issue #74: it used ~/Downloads, and onboarding moved the bank files there into the preview's folder."""
    preview = _preview()
    data = tmp_path / "preview-data"
    settings = preview.prepare(data)
    assert settings.downloads_dir() == data / "downloads"
    assert (data / "downloads").is_dir() and list((data / "downloads").iterdir()) == []
    assert settings.downloads_dir() != Path.home() / "Downloads"
    assert [p.name for p in (home / "Downloads").iterdir()] == ["SAMPLE statement.csv"]  # untouched
    # The next start keeps it.
    assert preview.prepare(data).downloads_dir() == data / "downloads"


def test_a_folder_chosen_in_the_preview_settings_is_kept(home, tmp_path):
    preview = _preview()
    data = tmp_path / "preview-data"
    data.mkdir()
    mine = tmp_path / "copies of bank files"
    mine.mkdir()
    (data / "settings.json").write_text(json.dumps({"downloads_dir": str(mine)}))
    assert preview.prepare(data).downloads_dir() == mine


def test_the_preview_refuses_the_real_downloads_folder(home, tmp_path):
    preview = _preview()
    for chosen in (str(home / "Downloads"), "~/Downloads", str(home / "Downloads") + "/"):
        data = tmp_path / ("data" + str(abs(hash(chosen))))
        data.mkdir()
        (data / "settings.json").write_text(json.dumps({"downloads_dir": chosen}))
        with pytest.raises(SystemExit, match="Downloads"):
            preview.prepare(data)


def test_the_previews_chooser_reads_what_was_chosen_and_a_cancel(monkeypatch, tmp_path):
    """#212's validation: Choose files… did nothing in the preview. On a Mac it opens the system's chooser through
    osascript; here its answer is made up."""
    import subprocess
    preview = _preview()
    answers = iter([subprocess.CompletedProcess([], 0, f"{tmp_path}/a.csv\n{tmp_path}/b.zip\n", ""),
                    subprocess.CompletedProcess([], 1, "", "User canceled."),
                    subprocess.CompletedProcess([], 0, f"{tmp_path}/Budget/\n", "")])
    scripts = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: scripts.append(args[-1]) or next(answers))
    assert preview.mac_choose("files", tmp_path) == [f"{tmp_path}/a.csv", f"{tmp_path}/b.zip"]
    where = str(tmp_path).replace("\\", "\\\\").replace('"', '\\"')  # as the script writes it: a Windows path's \ doubled
    assert "with multiple selections allowed" in scripts[0] and f'POSIX file "{where}"' in scripts[0]
    assert preview.mac_choose("files", tmp_path / "gone") == []  # cancelled; the nearest folder that's there
    assert preview.mac_choose("folder", tmp_path) == f"{tmp_path}/Budget"
