import json
import threading
from pathlib import Path

from PySide6.QtCore import Qt, QThreadPool

from conftest import FakePlayer, raise_
from oped.gui import main_window
from oped.gui.main_window import MainWindow
from oped.media import ToolsMissing
from oped.project import Cut, EpisodeState, Project, Reference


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
    assert w.status_list.lines("E2.mkv") == ["Not scanned"]
    w._refresh_list()
    assert w.status_list.lines("E1.mkv") == ["⚠ No OP 1 found"]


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
    w._refresh_list()
    assert w.status_list.lines("E1.mkv") == ["✓ OP approved", "✓ ED approved"]
    assert "E1.ass" in w.episode_list.item(0).toolTip()
    assert w.status_list.lines("E2.mkv") == ["● 1 cut to review"]
    assert "copied unchanged" in w.status_list.lines("E3.mkv")[0]
    assert [w.episode_list.item(i).text() for i in range(3)] == ["E1.mkv", "E2.mkv", "E3.mkv"]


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


def test_clear_folder_closes_and_keeps_the_saved_cuts(qtbot, data_dir, window_with_project):
    w, p = window_with_project
    folder = Path(p.folder)
    p.references = [Reference("r", "OP", "OP 1", "E1.mkv", 0, 90)]
    p.episodes["E1.mkv"].cuts = [Cut("a", 0, 90, "approved", "r"), Cut("b", 100, 110)]
    w.mark_dirty()  # not saved yet: clearing must not lose it
    w.player.play_spans([(0, 90)])
    w.action_clear.trigger()  # no question: nothing is lost
    assert w.project is None and w.season is None and w.episode_list.count() == 0
    assert w.cut_panel.project is None and w.player.loaded is None and not w.player.playing
    assert w.windowTitle() == "OpEd" and w.banner_frame.isHidden()
    assert not w.action_clear.isEnabled() and not w.action_scan.isEnabled()
    assert w.action_open.isEnabled() and w.action_open_files.isEnabled()
    w.open_folder(folder)
    assert w.project.references == p.references
    assert w.project.episodes["E1.mkv"].cuts == p.episodes["E1.mkv"].cuts
    assert w.action_clear.isEnabled()


def test_clear_folder_is_blocked_while_busy_or_empty(qtbot, data_dir, window_with_project):
    w, p = window_with_project
    w._set_busy("Scanning")
    enabled = w.action_clear.isEnabled(), w.action_open_files.isEnabled()
    w.clear_folder()
    w._set_busy("")  # before asserting: closing a busy window opens a blocking dialog
    assert enabled == (False, False) and w.project is p
    fresh = MainWindow()
    qtbot.addWidget(fresh)
    assert not fresh.action_clear.isEnabled()
    fresh.clear_folder()


def test_clear_folder_stays_open_when_changes_cannot_be_saved(qtbot, data_dir, window_with_project, monkeypatch):
    w, p = window_with_project
    p.episodes["E1.mkv"].cuts = [Cut("a", 0, 90)]
    save = main_window.save_project
    monkeypatch.setattr(main_window, "save_project", raise_(PermissionError(13, "disk is full")))
    w._autosave()  # an earlier save already failed, so no save is pending
    w.action_clear.trigger()
    assert w.project is p and w.episode_list.count() == 3
    assert "disk is full" in w.banner.text() and "stays open" in w.banner.text()
    monkeypatch.setattr(main_window, "save_project", save)
    w.action_clear.trigger()
    assert w.project is None and w.banner_frame.isHidden()


def test_failed_save_does_not_carry_over_to_the_next_folder(tmp_path, data_dir, window, monkeypatch):
    first, second = tmp_path / "A", tmp_path / "B"
    for d in (first, second):
        d.mkdir()
        (d / "E1.mkv").write_bytes(b"")
    window.open_folder(first)
    monkeypatch.setattr(main_window, "save_project", raise_(PermissionError(13, "disk is full")))
    window._autosave()
    window.open_folder(second)
    window.action_clear.trigger()  # nothing was changed in B, so nothing keeps it open
    assert window.project is None


