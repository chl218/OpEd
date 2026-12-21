import json
from pathlib import Path

from PySide6.QtCore import Qt

from conftest import raise_
from oped.gui import main_window
from oped.gui.main_window import MainWindow
from oped.media import ToolsMissing
from oped.project import Cut, EpisodeState, Project, Reference, load_project


def test_missing_ffmpeg_shows_banner_not_crash(qtbot, monkeypatch):
    monkeypatch.setattr(main_window, "find_tools", raise_(ToolsMissing(["ffmpeg"])))
    w = MainWindow()
    qtbot.addWidget(w)
    assert "install ffmpeg" in w.banner.text().lower()
    assert not w.action_scan.isEnabled()
    assert not w.action_export.isEnabled()


def test_open_folder_lists_and_autosaves(qtbot, tmp_path):
    for n in ("E2.mkv", "E10.mkv", "E1.mkv"):
        (tmp_path / n).write_bytes(b"")
    w = MainWindow()
    qtbot.addWidget(w)
    w.open_folder(tmp_path)
    assert [w.episode_list.item(i).data(Qt.UserRole) for i in range(3)] == [
        "E1.mkv",
        "E2.mkv",
        "E10.mkv",
    ]
    w.project.episodes["E1.mkv"].flags.append("No OP 1 found")
    w.mark_dirty()
    qtbot.waitUntil(lambda: (tmp_path / "oped-project.json").exists(), timeout=2000)
    w.episode_list.refresh(w.project)
    assert "No OP 1 found" in w.episode_list.item(0).text()


def test_empty_folder_and_corrupt_project_do_not_crash(qtbot, tmp_path):
    w = MainWindow()
    qtbot.addWidget(w)
    w.open_folder(tmp_path)
    assert w.episode_list.count() == 0
    assert "No video files" in w.banner.text()
    (tmp_path / "E1.mkv").write_bytes(b"")
    (tmp_path / "oped-project.json").write_text("{not json", encoding="utf-8")
    w.open_folder(tmp_path)
    assert w.episode_list.count() == 1
    assert "project" in w.banner.text().lower()


def test_badges_and_sidecar_tooltip(qtbot, tmp_path):
    for n in ("E1.mkv", "E2.mkv", "E3.mkv"):
        (tmp_path / n).write_bytes(b"")
    (tmp_path / "E1.ass").write_text("", encoding="utf-8")
    w = MainWindow()
    qtbot.addWidget(w)
    w.open_folder(tmp_path)
    from oped.project import Reference

    p = w.project
    p.references = [Reference("r1", "OP", "OP", "E1.mkv", 0, 90), Reference("r2", "ED", "ED", "E1.mkv", 1300, 1390)]
    p.episodes["E1.mkv"].cuts = [Cut("a", 0, 90, "approved", "r1", 0.9), Cut("b", 1300, 1390, "approved", "r2", 0.9)]
    p.episodes["E1.mkv"].scanned = True
    p.episodes["E2.mkv"].cuts = [Cut("c", 0, 90, "proposed", "r1", 0.7)]
    p.episodes["E3.mkv"].scanned = True
    w.episode_list.refresh(p)
    assert "✓ OP" in w.episode_list.item(0).text() and "✓ ED" in w.episode_list.item(0).text()
    assert "E1.ass" in w.episode_list.item(0).toolTip()
    assert "●" in w.episode_list.item(1).text()
    assert "copied unchanged" in w.episode_list.item(2).text()


def test_choose_ffmpeg_retries_and_enables(qtbot, monkeypatch, tmp_path):
    calls = []

    def fake(ffmpeg=None, ffprobe=None):
        calls.append((ffmpeg, ffprobe))
        if ffmpeg is None:
            raise ToolsMissing(["ffmpeg"])
        return "TOOLS"

    monkeypatch.setattr(main_window, "find_tools", fake)
    monkeypatch.setattr(main_window, "_tool_works", lambda p: True)
    w = MainWindow()
    qtbot.addWidget(w)
    assert not w.action_scan.isEnabled()
    w.set_tool_paths("a/ffmpeg", "a/ffprobe")
    assert w.tools == "TOOLS"
    assert w.action_scan.isEnabled() is False  # no folder yet
    (tmp_path / "E1.mkv").write_bytes(b"")
    w.open_folder(tmp_path)
    assert w.action_scan.isEnabled()
    w2 = MainWindow()
    qtbot.addWidget(w2)
    assert w2.tools == "TOOLS"  # stored paths reused


