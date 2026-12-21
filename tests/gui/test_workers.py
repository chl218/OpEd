import functools
import threading
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, Qt, QThreadPool
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QDialog

from conftest import FakePlayer, FakeSignal, raise_
from fixtures import episode, episode_with
from oped.export import Clip, EpisodeResult, clip_file, output_folder
from oped.fingerprint import features_from_pcm
from oped.gui import cut_panel, main_window
from oped.gui.main_window import CandidatesDialog, EpisodePickDialog, MainWindow, summarize
from oped.gui.workers import Worker
from oped.media import MediaInfo, ToolsMissing
from oped.project import Cut, Reference


# ---------------------------------------------------------------- plan acceptance tests

def test_approve_all_high_only_touches_high_and_manual(qtbot, window_with_project):
    w, p = window_with_project
    cuts = [Cut("a", 1, 2, confidence=0.95), Cut("b", 3, 4, confidence=0.7), Cut("c", 5, 6, confidence=None),
            Cut("d", 7, 8, "rejected", confidence=0.99)]
    p.episodes["E1.mkv"].cuts = cuts
    w.approve_all_high()
    assert [c.status for c in cuts] == ["approved", "proposed", "approved", "rejected"]
    tip = w.action_approve.toolTip().lower()            # S7: manual cuts are included, say so
    assert "high confidence" in tip and "by hand" in tip and "reference" in tip