# ---------------------------------------------------------------- open files

def _names(w):
    return [w.episode_list.item(i).data(Qt.UserRole) for i in range(w.episode_list.count())]


def _saved_season(tmp_path):
    """E1-E4; E1 holds the reference, every episode has a high-confidence proposal."""
    season = tmp_path / "Show S1"
    season.mkdir()
    p = Project(season, [Reference("r", "OP", "OP 1", "E1.mkv", 0, 90)], {})
    for i in range(1, 5):
        (season / f"E{i}.mkv").write_bytes(b"")
        p.episodes[f"E{i}.mkv"] = EpisodeState(f"E{i}.mkv", [Cut(f"c{i}", 0, 90, "proposed", "r", 0.95)])
    main_window.save_project(p)
    return season


@pytest.fixture
def window(qtbot, data_dir, monkeypatch):
    monkeypatch.setattr(main_window, "find_tools", lambda ffmpeg=None, ffprobe=None: "TOOLS")
    monkeypatch.setattr(main_window, "confirm_quit_while_busy", lambda *a: True)
    w = MainWindow(player=FakePlayer())
    qtbot.addWidget(w)
    yield w
    QThreadPool.globalInstance().waitForDone(10000)


def test_open_files_shows_and_changes_only_those(tmp_path, window):
    season = _saved_season(tmp_path)
    window.open_files([season / "E3.mkv", season / "E2.mkv"])
    assert _names(window) == ["E2.mkv", "E3.mkv"]
    assert [ep.video.name for ep in window.season.episodes] == ["E2.mkv", "E3.mkv"]
    assert "Show S1" in window.windowTitle() and "2 of 4" in window.windowTitle()
    window.approve_all_high()
    window._on_cuts_changed()
    assert _names(window) == ["E2.mkv", "E3.mkv"]
    window.action_clear.trigger()
    window.open_folder(season)  # the others are untouched, not lost
    assert _names(window) == ["E1.mkv", "E2.mkv", "E3.mkv", "E4.mkv"]
    assert [st.cuts[0].status for st in window.project.episodes.values()] == [
        "proposed", "approved", "approved", "proposed"]


def test_open_files_reselecting_an_episode_loads_it(tmp_path, window, monkeypatch):
    season = _saved_season(tmp_path)
    monkeypatch.setattr(main_window, "probe", raise_(OSError("not a video")))
    window.open_folder(season)
    window.episode_list.setCurrentRow(1)
    window.open_files([season / "E2.mkv", season / "E3.mkv"])
    assert window.episode_list.currentItem() is None and window.player.loaded is None
    window.episode_list.setCurrentRow(0)
    assert window.player.loaded == season / "E2.mkv"


def test_open_files_refuses_mixed_folders_and_non_videos(tmp_path, window):
    season = _saved_season(tmp_path)
    window.open_folder(season)
    p = window.project
    other = tmp_path / "Other"
    other.mkdir()
    (other / "X1.mkv").write_bytes(b"")
    (season / "notes.txt").write_text("", encoding="utf-8")
    window.open_files([season / "E1.mkv", other / "X1.mkv"])
    assert window.project is p and "same folder" in window.banner.text()
    window.open_files([season / "notes.txt"])
    assert window.project is p and "No video files" in window.banner.text()
    window.open_files([])  # the dialog was cancelled
    assert window.project is p


def test_open_files_dialog_offers_videos(tmp_path, window, monkeypatch):
    season = _saved_season(tmp_path)
    asked = []

    def pick(parent, title, folder, filters):
        asked.append(filters)
        return [str(season / "E4.mkv")], ""

    monkeypatch.setattr(main_window.QFileDialog, "getOpenFileNames", pick)
    window.action_open_files.trigger()
    assert _names(window) == ["E4.mkv"]
    assert all(f"*{ext}" in asked[0] for ext in (".mkv", ".mp4", ".m4v", ".webm", ".mov"))