import pytest


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", '{"episodes": 5}'])
def test_corrupt_project_backed_up_outside_season_folder(qtbot, tmp_path, monkeypatch, content):
    data = tmp_path / "data"
    monkeypatch.setattr(main_window.platformdirs, "user_data_dir", lambda *a, **k: str(data))
    season = tmp_path / "season"
    season.mkdir()
    (season / "E1.mkv").write_bytes(b"")
    (season / "oped-project.json").write_text(content, encoding="utf-8")
    w = MainWindow()
    qtbot.addWidget(w)
    w.open_folder(season)
    assert sorted(p.name for p in season.iterdir()) == ["E1.mkv", "oped-project.json"]
    backups = list((data / "backups").glob("*.json"))
    assert len(backups) == 1 and backups[0].read_text(encoding="utf-8") == content
    assert str(backups[0]) in w.banner.text()
    assert w.episode_list.count() == 1


def test_corrupt_project_backup_failure_is_reported(qtbot, tmp_path, monkeypatch):
    blocker = tmp_path / "blocker"
    blocker.write_text("x")  # a file where a directory is needed
    monkeypatch.setattr(main_window.platformdirs, "user_data_dir", lambda *a, **k: str(blocker))
    season = tmp_path / "season"
    season.mkdir()
    (season / "E1.mkv").write_bytes(b"")
    (season / "oped-project.json").write_text("{bad", encoding="utf-8")
    w = MainWindow()
    qtbot.addWidget(w)
    w.open_folder(season)
    assert "failed" in w.banner.text() and "backed up to" not in w.banner.text()
    assert sorted(p.name for p in season.iterdir()) == ["E1.mkv", "oped-project.json"]


def test_pending_edit_flushed_on_folder_switch(qtbot, tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "E1.mkv").write_bytes(b"")
    (b / "E1.mkv").write_bytes(b"")
    w = MainWindow()
    qtbot.addWidget(w)
    w.open_folder(a)
    w.project.episodes["E1.mkv"].flags.append("pending")
    w.mark_dirty()
    w.open_folder(b)
    saved = json.loads((a / "oped-project.json").read_text(encoding="utf-8"))
    assert saved["episodes"]["E1.mkv"]["flags"] == ["pending"]


def test_invalid_tool_paths_not_saved_and_fall_back_to_path(qtbot, monkeypatch, tmp_path):
    seen = []

    def fake(ffmpeg=None, ffprobe=None):
        seen.append((ffmpeg, ffprobe))
        return "PATH_TOOLS"

    monkeypatch.setattr(main_window, "find_tools", fake)
    bogus = tmp_path / "nothing"
    w = MainWindow()
    qtbot.addWidget(w)
    w.set_tool_paths(str(bogus), str(bogus))
    assert main_window._settings().value("ffmpeg_path") is None
    assert w.tools == "PATH_TOOLS"
    s = main_window._settings()
    s.setValue("ffmpeg_path", str(bogus))
    s.setValue("ffprobe_path", str(bogus))
    seen.clear()
    w2 = MainWindow()
    qtbot.addWidget(w2)
    assert seen == [(None, None)]


def _slow_tool(tmp_path):
    import sys

    if sys.platform == "win32":
        f = tmp_path / "slow.bat"
        f.write_text("@echo off\r\nping -n 4 127.0.0.1 >nul\r\n")
    else:
        f = tmp_path / "slow.sh"
        f.write_text("#!/bin/sh\nsleep 3\n")
        f.chmod(0o755)
    return f


def test_hanging_tool_is_invalid_not_saved_and_refusal_shown(qtbot, monkeypatch, tmp_path):
    monkeypatch.setattr(main_window, "TOOL_CHECK_TIMEOUT", 0.5)
    monkeypatch.setattr(main_window, "find_tools", lambda ffmpeg=None, ffprobe=None: "PATH_TOOLS")
    slow = _slow_tool(tmp_path)
    assert main_window._tool_works(str(slow)) is False
    w = MainWindow()
    qtbot.addWidget(w)
    w.set_tool_paths(str(slow), str(slow))
    assert main_window._settings().value("ffmpeg_path") is None
    assert w.tools == "PATH_TOOLS"
    assert "not accepted" in w.banner.text()