def test_fallback_prompt_reruns_with_chosen_mode(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    calls = []
    monkeypatch.setattr(main_window, "export_season", lambda *a, **k: [EpisodeResult("E1.mkv", "needs_fallback", message="x")])
    monkeypatch.setattr(main_window, "export_episode", lambda *a, mode, **k: calls.append(mode) or EpisodeResult("E1.mkv", "trimmed", mode))
    monkeypatch.setattr(main_window, "ask_fallback", lambda parent, file, msg: "reencode")
    monkeypatch.setattr(main_window, "confirm_export", lambda *a: (["E1.mkv"], []))
    w.start_export(); qtbot.waitUntil(lambda: calls == ["reencode"], timeout=5000)


# ---------------------------------------------------------------- Worker

def test_worker_reports_progress_and_result(qtbot):
    seen = []
    worker = Worker(lambda progress: (progress("E1.mkv", 0.5), 42)[1])
    worker.signals.progress.connect(lambda n, x: seen.append((n, x)))
    with qtbot.waitSignal(worker.signals.finished, timeout=5000) as blocker:
        QThreadPool.globalInstance().start(worker)
    assert blocker.args == [42]
    assert seen == [("E1.mkv", 0.5)]


def test_worker_failure_emits_failed_message(qtbot):
    worker = Worker(raise_(ValueError("boom")))
    with qtbot.waitSignal(worker.signals.failed, timeout=5000) as blocker:
        QThreadPool.globalInstance().start(worker)
    assert blocker.args == ["boom"]


# ---------------------------------------------------------------- scan

@functools.lru_cache(maxsize=None)
def ed_feats(op_at, ed_at, seed):
    return features_from_pcm(episode_with(op_at, ed_at, seed, total=400))


@functools.lru_cache(maxsize=None)
def noise_feats(seed):
    return features_from_pcm(episode(None, total=200, seed=seed))


REPEATING = {"E1.mkv": (30, 320, 1), "E2.mkv": (50, 300, 2), "E3.mkv": (40, 330, 3)}


def fake_source(monkeypatch, fn):
    monkeypatch.setattr(main_window, "make_feature_source", lambda tools, season, cache: fn)


def idle(w):
    return w.action_scan.isEnabled() and w.action_export.isEnabled()


def status_log(w):
    log = []
    w.statusBar().messageChanged.connect(log.append)
    return log


def test_scan_end_to_end_confirms_references_and_proposes_cuts(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    fake_source(monkeypatch, lambda name: ed_feats(*REPEATING[name]))
    offered, hidden = [], []

    def confirm(parent, candidates, play, stop, playing_changed):
        offered.extend(candidates)
        hidden.append(w.progress_frame.isHidden())
        op = next(ref for ref, _support in candidates if ref.kind == "OP")
        play(op)
        from dataclasses import replace
        return [replace(op, label="Opening", confirmed=True)]

    monkeypatch.setattr(main_window, "confirm_candidates", confirm)
    log = status_log(w)
    w.start_scan()
    assert not w.action_scan.isEnabled() and not w.action_export.isEnabled()
    assert not w.action_open.isEnabled()
    assert not w.progress_frame.isHidden() and w.cancel_button.isEnabled()
    qtbot.waitUntil(lambda: idle(w), timeout=20000)
    assert w.progress_frame.isHidden() and hidden == [True]  # not while the question is open
    assert {ref.kind for ref, _ in offered} == {"OP", "ED"}
    assert all(support >= 2 for _, support in offered)
    (ref,) = p.references  # the unchecked ED candidate is not kept
    assert ref.confirmed and ref.label == "Opening" and ref.kind == "OP"
    assert w.player.spans == [(ref.start, ref.end)]
    assert all(st.scanned for st in p.episodes.values())
    for name, st in p.episodes.items():
        assert len(st.cuts) == 1 and st.cuts[0].status == "proposed" and st.cuts[0].reference_id == ref.id
    assert any("Scanning" in m for m in log)
    assert w.cut_panel.isEnabled()
    qtbot.waitUntil(lambda: (Path(p.folder) / "oped-project.json").exists(), timeout=3000)


def test_scan_with_confirmed_reference_skips_proposal(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    fake_source(monkeypatch, lambda name: ed_feats(*REPEATING[name]))
    monkeypatch.setattr(main_window, "confirm_candidates", raise_(AssertionError("asked")))
    p.references.append(Reference("r", "OP", "OP 1", "E1.mkv", 30, 90))
    w.start_scan()
    qtbot.waitUntil(lambda: idle(w), timeout=20000)
    assert all(st.scanned for st in p.episodes.values())
    assert "asked" not in w.banner.text()


def test_no_candidates_shows_message(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    fake_source(monkeypatch, lambda name: noise_feats(int(name[1])))
    monkeypatch.setattr(main_window, "confirm_candidates", raise_(AssertionError("asked")))
    w.start_scan()
    qtbot.waitUntil(lambda: idle(w), timeout=20000)
    assert ("No repeating opening/ending found — mark one by hand: select an episode, "
            "Ctrl+N and choose OP or ED, then Scan.") in w.banner.text()
    assert p.references == [] and not any(st.scanned for st in p.episodes.values())


@pytest.mark.parametrize("answer", [[], None])
def test_unchecked_or_cancelled_candidates_add_nothing(qtbot, window_with_project, monkeypatch, answer):
    w, p = window_with_project
    fake_source(monkeypatch, lambda name: ed_feats(*REPEATING[name]))
    monkeypatch.setattr(main_window, "confirm_candidates", lambda parent, c, play, stop, playing_changed: answer)
    w.start_scan()
    qtbot.waitUntil(lambda: idle(w), timeout=20000)
    assert p.references == []
    assert not any(st.scanned for st in p.episodes.values())


def test_unreadable_episode_during_reference_search_is_reported(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project

    def feats(name):
        if name == "E2.mkv":
            raise RuntimeError("moov atom not found")
        return ed_feats(*REPEATING[name])

    fake_source(monkeypatch, feats)
    w.start_scan()
    qtbot.waitUntil(lambda: idle(w), timeout=20000)
    text = w.banner.text()
    assert "E2.mkv" in text and "moov atom not found" in text
    assert p.references == []


def test_ui_locked_while_scan_runs(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    gate = threading.Event()

    def feats(name):
        gate.wait(10)
        return ed_feats(*REPEATING[name])

    fake_source(monkeypatch, feats)
    p.references.append(Reference("r", "OP", "OP 1", "E1.mkv", 30, 90))
    p.episodes["E2.mkv"].cuts.append(Cut("m", 1, 2, confidence=None))
    w.start_scan()
    try:
        assert not w.cut_panel.isEnabled()
        assert w.trigger_shortcut("A") is False
        w.approve_all_high()  # ignored while the scan owns the project
        assert p.episodes["E2.mkv"].cuts[0].status == "proposed"
        w.start_export()  # ignored: no dialog, no crash
    finally:
        gate.set()
    qtbot.waitUntil(lambda: idle(w), timeout=20000)
    assert w.cut_panel.isEnabled() and w.action_open.isEnabled()


def test_candidates_dialog_defaults_play_and_choice(qtbot):
    played = []
    cands = [(Reference("a", "OP", "OP?", "E1.mkv", 30, 90, confirmed=False), 3),
             (Reference("b", "ED", "ED?", "E2.mkv", 300, 390, confirmed=False), 2),
             (Reference("c", "OP", "OP?", "E3.mkv", 10, 70, confirmed=False), 2)]
    dlg = CandidatesDialog(None, cands, played.append, lambda: False, FakeSignal())
    qtbot.addWidget(dlg)
    assert [row.label.text() for row in dlg.rows] == ["OP 1", "ED 1", "OP 2"]
    assert all(row.check.isChecked() for row in dlg.rows)
    assert "E2.mkv" in dlg.rows[1].text() and "05:00.000" in dlg.rows[1].text() and "2" in dlg.rows[1].text()
    qtbot.mouseClick(dlg.rows[1].play, Qt.LeftButton)
    assert played == [cands[1][0]]
    dlg.rows[2].check.setChecked(False)
    dlg.rows[0].label.setText("Opening")
    chosen = dlg.chosen()
    assert [(r.id, r.label, r.confirmed) for r in chosen] == [("a", "Opening", True), ("b", "ED 1", True)]
    assert cands[0][0].confirmed is False  # the offered objects are not mutated


def test_candidates_dialog_stop_and_escape(qtbot):
    state = {"playing": True, "stops": 0}

    def stop():
        was, state["playing"] = state["playing"], False
        state["stops"] += 1
        return was

    ref = Reference("a", "OP", "OP?", "E1.mkv", 30, 90)
    dlg = CandidatesDialog(None, [(ref, 3)], lambda r: None, stop, FakeSignal())
    qtbot.addWidget(dlg)
    dlg.show()
    qtbot.mouseClick(dlg.stop_button, Qt.LeftButton)
    assert state["stops"] == 1 and dlg.isVisible()
    state["playing"] = True
    qtbot.keyClick(dlg, Qt.Key_Escape)  # stops the preview only
    assert dlg.isVisible() and not state["playing"]
    repeat = QKeyEvent(QEvent.KeyPress, Qt.Key_Escape, Qt.NoModifier, "", True)
    QApplication.sendEvent(dlg, repeat)  # the same press held down must not cancel
    assert dlg.isVisible()
    qtbot.keyClick(dlg, Qt.Key_Escape)  # nothing playing: cancels
    assert not dlg.isVisible() and dlg.result() == QDialog.Rejected


def test_candidates_dialog_play_buttons_toggle(qtbot):
    pl = FakePlayer()
    refs = [Reference("a", "OP", "OP?", "E1.mkv", 30, 90), Reference("b", "ED", "ED?", "E1.mkv", 300, 390)]
    dlg = CandidatesDialog(None, [(r, 3) for r in refs], lambda r: pl.play_spans([(r.start, r.end)]),
                           pl.stop, pl.playing_changed)
    qtbot.addWidget(dlg)
    first, second = (row.play for row in dlg.rows)

    def texts():
        return first.text(), second.text()

    assert texts() == ("▶ Play", "▶ Play")
    first.click()
    assert texts() == ("■ Stop", "▶ Play")
    second.click()  # switching goes straight to the other one
    assert texts() == ("▶ Play", "■ Stop") and pl.spans == [(300, 390)]
    second.click()
    assert texts() == ("▶ Play", "▶ Play") and not pl.playing
    first.click()
    pl.stop()  # ended by itself, by Esc or by the Stop button
    assert texts() == ("▶ Play", "▶ Play")


@pytest.mark.parametrize("answer", [None, []])
def test_closing_the_candidates_window_stops_playback(qtbot, window_with_project, monkeypatch, answer):
    w, p = window_with_project
    assert w.episode_list.currentItem() is None  # nothing to restore into the player
    ref = Reference("a", "OP", "OP?", "E1.mkv", 30, 90)
    monkeypatch.setattr(main_window, "confirm_candidates",
                        lambda parent, c, play, stop, playing_changed: play(ref) or answer)
    w._on_candidates([(ref, 3)])
    assert w.player.spans == [(30, 90)] and w.player.playing is False


# ---------------------------------------------------------------- export

def test_episode_pick_dialog_all_checked(qtbot):
    dlg = EpisodePickDialog(None, ["E1.mkv", "E2.mkv"])
    qtbot.addWidget(dlg)
    assert dlg.selected() == ["E1.mkv", "E2.mkv"]
    dlg.list.item(0).setCheckState(Qt.Unchecked)
    assert dlg.selected() == ["E2.mkv"]


def test_episode_pick_dialog_select_and_deselect_all(qtbot):
    dlg = EpisodePickDialog(None, ["E1.mkv", "E2.mkv", "E3.mkv"])
    qtbot.addWidget(dlg)
    assert dlg.export_button.isEnabled()
    dlg.deselect_all_button.click()
    assert dlg.selected() == [] and not dlg.export_button.isEnabled()  # nothing to export
    dlg.list.item(1).setCheckState(Qt.Checked)
    assert dlg.selected() == ["E2.mkv"] and dlg.export_button.isEnabled()
    dlg.select_all_button.click()
    assert dlg.selected() == ["E1.mkv", "E2.mkv", "E3.mkv"]


def test_unreviewed_warning_and_only_approved_cuts_exported(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    p.episodes["E1.mkv"].cuts = [Cut("a", 0, 10, "approved"), Cut("b", 20, 30, "proposed", confidence=0.9)]
    p.episodes["E2.mkv"].cuts = [Cut("c", 0, 10, "proposed", confidence=0.7)]
    p.episodes["E3.mkv"].cuts = [Cut("d", 0, 10, "proposed")]  # not selected
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (["E1.mkv", "E2.mkv"], []))
    asked, exported = [], []
    monkeypatch.setattr(main_window, "confirm_unreviewed", lambda parent, n: asked.append(n) or False)
    monkeypatch.setattr(main_window, "export_season",
                        lambda tools, proj, season, files, **k: exported.append(
                            {f: proj.approved_intervals(f) for f in files}) or [])
    w.start_export()
    assert asked == [2] and exported == [] and idle(w)
    monkeypatch.setattr(main_window, "confirm_unreviewed", lambda parent, n: True)
    w.start_export()
    qtbot.waitUntil(lambda: idle(w) and bool(exported), timeout=5000)
    assert exported == [{"E1.mkv": [(0, 10)], "E2.mkv": []}]


def test_overwrite_cancel_exports_nothing(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    out = output_folder(p.folder)
    out.mkdir()
    for i in range(1, 4):
        (out / f"E{i}.mkv").write_bytes(b"old")
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (list(names), []))
    asked = []
    monkeypatch.setattr(main_window, "confirm_overwrite", lambda parent, names: asked.append(names) or False)
    monkeypatch.setattr(main_window, "export_season", raise_(AssertionError("exported")))
    w.start_export()
    assert asked == [["E1.mkv", "E2.mkv", "E3.mkv"]]
    assert idle(w) and (out / "E1.mkv").read_bytes() == b"old"


def test_cancelled_episode_selection_exports_nothing(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: None)
    monkeypatch.setattr(main_window, "export_season", raise_(AssertionError("exported")))
    w.start_export()
    assert idle(w)


def test_skip_choice_does_not_rerun_and_summary_lists_all(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (list(names), []))
    monkeypatch.setattr(main_window, "export_season", lambda *a, **k: [
        EpisodeResult("E1.mkv", "trimmed", "smart"),
        EpisodeResult("E2.mkv", "needs_fallback", "smart", "no keyframe"),
        EpisodeResult("E3.mkv", "failed", "smart", "disk on fire")])
    asked = []
    monkeypatch.setattr(main_window, "ask_fallback", lambda parent, f, msg: asked.append((f, msg)) or "skip")
    monkeypatch.setattr(main_window, "export_episode", raise_(AssertionError("rerun")))
    opened = []
    monkeypatch.setattr(main_window, "open_url", opened.append)
    w.start_export()
    qtbot.waitUntil(lambda: w.summary_dialog is not None, timeout=5000)
    assert asked == [("E2.mkv", "no keyframe")]
    text = w.summary_dialog.text()
    assert "1 trimmed" in text and "1 failed" in text and "1 skipped" in text
    assert "E3.mkv: disk on fire" in text and "E2.mkv" in text
    qtbot.mouseClick(w.open_output_button, Qt.LeftButton)
    assert opened == [output_folder(p.folder)]
    assert idle(w)


def test_fallback_rerun_uses_same_inputs(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    p.episodes["E2.mkv"].cuts = [Cut("a", 5, 15, "approved")]
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (["E2.mkv"], []))
    monkeypatch.setattr(main_window, "export_season",
                        lambda *a, **k: [EpisodeResult("E2.mkv", "needs_fallback", "smart", "x")])
    monkeypatch.setattr(main_window, "ask_fallback", lambda parent, f, msg: "keyframe")
    seen = []

    def rerun(tools, ep, season_folder, cuts, out_dir, mode, progress=None):
        seen.append((tools, ep.video.name, Path(season_folder), cuts, Path(out_dir), mode))
        return EpisodeResult(ep.video.name, "trimmed", mode)

    monkeypatch.setattr(main_window, "export_episode", rerun)
    w.start_export()
    qtbot.waitUntil(lambda: w.summary_dialog is not None, timeout=5000)
    assert seen == [("TOOLS", "E2.mkv", Path(p.folder), [(5, 15)], output_folder(p.folder), "keyframe")]
    assert "1 trimmed" in w.summary_dialog.text()


def test_export_worker_failure_goes_to_banner(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (list(names), []))
    monkeypatch.setattr(main_window, "export_season", raise_(OSError("disk full")))
    w.start_export()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    assert "disk full" in w.banner.text()
    assert w.summary_dialog is None


def test_summarize_counts():
    text = summarize([EpisodeResult("A", "trimmed"), EpisodeResult("B", "copied"),
                      EpisodeResult("C", "failed", message="bad"),
                      EpisodeResult("D", "needs_fallback", message="still"),
                      EpisodeResult("E", "needs_fallback", message="smart failed")], {"E"})
    assert "1 trimmed, 1 copied unchanged, 2 failed, 1 skipped" in text
    assert "C: bad" in text and "D: still" in text
    assert "smart failed" not in text and text.rstrip().endswith("E")


# ---------------------------------------------------------------- closing while busy

def test_worker_cancel_stops_at_next_progress(qtbot):
    cancel = threading.Event()
    reached = []

    def fn(progress):
        progress("a", 0.5)
        reached.append("a")
        cancel.set()
        progress("b", 1.0)
        reached.append("b")

    worker = Worker(fn, cancel)
    with qtbot.waitSignal(worker.signals.failed, timeout=5000) as blocker:
        QThreadPool.globalInstance().start(worker)
    assert blocker.args == ["cancelled"] and reached == ["a"]


def test_close_while_busy_wait_keeps_window_and_scan_finishes(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    gate = threading.Event()

    def feats(name):
        gate.wait(10)
        return ed_feats(*REPEATING[name])

    fake_source(monkeypatch, feats)
    asked = []
    monkeypatch.setattr(main_window, "confirm_quit_while_busy",
                        lambda parent, task: asked.append(task) or False)
    p.references.append(Reference("r", "OP", "OP 1", "E1.mkv", 30, 90))
    w.show()
    w.start_scan()
    try:
        assert w.close() is False
        assert asked == ["Scanning"] and w.isVisible()
    finally:
        gate.set()
    qtbot.waitUntil(lambda: idle(w), timeout=20000)
    assert all(st.scanned for st in p.episodes.values())


def test_quit_anyway_during_export_cancels_and_shows_nothing(qtbot, window_with_project, monkeypatch):
    import oped.export as export_mod

    w, p = window_with_project
    gate = threading.Event()
    started = []

    def fake_episode(tools, ep, season_folder, cuts, out_dir, mode="smart", progress=None):
        progress(0.0)  # like the real export_episode, which reports 0.0 before writing
        started.append(ep.video.name)
        gate.wait(10)
        return EpisodeResult(ep.video.name, "needs_fallback", mode, "x")

    monkeypatch.setattr(export_mod, "export_episode", fake_episode)
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (list(names), []))
    monkeypatch.setattr(main_window, "confirm_quit_while_busy", lambda parent, task: True)
    monkeypatch.setattr(main_window, "ask_fallback", raise_(AssertionError("dialog after close")))
    w.show()
    w.start_export()
    qtbot.waitUntil(lambda: started == ["E1.mkv"], timeout=5000)
    assert w.close() is True and not w.isVisible()
    gate.set()
    assert QThreadPool.globalInstance().waitForDone(10000)
    qtbot.wait(50)  # deliver any late signals
    assert started == ["E1.mkv"]  # cancelled before the next episode
    assert w.summary_dialog is None
    assert "dialog after close" not in w.banner.text()


def test_close_when_idle_is_not_asked(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    monkeypatch.setattr(main_window, "confirm_quit_while_busy", raise_(AssertionError("asked")))
    w.show()
    assert w.close() is True


# ---------------------------------------------------------------- carry-over

def test_current_episode_reprobed_after_tools_found(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(main_window, "find_tools", lambda ffmpeg=None, ffprobe=None:
                        "TOOLS" if ffmpeg else raise_(ToolsMissing(["ffmpeg"]))())
    monkeypatch.setattr(main_window, "_tool_works", lambda p: True)
    monkeypatch.setattr(main_window, "probe", lambda tools, path: MediaInfo(
        path=path, duration=100.0, container="mkv", streams=(), chapters=(), fps=None))
    (tmp_path / "E1.mkv").write_bytes(b"")
    w = MainWindow(player=FakePlayer())
    qtbot.addWidget(w)
    w.open_folder(tmp_path)
    w.episode_list.setCurrentRow(0)
    assert "Cannot review E1.mkv" in w.banner.text()
    w.set_tool_paths("a/ffmpeg", "a/ffprobe")
    assert "Cannot review" not in w.banner.text()
    assert w.cut_panel.file == "E1.mkv"


# ---------------------------------------------------------------- rescan keeps user decisions

def test_rescan_keeps_decisions_edits_and_a_deleted_reference_stays_deleted(qtbot, window_with_project, monkeypatch):
    """Through the real worker deep-copy/copy-back: approved, rejected, hand-added and
    edited cuts survive a re-scan, an edited reference cut moves the reference, and a
    deleted reference is not resurrected (nor approved by Approve all high)."""
    from oped.gui import cut_panel as cut_panel_mod

    w, p = window_with_project
    fake_source(monkeypatch, lambda name: ed_feats(*REPEATING[name]))
    monkeypatch.setattr(main_window, "probe", lambda tools, path: MediaInfo(
        path=path, duration=400.0, container="mkv", streams=(), chapters=(), fps=24.0))
    monkeypatch.setattr(cut_panel_mod, "confirm_delete_reference", lambda *a: True)
    p.references += [Reference("op", "OP", "OP 1", "E1.mkv", 30, 90),
                     Reference("ed", "ED", "ED 1", "E1.mkv", 320, 390)]
    w.start_scan()
    qtbot.waitUntil(lambda: idle(w), timeout=20000)
    for st in p.episodes.values():
        assert [c.reference_id for c in st.cuts] == ["op", "ed"]

    cp, rows = w.cut_panel, {n: i for i, n in enumerate(p.episodes)}

    def open_episode(name):
        w.episode_list.setCurrentRow(rows[name])
        assert cp.file == name

    open_episode("E2.mkv")
    cp.select(0); cp.approve()            # E2 OP approved
    cp.select(1); cp.reject()             # E2 ED rejected
    open_episode("E3.mkv")
    cp.select(0)
    cp.toggle_edge(); cp.nudge(-1.0)      # E3 OP: edited proposal (end - 1 s)
    open_episode("E1.mkv")
    cp.select(0)
    cp.nudge(1.0)                         # edit the OP reference's own cut
    w.player.seek(200.0)
    monkeypatch.setattr(cut_panel, "ask_new_cut",
                        lambda parent, default: (cut_panel.PLAIN_CUT, ""))
    cp.add_cut()                          # hand-added cut at 200..260
    cp.select([c.reference_id for c in cp._cuts()].index("ed"))
    cp.delete(cp.selected)                # delete the ED reference (E3's ED proposal goes)
    assert [c.reference_id for c in p.episodes["E3.mkv"].cuts] == ["op"]
    before = {n: [(c.id, c.start, c.end, c.status, c.reference_id) for c in st.cuts]
              for n, st in p.episodes.items()}

    w.start_scan()                        # confirmed reference exists: straight to the worker
    assert not w.action_scan.isEnabled()
    qtbot.waitUntil(lambda: idle(w), timeout=20000)

    after = {n: [(c.id, c.start, c.end, c.status, c.reference_id) for c in st.cuts]
             for n, st in p.episodes.items()}
    assert after == before
    assert [r.id for r in p.references] == ["op"]
    assert (p.references[0].start, p.references[0].end) == (31, 90)
    assert [c[4] for c in after["E2.mkv"]] == ["op", None]           # rejected ED kept, unlinked
    assert len(after["E1.mkv"]) == 2 and after["E1.mkv"][1][1:3] == (200.0, 260.0)
    for cuts in after.values():
        assert [c[1] for c in cuts] == sorted(c[1] for c in cuts)
    assert not any("ED 1" in f for st in p.episodes.values() for f in st.flags)

    w.approve_all_high()
    assert all(not (319 < c.start < 321) for st in p.episodes.values() for c in st.cuts
               if c.status == "approved")


def test_export_from_a_drive_root_is_explained_in_the_banner(qtbot, window_with_project, monkeypatch):
    """S9: output_folder() has no sibling for a drive root; the slot must not traceback."""
    w, p = window_with_project
    w.season.folder = Path(Path.cwd().anchor)
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (list(names), []))
    monkeypatch.setattr(main_window, "export_season", raise_(AssertionError("exported")))
    w.start_export()
    assert "drive root" in w.banner.text()
    assert idle(w) and w.summary_dialog is None


def test_reexport_worker_failure_still_shows_the_summary(qtbot, window_with_project, monkeypatch):
    """S8: the first-pass results are summarized even when the fallback re-run dies."""
    w, p = window_with_project
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (list(names), []))
    monkeypatch.setattr(main_window, "export_season", lambda *a, **k: [
        EpisodeResult("E1.mkv", "trimmed", "smart"),
        EpisodeResult("E2.mkv", "needs_fallback", "smart", "no keyframe")])
    monkeypatch.setattr(main_window, "ask_fallback", lambda parent, f, msg: "reencode")
    monkeypatch.setattr(main_window, "export_episode", raise_(MemoryError("out of memory")))
    w.start_export()
    qtbot.waitUntil(lambda: w.summary_dialog is not None, timeout=5000)
    text = w.summary_dialog.text()
    assert "1 trimmed" in text and "1 failed" in text
    assert "E2.mkv" in text and "out of memory" in text
    assert idle(w)

# ---------------------------------------------------------------- OP/ED videos, progress bar

def test_pick_dialog_offers_the_op_and_ed(qtbot):
    op, ed = Clip("OP 1", "E1.mkv", 90, 180), Clip("ED 1", "E2.mkv", 1290, 1380)
    dlg = EpisodePickDialog(None, ["E1.mkv", "E2.mkv"], [op, ed])
    qtbot.addWidget(dlg)
    assert dlg.selected_clips() == [op, ed]
    text = dlg.clip_list.item(0).text()
    assert "OP 1" in text and "E1.mkv" in text and "1:30" in text and "3:00" in text
    dlg.deselect_all_button.click()
    assert dlg.selected() == [] and dlg.selected_clips() == [] and not dlg.export_button.isEnabled()
    dlg.clip_list.item(1).setCheckState(Qt.Checked)  # just the ending
    assert dlg.selected_clips() == [ed] and dlg.export_button.isEnabled()
    dlg.select_all_button.click()
    assert len(dlg.selected()) == 2 and dlg.selected_clips() == [op, ed]


def test_pick_dialog_without_an_approved_op_or_ed_says_why(qtbot):
    dlg = EpisodePickDialog(None, ["E1.mkv"], [])
    qtbot.addWidget(dlg)
    assert dlg.clip_list.isHidden() and "approve" in dlg.clip_label.text().lower()


def _with_op(p):
    p.references.append(Reference("r", "OP", "OP 1", "E1.mkv", 30, 90))
    p.episodes["E1.mkv"].cuts = [Cut("a", 30, 90, "approved", "r")]
    return Clip("OP 1", "E1.mkv", 30, 90)


def test_only_an_op_can_be_exported_and_falls_back(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    op = _with_op(p)
    offered, exported, again = [], [], []
    monkeypatch.setattr(main_window, "confirm_export",
                        lambda parent, names, clips: offered.append(clips) or ([], list(clips)))
    name = clip_file(w.season, op)

    def season_export(tools, proj, season, files, clips=(), progress=None, results=None):
        exported.append((files, list(clips)))
        return [EpisodeResult(name, "needs_fallback", "smart", "x", clip=True)]

    monkeypatch.setattr(main_window, "export_season", season_export)
    monkeypatch.setattr(main_window, "ask_fallback", lambda parent, f, msg: "reencode")
    monkeypatch.setattr(main_window, "export_clip", lambda tools, clip, season, out_dir, mode, progress=None:
                        again.append((clip, mode)) or EpisodeResult(name, "trimmed", mode, clip=True))
    w.start_export()
    qtbot.waitUntil(lambda: w.summary_dialog is not None, timeout=5000)
    assert offered == [[op]] and exported == [([], [op])] and again == [(op, "reencode")]
    text = w.summary_dialog.text()
    assert "0 trimmed" in text and "1 OP/ED video" in text


def test_existing_op_video_is_asked_about(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    op = _with_op(p)
    out = output_folder(p.folder) / clip_file(w.season, op)
    out.parent.mkdir(parents=True)
    out.write_bytes(b"old")
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: ([], clips))
    asked = []
    monkeypatch.setattr(main_window, "confirm_overwrite", lambda parent, names: asked.append(names) or False)
    w.start_export()
    assert len(asked) == 1 and asked[0][0].endswith(out.name) and idle(w)


def test_export_shows_a_progress_bar_with_the_time_left(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    gate = threading.Event()

    def season_export(tools, proj, season, files, clips=(), progress=None, results=None):
        progress("E1.mkv", 1.0)
        progress("E2.mkv", 0.5)
        gate.wait(10)
        return [EpisodeResult(f, "copied") for f in files]

    monkeypatch.setattr(main_window, "work_estimate", lambda proj, season, files, clips: dict.fromkeys(files, 1.0))
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (list(names), []))
    monkeypatch.setattr(main_window, "export_season", season_export)
    assert w.progress_frame.isHidden()
    w.start_export()
    try:
        assert not w.progress_frame.isHidden()
        assert "estimating" in w.time_left_label.text().lower()
        qtbot.waitUntil(lambda: "E2.mkv" in w.progress_label.text(), timeout=5000)
        assert w.progress_bar.value() == w.progress_bar.maximum() // 2
        assert "2 of 3" in w.progress_label.text()
        monkeypatch.setattr(w._progress, "time_left", lambda: 150)
        qtbot.waitUntil(lambda: w.time_left_label.text() == "About 3 min left", timeout=3000)
    finally:
        gate.set()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    assert w.progress_frame.isHidden()


def test_progress_bar_goes_away_when_the_export_dies(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (list(names), []))
    monkeypatch.setattr(main_window, "export_season", raise_(OSError("disk full")))
    w.start_export()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    assert w.progress_frame.isHidden()


def test_no_progress_bar_while_the_fallback_question_is_open(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (["E1.mkv"], []))
    monkeypatch.setattr(main_window, "export_season", lambda *a, **k: [EpisodeResult("E1.mkv", "needs_fallback", message="x")])
    hidden = []
    monkeypatch.setattr(main_window, "ask_fallback",
                        lambda parent, f, msg: hidden.append(w.progress_frame.isHidden()) or "reencode")
    monkeypatch.setattr(main_window, "export_episode", lambda *a, mode, **k:
                        hidden.append(w.progress_frame.isHidden()) or EpisodeResult("E1.mkv", "trimmed", mode))
    w.start_export()
    qtbot.waitUntil(lambda: w.summary_dialog is not None, timeout=5000)
    assert hidden == [True, False]

# ---------------------------------------------------------------- Extend to black

class FeatsWithFill:
    def __init__(self, fill):
        self.fill_gap = fill

    def __call__(self, name):
        return ed_feats(*REPEATING[name])


def test_scan_passes_on_the_fill(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    fake_source(monkeypatch, FeatsWithFill(lambda name, start, end, kind: (start - 5, end)))
    p.references.append(Reference("r", "OP", "OP 1", "E1.mkv", 30, 90))
    w.start_scan()
    qtbot.waitUntil(lambda: idle(w), timeout=20000)
    assert p.episodes["E1.mkv"].cuts[0].start == 25


def test_fill_gap_button_changes_the_selected_cut(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    p.episodes["E1.mkv"].cuts = [Cut("a", 5, 6), Cut("b", 30, 90, "approved", confidence=0.9)]
    asked = []
    fake_source(monkeypatch, FeatsWithFill(lambda *a: asked.append(a) or (25.5, 91)))
    w.cut_panel.set_episode(p, "E1.mkv", 100, 24.0)  # these files cannot be probed
    w.cut_panel.select(1)
    qtbot.mouseClick(w.cut_panel.fill_button, Qt.LeftButton)
    assert not w.cut_panel.isEnabled()  # so the cut cannot change meanwhile
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    c = p.episodes["E1.mkv"].cuts[1]
    assert asked == [("E1.mkv", 30, 90, "OP")] and (c.start, c.end, c.edited, c.status) == (25.5, 91, True, "approved")
    w.cut_panel.reset_times(1)
    assert (c.start, c.end, c.edited) == (30, 90, False)


def test_fill_gap_without_any_says_so(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    p.episodes["E1.mkv"].cuts = [Cut("a", 30, 90)]
    fake_source(monkeypatch, FeatsWithFill(lambda name, start, end, kind: (start, end)))
    w.cut_panel.set_episode(p, "E1.mkv", 100, 24.0)  # these files cannot be probed
    w.cut_panel.select(0)
    w.cut_panel.fill_button.click()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    c = p.episodes["E1.mkv"].cuts[0]
    assert not c.edited and c.revert is None and "no black" in w.statusBar().currentMessage().lower()


def test_fill_gap_failure_and_no_cut(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    assert not w.cut_panel.fill_button.isEnabled()
    p.episodes["E1.mkv"].cuts = [Cut("a", 30, 90)]
    fake_source(monkeypatch, FeatsWithFill(raise_(OSError("unplugged"))))
    w.cut_panel.set_episode(p, "E1.mkv", 100, 24.0)
    w.cut_panel.select(0)
    w.cut_panel.fill_button.click()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    assert "unplugged" in w.banner.text() and p.episodes["E1.mkv"].cuts[0].start == 30


def test_extend_to_black_knows_openings_from_endings(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    p.references.append(Reference("e", "ED", "ED 1", "E1.mkv", 20, 40))
    p.episodes["E1.mkv"].cuts = [Cut("a", 1, 5), Cut("b", 20, 40, "approved", "e"), Cut("c", 70, 90)]
    kinds = []
    fake_source(monkeypatch, FeatsWithFill(lambda name, s, e, kind: kinds.append(kind) or (s, e)))
    w.cut_panel.set_episode(p, "E1.mkv", 100, 24.0)
    for i in range(3):
        w.cut_panel.select(i)
        w.cut_panel.fill_button.click()
        qtbot.waitUntil(lambda: idle(w), timeout=5000)
    assert kinds == ["OP", "ED", "ED"]  # without a reference: by which half it is in


# ---------------------------------------------------------------- Cancel during an export

def _export_waiting_in(monkeypatch, name, statuses=()):
    """Export every episode with a fake that waits for a cancel while it is busy with ``name``."""
    import oped.export as export_mod

    started, statuses = [], dict(statuses)

    def fake_episode(tools, ep, season_folder, cuts, out_dir, mode="smart", progress=None):
        f = ep.video.name
        started.append(f)
        progress(0.0)
        for _ in range(1000 if f == name else 0):
            time.sleep(0.01)
            progress(0.5)
        progress(1.0)
        return EpisodeResult(f, statuses.get(f, "trimmed"), mode, "why")

    monkeypatch.setattr(export_mod, "export_episode", fake_episode)
    monkeypatch.setattr(main_window, "export_episode", fake_episode)
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (list(names), []))
    return started


def test_cancel_keeps_what_is_done_and_lists_the_rest(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    started = _export_waiting_in(monkeypatch, "E2.mkv")
    w.start_export()
    qtbot.waitUntil(lambda: "E2.mkv" in w.progress_label.text(), timeout=5000)
    assert not w.progress_frame.isHidden() and w.cancel_button.isEnabled()
    w.cancel_button.click()
    assert not w.cancel_button.isEnabled() and "Cancelling" in w.progress_label.text()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    assert started == ["E1.mkv", "E2.mkv"] and w.progress_frame.isHidden()
    text = w.summary_dialog.text()
    assert "cancelled" in text and "1 trimmed" in text and "0 failed" in text
    assert text.index("Not exported") < text.index("E2.mkv") < text.index("E3.mkv") and "E1.mkv" not in text
    assert "cancelled" in w.summary_dialog.windowTitle() and w.banner_frame.isHidden()
    # The next export is not cancelled with it.
    _export_waiting_in(monkeypatch, None)
    w.start_export()
    assert w.cancel_button.isEnabled()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    assert "Export finished: 3 trimmed" in w.summary_dialog.text()


def test_cancel_asks_nothing_about_a_failed_smart_cut(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    _export_waiting_in(monkeypatch, "E3.mkv", {"E1.mkv": "needs_fallback", "E2.mkv": "failed"})
    monkeypatch.setattr(main_window, "ask_fallback", raise_(AssertionError("asked")))
    w.start_export()
    qtbot.waitUntil(lambda: "E3.mkv" in w.progress_label.text(), timeout=5000)
    w.cancel_button.click()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    text = w.summary_dialog.text()
    assert "1 failed" in text and "E2.mkv: why" in text  # a real failure is still told
    assert text.index("Not exported") < text.index("E1.mkv") < text.index("E3.mkv")


def test_cancel_during_the_fallback_run(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    _export_waiting_in(monkeypatch, "E2.mkv")
    monkeypatch.setattr(main_window, "export_season", lambda *a, **k: [
        EpisodeResult(f, "needs_fallback", "smart", "x") for f in ("E1.mkv", "E2.mkv", "E3.mkv")])
    monkeypatch.setattr(main_window, "ask_fallback",
                        lambda parent, f, msg: "skip" if f == "E3.mkv" else "reencode")
    w.start_export()
    qtbot.waitUntil(lambda: "E2.mkv" in w.progress_label.text(), timeout=5000)
    w.cancel_button.click()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    text = w.summary_dialog.text()
    assert "1 trimmed" in text and "0 failed" in text and "1 skipped" in text
    assert text.index("Not exported") < text.index("E2.mkv") and "E1.mkv" not in text


def test_a_file_that_was_just_done_when_cancelled_counts_as_done(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    import oped.export as export_mod

    def fake_episode(tools, ep, season_folder, cuts, out_dir, mode="smart", progress=None):
        progress(0.0)
        w._cancel.set()  # pressed after the last moment it could be stopped
        progress(1.0)
        return EpisodeResult(ep.video.name, "trimmed", mode)

    monkeypatch.setattr(export_mod, "export_episode", fake_episode)
    monkeypatch.setattr(main_window, "confirm_export", lambda parent, names, clips: (list(names), []))
    w.start_export()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    text = w.summary_dialog.text()
    assert "1 trimmed" in text and "E1.mkv" not in text and "E2.mkv" in text


# ---------------------------------------------------------------- Cancel during a scan

class WaitingFeats:
    """Features that take until a cancel for the episode ``name``."""

    def __init__(self, name):
        self.name, self.check = name, lambda: None

    def __call__(self, name):
        for _ in range(1000 if name == self.name else 0):
            time.sleep(0.01)
            self.check()
        return ed_feats(*REPEATING[name])


def test_cancel_scan_keeps_the_episodes_that_are_done(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    fake_source(monkeypatch, WaitingFeats("E3.mkv"))
    p.references.append(Reference("r", "OP", "OP 1", "E1.mkv", 30, 90))
    kept = Cut("mine", 5, 6, "approved")
    p.episodes["E3.mkv"].cuts = [kept]
    w.start_scan()
    qtbot.waitUntil(lambda: "3 of 3: E3.mkv" in w.progress_label.text(), timeout=20000)
    w.cancel_button.click()
    assert not w.cancel_button.isEnabled() and "Cancelling" in w.progress_label.text()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    assert [st.scanned for st in p.episodes.values()] == [True, True, False]
    assert len(p.episodes["E2.mkv"].cuts) == 1 and [c.id for c in p.episodes["E3.mkv"].cuts] == ["mine"]
    assert not any("cancel" in f.lower() for st in p.episodes.values() for f in st.flags)
    assert "Scan cancelled: 2 of 3 episodes" in w.statusBar().currentMessage()
    assert w.progress_frame.isHidden() and w.banner_frame.isHidden() and w.cut_panel.isEnabled()
    fake_source(monkeypatch, lambda name: ed_feats(*REPEATING[name]))
    w.start_scan()  # the next scan is not cancelled with it
    qtbot.waitUntil(lambda: idle(w), timeout=20000)
    assert all(st.scanned for st in p.episodes.values())


def test_cancel_while_looking_for_candidates_changes_nothing(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    fake_source(monkeypatch, WaitingFeats("E2.mkv"))
    monkeypatch.setattr(main_window, "confirm_candidates", raise_(AssertionError("asked")))
    w.start_scan()
    qtbot.waitUntil(lambda: "2 of 3: E2.mkv" in w.progress_label.text(), timeout=20000)
    w.cancel_button.click()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    assert w.statusBar().currentMessage() == "Scan cancelled." and w.banner_frame.isHidden()
    assert p.references == [] and not any(st.scanned for st in p.episodes.values())


def test_cancel_too_late_to_stop_the_search_asks_nothing(qtbot, window_with_project, monkeypatch):
    w, p = window_with_project
    fake_source(monkeypatch, lambda name: ed_feats(*REPEATING[name]))
    monkeypatch.setattr(main_window, "reference_candidates",
                        lambda *a, **k: w._cancel.set() or [(Reference("r", "OP", "OP?", "E1.mkv", 30, 90), 3)])
    monkeypatch.setattr(main_window, "confirm_candidates", raise_(AssertionError("asked")))
    w.start_scan()
    qtbot.waitUntil(lambda: idle(w), timeout=5000)
    assert w.statusBar().currentMessage() == "Scan cancelled." and p.references == []