def test_open_files_scan_uses_a_reference_from_an_unselected_episode(qtbot, tmp_path, window, monkeypatch):
    season = _saved_season(tmp_path)
    window.open_files([season / "E2.mkv"])
    seen = {}

    def fake_features(tools, s, cache):
        seen["readable"] = [ep.video.name for ep in s.episodes]
        return lambda name: None

    def fake_scan(project, feats, progress, duration=None, files=None, fill=None):
        seen["files"] = files
        project.episodes["E2.mkv"].flags = ["No OP 1 found"]

    monkeypatch.setattr(main_window, "make_feature_source", fake_features)
    monkeypatch.setattr(main_window, "scan", fake_scan)
    window.start_scan()
    qtbot.waitUntil(lambda: not window._busy, timeout=5000)
    assert seen["readable"] == ["E1.mkv", "E2.mkv", "E3.mkv", "E4.mkv"]
    assert seen["files"] == ["E2.mkv"] and _names(window) == ["E2.mkv"]
    assert "1 episode, 1 flagged" in window.statusBar().currentMessage()


# ---------------------------------------------------------------- toolbar, sections

def test_one_open_button_offers_folder_and_files(window, monkeypatch):
    menu = window.open_button.menu()
    assert menu.actions() == [window.action_open, window.action_open_files]
    bar_texts = [a.text() for a in window.toolbar.actions() if a.text()]
    assert bar_texts == ["Clear folder", "Scan all", "Scan selected", "Approve all high", "Export"]
    window._set_busy("Scanning")
    enabled = window.open_button.isEnabled()
    window._set_busy("")
    assert not enabled and window.open_button.isEnabled()


def test_sections_have_titles(qtbot):
    from oped.gui.section import Section

    w = MainWindow()  # the real player: only a widget gets a section
    qtbot.addWidget(w)
    assert sorted(s.title() for s in w.findChildren(Section)) == [
        "Cuts", "Episodes", "Status", "Timeline", "Video"]


@pytest.mark.parametrize("action,expected", [("action_scan", None), ("action_scan_selected", ["E3.mkv"])])
def test_scan_all_and_scan_selected(qtbot, tmp_path, window, monkeypatch, action, expected):
    season = _saved_season(tmp_path)
    monkeypatch.setattr(main_window, "probe", raise_(OSError("not a video")))
    window.open_folder(season)
    assert window.action_scan.isEnabled() and not window.action_scan_selected.isEnabled()
    window.episode_list.setCurrentRow(2)
    assert window.action_scan_selected.isEnabled()
    seen = []
    monkeypatch.setattr(main_window, "make_feature_source", lambda *a: lambda name: None)
    monkeypatch.setattr(main_window, "scan", lambda *a, files=None, **k: seen.append(files))
    getattr(window, action).trigger()
    assert not window.action_scan_selected.isEnabled()  # busy
    qtbot.waitUntil(lambda: not window._busy, timeout=5000)
    assert seen == [expected]
    count = "4 episodes" if expected is None else "1 episode,"
    assert count in window.statusBar().currentMessage()


def test_scan_selected_without_a_reference_looks_in_all_open_episodes(qtbot, tmp_path, window, monkeypatch):
    season = _saved_season(tmp_path)
    monkeypatch.setattr(main_window, "probe", raise_(OSError("not a video")))
    window.open_folder(season)
    window.project.references = []
    window.episode_list.setCurrentRow(1)
    ref = Reference("n", "OP", "OP 1", "E1.mkv", 0, 90)
    searched, seen = [], []
    monkeypatch.setattr(main_window, "make_feature_source", lambda *a: lambda name: None)
    monkeypatch.setattr(main_window, "reference_candidates",
                        lambda view, feats, **k: searched.extend(view.episodes) or [(ref, 4)])
    monkeypatch.setattr(main_window, "confirm_candidates", lambda *a: [ref])
    monkeypatch.setattr(main_window, "scan", lambda *a, files=None, **k: seen.append(files))
    window.action_scan_selected.trigger()
    qtbot.waitUntil(lambda: bool(seen) and not window._busy, timeout=5000)
    assert searched == ["E1.mkv", "E2.mkv", "E3.mkv", "E4.mkv"] and seen == [["E2.mkv"]]