def test_unreadable_project_file_is_not_treated_as_corrupt(qtbot, tmp_path, monkeypatch):
    """S3: a locked/offline project file must not be replaced by a fresh project that
    autosaves over it."""
    data = tmp_path / "data"
    monkeypatch.setattr(main_window.platformdirs, "user_data_dir", lambda *a, **k: str(data))
    season = tmp_path / "season"
    season.mkdir()
    (season / "E1.mkv").write_bytes(b"")
    good = '{"version": 1, "references": [], "episodes": {}}'
    (season / "oped-project.json").write_text(good, encoding="utf-8")
    monkeypatch.setattr(main_window, "load_project", raise_(PermissionError(13, "file is locked")))
    w = MainWindow()
    qtbot.addWidget(w)
    w.open_folder(season)
    assert w.project is None
    assert "file is locked" in w.banner.text() and "not saved" in w.banner.text()
    assert not w.action_scan.isEnabled() and not w.action_export.isEnabled()
    w.mark_dirty()
    w._autosave()
    assert (season / "oped-project.json").read_text(encoding="utf-8") == good
    assert not data.exists()  # no backup, no fallback save


def test_banner_says_where_the_project_is_saved_when_folder_is_readonly(qtbot, tmp_path, monkeypatch):
    elsewhere = tmp_path / "data" / "projects" / "abc.json"
    monkeypatch.setattr(main_window, "save_project", lambda project: elsewhere)
    (tmp_path / "E1.mkv").write_bytes(b"")
    w = MainWindow()
    qtbot.addWidget(w)
    w.open_folder(tmp_path)
    w._autosave()
    w._autosave()
    assert w.banner.text().count(str(elsewhere)) == 1


def test_settings_are_ini_files_under_the_redirected_test_dir(qtbot, monkeypatch, _isolated_qsettings):
    """S1: main_window._settings() is always NativeFormat (the registry on Windows), so
    the app must use an explicit IniFormat object, which the test fixture redirects."""
    from PySide6.QtCore import QSettings

    s = main_window._settings()
    assert s.format() == QSettings.Format.IniFormat
    assert Path(s.fileName()).resolve().is_relative_to(Path(_isolated_qsettings).resolve())
    monkeypatch.setattr(main_window, "find_tools", lambda ffmpeg=None, ffprobe=None: "TOOLS")
    monkeypatch.setattr(main_window, "_tool_works", lambda p: True)
    w = MainWindow()
    qtbot.addWidget(w)
    w.set_tool_paths("x/ffmpeg", "x/ffprobe")
    ini = Path(main_window._settings().fileName())
    assert ini.exists() and "x/ffmpeg" in ini.read_text(encoding="utf-8")


# ---------------------------------------------------------------- clear folder

@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(main_window.platformdirs, "user_data_dir", lambda *a, **k: str(data))
    return data


def _answer_clear(monkeypatch, answer):
    asked = []
    monkeypatch.setattr(main_window, "confirm_clear",
                        lambda parent, name, counts: asked.append((name, counts)) or answer)
    return asked


def test_clear_folder_erases_cuts_and_resets(qtbot, data_dir, window_with_project, monkeypatch):
    w, p = window_with_project
    folder = Path(p.folder)
    p.references = [Reference("r", "OP", "OP 1", "E1.mkv", 0, 90)]
    p.episodes["E1.mkv"].cuts = [Cut("a", 0, 90), Cut("b", 100, 110)]
    w._autosave()
    assert (folder / "oped-project.json").exists()
    w.mark_dirty()  # an autosave is pending
    w.player.play_spans([(0, 90)])
    asked = _answer_clear(monkeypatch, True)
    w.action_clear.trigger()
    assert asked == [("Show S1", (2, 1))]
    assert w.project is None and w.season is None and w.episode_list.count() == 0
    assert w.cut_panel.project is None and w.player.loaded is None and not w.player.playing
    assert w.windowTitle() == "OpEd" and w.banner_frame.isHidden()
    assert not w.action_clear.isEnabled() and not w.action_scan.isEnabled()
    assert w.action_open.isEnabled()
    qtbot.wait(main_window.AUTOSAVE_MS + 200)
    w.close()
    assert sorted(f.name for f in folder.iterdir()) == ["E1.mkv", "E2.mkv", "E3.mkv"]
    w.open_folder(folder)
    assert w.project.references == []
    assert all(not st.cuts for st in w.project.episodes.values())
    assert w.action_clear.isEnabled()


def test_clear_folder_cancelled_changes_nothing(qtbot, data_dir, window_with_project, monkeypatch):
    w, p = window_with_project
    p.episodes["E1.mkv"].cuts = [Cut("a", 0, 90)]
    w._autosave()
    w.player.play_spans([(0, 90)])
    asked = _answer_clear(monkeypatch, False)
    w.action_clear.trigger()
    assert len(asked) == 1
    assert w.project is p and w.player.playing and w.episode_list.count() == 3
    assert load_project(w.season).episodes["E1.mkv"].cuts == p.episodes["E1.mkv"].cuts


def test_clear_folder_is_blocked_while_busy_or_empty(qtbot, data_dir, window_with_project, monkeypatch):
    w, p = window_with_project
    asked = _answer_clear(monkeypatch, True)
    w._set_busy("Scanning")
    enabled = w.action_clear.isEnabled()
    w.clear_folder()
    w._set_busy("")  # before asserting: closing a busy window opens a blocking dialog
    assert not enabled and asked == [] and w.project is p
    fresh = MainWindow()
    qtbot.addWidget(fresh)
    assert not fresh.action_clear.isEnabled()
    fresh.clear_folder()
    assert asked == []


def test_clear_folder_failure_keeps_the_folder_open(qtbot, data_dir, window_with_project, monkeypatch):
    w, p = window_with_project
    p.episodes["E1.mkv"].cuts = [Cut("a", 0, 90)]
    w.mark_dirty()  # not saved yet
    _answer_clear(monkeypatch, True)
    monkeypatch.setattr(main_window, "delete_project", raise_(PermissionError(13, "file is locked")))
    w.action_clear.trigger()
    assert w.project is p and w.episode_list.count() == 3
    assert "Could not clear Show S1" in w.banner.text() and "file is locked" in w.banner.text()
    assert load_project(w.season).episodes["E1.mkv"].cuts == p.episodes["E1.mkv"].cuts


def test_clear_folder_on_unreachable_drive_keeps_cuts(qtbot, data_dir, window_with_project, monkeypatch):
    w, p = window_with_project
    p.episodes["E1.mkv"].cuts = [Cut("a", 0, 90)]
    w._autosave()
    folder = Path(p.folder)
    away = folder.rename(folder.with_name("unplugged"))
    _answer_clear(monkeypatch, True)
    w.action_clear.trigger()
    assert w.project is p and "Could not clear Show S1" in w.banner.text()
    assert (away / "oped-project.json").exists()


def test_clear_folder_with_unreadable_project_passes_no_counts(qtbot, tmp_path, data_dir, monkeypatch):
    season = tmp_path / "season"
    season.mkdir()
    (season / "E1.mkv").write_bytes(b"")
    (season / "oped-project.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(main_window, "load_project", raise_(PermissionError(13, "file is locked")))
    w = MainWindow()
    qtbot.addWidget(w)
    w.open_folder(season)
    asked = _answer_clear(monkeypatch, True)
    w.action_clear.trigger()
    assert asked == [("season", None)]
    assert w.season is None and not (season / "oped-project.json").exists()


@pytest.mark.parametrize("press,expected", [("Cancel", False), ("Clear folder", True), (None, False)])
def test_confirm_clear_dialog(qtbot, press, expected):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    seen = {}

    def answer():
        box = QApplication.activeModalWidget()
        seen["text"], seen["default"] = box.text(), box.defaultButton().text()
        if press is None:
            qtbot.keyClick(box, Qt.Key_Escape)
        else:
            next(b for b in box.buttons() if b.text() == press).click()

    QTimer.singleShot(0, answer)
    assert main_window.confirm_clear(None, "Show <b>S1</b>", (1, 1)) is expected
    assert seen["default"] == "Cancel"
    assert 'Clear "Show <b>S1</b>"?' in seen["text"]
    assert "1 saved cut and 1 marked opening/ending." in seen["text"]
    assert "Your video files are not touched." in seen["text"]


def test_clear_text_plural_and_unreadable():
    assert "24 saved cuts and 2 marked openings/endings." in main_window.clear_text("S", (24, 2))
    assert "0 saved cuts and 0 marked openings/endings." in main_window.clear_text("S", (0, 0))
    assert "which could not be read" in main_window.clear_text("S", None)