# ---------------------------------------------------------------- status panel, frames

def test_clicking_a_status_selects_the_episode(tmp_path, window, monkeypatch):
    season = _saved_season(tmp_path)
    monkeypatch.setattr(main_window, "probe", raise_(OSError("not a video")))
    window.open_files([season / "E1.mkv", season / "E3.mkv"])
    tree = window.status_list
    assert [tree.topLevelItem(i).text(0) for i in range(tree.topLevelItemCount())] == ["E1.mkv", "E3.mkv"]
    tree.itemClicked.emit(tree.topLevelItem(1).child(0), 0)  # the comment, not only the name
    assert window.episode_list.currentItem().data(Qt.UserRole) == "E3.mkv"
    window.episode_list.setCurrentRow(0)
    assert tree.currentItem().text(0) == "E1.mkv"
    window.approve_all_high()
    assert tree.lines("E1.mkv") == ["✓ OP approved"] and tree.currentItem().text(0) == "E1.mkv"
    window.action_clear.trigger()
    assert tree.topLevelItemCount() == 0


def test_frames_of_the_selected_episode_reach_the_time_bar(qtbot, tmp_path, window, monkeypatch):
    from PySide6.QtGui import QImage

    from oped.gui import thumb_loader
    from oped.media import MediaInfo

    season = _saved_season(tmp_path)
    monkeypatch.setattr(main_window, "probe", lambda t, p: MediaInfo(p, 100.0, "mkv", (), (), 24.0))
    img = QImage(160, 90, QImage.Format_RGB32)
    img.fill(0)
    calls = []
    gate = threading.Event()

    def fake(tools, path, t, exact=False):
        calls.append(path.name)
        if path.name == "E1.mkv":
            gate.wait(5)
        if path.name == "E3.mkv":
            raise OSError("cannot read")
        return _png(img)

    monkeypatch.setattr(thumb_loader, "thumbnail", fake)
    window.open_folder(season)
    bar = window.cut_panel.timeline
    window.episode_list.setCurrentRow(0)
    window.episode_list.setCurrentRow(1)  # E1's frames must not land on E2's bar
    gate.set()
    qtbot.waitUntil(lambda: bar.frame_count() == thumb_loader.THUMB_COUNT, timeout=5000)
    QThreadPool.globalInstance().waitForDone(5000)
    assert calls.count("E1.mkv") <= 1 and calls.count("E2.mkv") == thumb_loader.THUMB_COUNT
    window.episode_list.setCurrentRow(2)  # unreadable: gives up quietly
    assert bar.frame_count() == 0
    QThreadPool.globalInstance().waitForDone(5000)
    qtbot.wait(20)
    assert calls.count("E3.mkv") == 3 and window.banner_frame.isHidden()
    window.episode_list.setCurrentRow(1)  # seen before: at once, without ffmpeg
    assert bar.frame_count() == thumb_loader.THUMB_COUNT
    assert calls.count("E2.mkv") == thumb_loader.THUMB_COUNT
    exact = []
    monkeypatch.setattr(thumb_loader, "thumbnail",
                        lambda tools, path, t, exact_=None, **k: exact.append((path.name, t, k)) or _png(img))
    bar.frames_wanted.emit([40.1, 40.2])  # zoomed in
    qtbot.waitUntil(lambda: bar.frame_count() == thumb_loader.THUMB_COUNT + 2, timeout=5000)
    assert exact == [("E2.mkv", 40.1, {"exact": True}), ("E2.mkv", 40.2, {"exact": True})]
    window.action_clear.trigger()
    bar.frames_wanted.emit([1.0])  # nothing open: ignored
    QThreadPool.globalInstance().waitForDone(5000)
    assert len(exact) == 2


def _png(img):
    from PySide6.QtCore import QBuffer, QByteArray

    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QBuffer.WriteOnly)
    img.save(buf, "PNG")
    return bytes(data)
