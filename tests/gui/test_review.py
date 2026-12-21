import json
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from conftest import FakePlayer, raise_
from oped.gui import cut_panel, main_window
from oped.gui.cut_panel import CutPanel, edge_plan, format_time, parse_time
from oped.gui.timeline_bar import BAR_HEIGHT, MAX_FRAMES, MIN_SPAN, Timeline, tick_label, tick_times
from oped.gui.main_window import MainWindow
from oped.media import MediaInfo
from oped.project import Cut, EpisodeState, Project
from oped.thumbs import thumb_times


def project_with(names):
    return Project(Path("."), [], {n: EpisodeState(file=n) for n in names})


def info(p, duration=100.0, fps=None):
    return MediaInfo(path=p, duration=duration, container="mkv", streams=(), chapters=(), fps=fps)


def test_edge_plan_clamps():
    assert edge_plan(Cut("c", 2, 60), 62) == [(0, 2), (60, 62)]
    assert edge_plan(Cut("c", 0, 60), 100) == [(60, 65)]


def test_parse_time():
    assert parse_time("2:34.12") == pytest.approx(154.12)
    assert parse_time("1:02:03.5") == pytest.approx(3723.5)
    for bad in ("2:7x", "", "abc", "1:2:3:4", "-1:00", "1:75.0"):
        with pytest.raises(ValueError):
            parse_time(bad)


def make_panel(qtbot, cuts, pos=0.0, duration=1400, fps=23.976):
    p = project_with(["E1.mkv"])
    p.episodes["E1.mkv"].cuts.extend(cuts)
    fp = FakePlayer(position=pos)
    panel = CutPanel(player=fp)
    qtbot.addWidget(panel)
    panel.set_episode(p, "E1.mkv", duration, fps)
    return p, fp, panel


def test_nudge_approve_and_mark_reference(qtbot, monkeypatch):
    p, fp, panel = make_panel(qtbot, [Cut("c", 154.0, 225.0)], pos=150.0)
    panel.select(0)
    panel.nudge(-1.0)
    panel.toggle_edge()
    panel.nudge(0.1)
    c = p.episodes["E1.mkv"].cuts[0]
    assert (c.start, c.end) == (pytest.approx(153.0), pytest.approx(225.1))
    panel.toggle_edge()
    panel.set_in()
    assert c.start == 150.0
    panel.approve()
    assert c.status == "approved"
    monkeypatch.setattr(cut_panel, "ask_kind", lambda parent, default: ("OP", "OP 1"))
    panel.mark_reference()
    assert p.references[0].kind == "OP" and c.reference_id == p.references[0].id
    assert p.references[0].episode == "E1.mkv" and p.references[0].confirmed


def test_nudge_cannot_invert_or_leave_file(qtbot):
    p, _, panel = make_panel(qtbot, [Cut("c", 0.05, 0.2)], duration=100, fps=None)
    panel.select(0)
    panel.nudge(-1.0)
    c = p.episodes["E1.mkv"].cuts[0]
    assert c.start == 0.0
    panel.nudge(5.0)
    assert c.start < c.end
    panel.toggle_edge()
    panel.nudge(500.0)
    assert c.end == 100


def plain_cut(monkeypatch):
    monkeypatch.setattr(cut_panel, "ask_new_cut", lambda parent, default: (cut_panel.PLAIN_CUT, ""))


def test_changed_emitted_and_add_cut_and_delete(qtbot, monkeypatch):
    plain_cut(monkeypatch)
    p, fp, panel = make_panel(qtbot, [Cut("a", 10, 20), Cut("b", 30, 40)], pos=95.0, duration=100)
    cuts = p.episodes["E1.mkv"].cuts
    with qtbot.waitSignal(panel.changed, timeout=1000):
        panel.add_cut()
    new = cuts[-1]
    assert (new.start, new.end) == (95.0, 100) and new.reference_id is None
    assert new.status == "proposed" and new.confidence is None
    assert panel.selected == 2
    with qtbot.waitSignal(panel.changed, timeout=1000):
        panel.delete(2)
    assert len(cuts) == 2 and panel.selected == 1
    panel.delete(0)
    assert panel.selected == 0 and cuts[0].id == "b"
    panel.delete(0)
    assert panel.selected == -1
    panel.nudge(1.0)  # no cuts: no crash
    panel.approve()
    panel.play_edge()


def test_reject_and_row_text(qtbot):
    p, fp, panel = make_panel(qtbot, [Cut("a", 154.0, 225.0, confidence=0.9)])
    panel.select(0)
    panel.reject()
    assert p.episodes["E1.mkv"].cuts[0].status == "rejected"
    text = panel.row_texts()[0]
    assert "02:34.000" in text and "03:45.000" in text and "high" in text


def test_play_edge_uses_edge_plan(qtbot):
    p, fp, panel = make_panel(qtbot, [Cut("a", 2, 60)], duration=62)
    panel.select(0)
    panel.play_edge()
    assert fp.spans == [(0, 2), (60, 62)]


def test_row_play_plays_the_whole_cut_with_current_times(qtbot):
    _p, fp, pn = make_panel(qtbot, [Cut("a", 10, 100), Cut("b", 1300, 1500)], duration=1400)
    row = pn.rows_layout.itemAt(1).widget()
    button = next(b for b in row.findChildren(QPushButton) if b.text() == "▶ Play")
    qtbot.mouseClick(button, Qt.LeftButton)
    assert pn.selected == 1 and fp.spans == [(1300, 1400)]  # clamped to the file
    pn.edit_time(0, "start", "00:20")
    pn.play_cut(0)
    assert pn.selected == 0 and fp.spans == [(20.0, 100)]
    pn.play_cut(9)  # out of range: ignored
    assert fp.spans == [(20.0, 100)]


@pytest.mark.parametrize("text,expected", [
    ("Approve", [("a", "proposed"), ("b", "approved")]),
    ("Reject", [("a", "proposed"), ("b", "rejected")]),
    ("Delete", [("a", "proposed")]),
])
def test_row_buttons_act_on_their_own_row(qtbot, text, expected):
    p, _fp, pn = make_panel(qtbot, [Cut("a", 10, 100), Cut("b", 1300, 1390)])
    row = pn.rows_layout.itemAt(1).widget()
    button = next(b for b in row.findChildren(QPushButton) if b.text() == text)
    qtbot.mouseClick(button, Qt.LeftButton)
    assert [(c.id, c.status) for c in p.episodes["E1.mkv"].cuts] == expected


def test_time_edit_rejects_bad_input(qtbot):
    p, fp, panel = make_panel(qtbot, [Cut("a", 154.0, 225.0)])
    assert panel.edit_time(0, "start", "2:30.5")
    assert p.episodes["E1.mkv"].cuts[0].start == pytest.approx(150.5)
    assert not panel.edit_time(0, "start", "garbage")
    assert "red" in panel.time_edit_widget(0, "start").styleSheet()
    assert not panel.edit_time(0, "start", "23:20.0")  # no room left in the file
    assert not panel.edit_time(0, "end", "99:00.0")  # past duration
    assert not panel.edit_time(0, "end", "0:00.0")  # no room before it
    assert p.episodes["E1.mkv"].cuts[0].start == pytest.approx(150.5)
    assert "red" in panel.time_edit_widget(0, "end").styleSheet()


@pytest.mark.parametrize("cut,edge,text,expected", [
    ((0, 60), "start", "1:30.0", (90, 150)),     # start past the end carries the end along
    ((300, 360), "end", "4:00.0", (180, 240)),   # end before the start carries the start back
    ((0, 60), "start", "23:00.0", (1380, 1400)),  # clamped to the end of the file
    ((100, 160), "end", "0:20.0", (0, 20)),      # clamped to the start of the file
])
def test_typed_edge_past_the_other_moves_the_cut(qtbot, cut, edge, text, expected):
    p, fp, panel = make_panel(qtbot, [Cut("a", *cut)])
    assert panel.edit_time(0, edge, text)
    c = p.episodes["E1.mkv"].cuts[0]
    assert (c.start, c.end) == pytest.approx(expected)
    assert c.edited


def test_add_cut_then_type_a_later_start_keeps_it(qtbot, monkeypatch):
    """Regression: after + Add cut at 0:00 (0:00-1:00), typing start 1:30 was rejected
    silently, and the next edit's refresh reset the field to 00:00.000."""
    plain_cut(monkeypatch)
    p, fp, panel = make_panel(qtbot, [], pos=0.0)
    panel.show()
    qtbot.waitExposed(panel)
    QTest.mouseClick(panel.add_button, Qt.LeftButton)
    start = panel.time_edit_widget(0, "start")
    QTest.mouseDClick(start, Qt.LeftButton)
    QTest.keyClicks(start, "1:30.000")
    QTest.keyClick(start, Qt.Key_Return)
    end = panel.time_edit_widget(0, "end")
    QTest.mouseDClick(end, Qt.LeftButton)
    QTest.keyClicks(end, "3:00.000")
    QTest.keyClick(end, Qt.Key_Return)
    c = p.episodes["E1.mkv"].cuts[0]
    assert (c.start, c.end) == pytest.approx((90, 180))
    assert "01:30.000" in panel.row_texts()[0] and "03:00.000" in panel.row_texts()[0]


def test_set_episode_resets_selection(qtbot):
    p, fp, panel = make_panel(qtbot, [Cut("a", 1, 2), Cut("b", 3, 4)])
    panel.select(1)
    panel.toggle_edge()
    p.episodes["E2.mkv"] = EpisodeState(file="E2.mkv")
    panel.set_episode(p, "E2.mkv", 100, 24.0)
    assert panel.selected == -1 and panel.edge == "start"
    panel.select(0)  # out of range ignored
    assert panel.selected == -1


def _window(qtbot, tmp_path, names=("E1.mkv", "E2.mkv")):
    for n in names:
        (tmp_path / n).write_bytes(b"")
    fp = FakePlayer()
    w = MainWindow(player=fp)
    qtbot.addWidget(w)
    w.open_folder(tmp_path)
    return w, fp


def test_window_selection_loads_player_and_probes(qtbot, tmp_path, monkeypatch):
    w, fp = _window(qtbot, tmp_path)
    w.project.episodes["E1.mkv"].cuts.append(Cut("a", 1, 5))
    calls = []

    def fake_probe(tools, path):
        calls.append(path)
        return info(path, 90.0, 25.0)

    monkeypatch.setattr(main_window, "probe", fake_probe)
    w.tools = w.tools or object()
    w.episode_list.setCurrentRow(0)
    assert fp.loaded == tmp_path / "E1.mkv" and calls
    assert w.cut_panel.duration == 90.0 and w.cut_panel.selected == 0
    w.cut_panel.approve()
    qtbot.waitUntil(lambda: (tmp_path / "oped-project.json").exists(), timeout=2000)


def test_window_probe_failure_shows_message(qtbot, tmp_path, monkeypatch):
    w, fp = _window(qtbot, tmp_path)
    w.project.episodes["E1.mkv"].cuts.append(Cut("a", 1, 5))

    def boom(t, p):
        raise RuntimeError("bad file")

    monkeypatch.setattr(main_window, "probe", boom)
    w.tools = w.tools or object()
    w.episode_list.setCurrentRow(0)
    assert "bad file" in w.banner.text()
    assert w.cut_panel.selected == -1
    w.episode_list.setCurrentRow(1)  # still no crash


def test_shortcuts_drive_panel(qtbot, tmp_path, monkeypatch):
    w, fp = _window(qtbot, tmp_path)
    w.project.episodes["E1.mkv"].cuts.extend([Cut("a", 10, 20), Cut("b", 30, 40)])
    monkeypatch.setattr(main_window, "probe", lambda t, p: info(p))
    w.tools = w.tools or object()
    w.episode_list.setCurrentRow(0)
    panel = w.cut_panel
    cuts = w.project.episodes["E1.mkv"].cuts
    w.trigger_shortcut("Right")
    assert cuts[0].start == pytest.approx(10.1)
    w.trigger_shortcut("Shift+Left")
    assert cuts[0].start == pytest.approx(9.1)
    w.trigger_shortcut("Ctrl+Right")
    assert cuts[0].start == pytest.approx(9.1 + 1 / 24)
    w.trigger_shortcut("Tab")
    assert panel.edge == "end"
    w.trigger_shortcut("Down")
    assert panel.selected == 1
    w.trigger_shortcut("A")
    assert cuts[1].status == "approved"
    w.trigger_shortcut("Up")
    w.trigger_shortcut("X")
    assert cuts[0].status == "rejected"
    w.trigger_shortcut("Space")
    assert fp.spans
    w.trigger_shortcut("PageDown")
    assert w.episode_list.currentRow() == 1


def test_shortcuts_do_not_fire_while_typing(qtbot, tmp_path, monkeypatch):
    w, fp = _window(qtbot, tmp_path)
    w.project.episodes["E1.mkv"].cuts.append(Cut("a", 10, 20))
    monkeypatch.setattr(main_window, "probe", lambda t, p: info(p))
    w.tools = w.tools or object()
    w.show()
    qtbot.waitExposed(w)
    w.episode_list.setCurrentRow(0)
    edit = w.cut_panel.time_edit_widget(0, "start")
    edit.begin_edit()
    edit.setFocus()
    qtbot.waitUntil(lambda: edit.hasFocus(), timeout=2000)
    QTest.keyClick(edit, Qt.Key_A)
    assert w.project.episodes["E1.mkv"].cuts[0].status == "proposed"
    assert w.trigger_shortcut("A") is False
    assert w.project.episodes["E1.mkv"].cuts[0].status == "proposed"


# ---- Player (with an injected fake media player) ----
from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtMultimedia import QMediaPlayer  # noqa: E402

from oped.gui import player as player_mod  # noqa: E402
from oped.gui.player import Player  # noqa: E402
from oped.media import Tools  # noqa: E402

S = QMediaPlayer.MediaStatus


class FakeMP(QObject):
    positionChanged = Signal("qlonglong")
    errorOccurred = Signal(object, str)
    mediaStatusChanged = Signal(object)
    durationChanged = Signal("qlonglong")

    def __init__(self):
        super().__init__()
        self.positions, self.sources, self.played, self.paused = [], [], 0, 0
        self.pos, self.stopped, self.dur = 0, 0, 0
        self._err = QMediaPlayer.Error.NoError
        self._status = S.NoMedia

    def setPosition(self, ms):
        self.positions.append(ms)

    def setSource(self, url):
        if self.sources and self.sources[-1] == url.toLocalFile():
            return  # like Qt: same source, no status emitted
        self._status = S.NoMedia
        self.sources.append(url.toLocalFile())

    def play(self):
        self.played += 1

    def pause(self):
        self.paused += 1

    def stop(self):
        self.stopped += 1

    def position(self):
        return self.pos

    def duration(self):
        return self.dur

    def error(self):
        return self._err

    def mediaStatus(self):
        return self._status

    def emit_status(self, status):
        self._status = status
        self.mediaStatusChanged.emit(status)


def make_player(qtbot, loaded=True):
    pl = Player()
    qtbot.addWidget(pl)
    mp = FakeMP()
    pl._attach(mp)
    pl.load(Path("ep.mkv"))
    if loaded:
        mp.emit_status(S.LoadedMedia)
    return pl, mp


def test_player_sequences_spans_and_pauses_after_last(qtbot):
    pl, mp = make_player(qtbot)
    pl.play_spans([(0.0, 2.0), (60.0, 65.0)])
    assert mp.positions == [0]
    mp.positionChanged.emit(500)
    assert mp.positions == [0]
    mp.positionChanged.emit(2000)
    assert mp.positions == [0, 60000]
    mp.positionChanged.emit(2100)  # stale, pre-seek position: ignored
    assert mp.positions == [0, 60000] and mp.paused == 0
    mp.positionChanged.emit(60100)
    mp.positionChanged.emit(65000)
    assert mp.paused == 1 and pl._spans == []
    mp.positionChanged.emit(70000)  # later seeks do not re-trigger sequencing
    assert mp.paused == 1


def test_player_ignores_stale_position_from_previous_run(qtbot):
    pl, mp = make_player(qtbot)
    pl.play_spans([(149.0, 154.0), (225.0, 230.0)])
    mp.positionChanged.emit(226000)  # left over from the earlier "after" span
    assert mp.positions == [149000]
    mp.positionChanged.emit(149500)
    mp.positionChanged.emit(154000)
    assert mp.positions == [149000, 225000]


def test_player_waits_for_media_to_load(qtbot):
    pl, mp = make_player(qtbot, loaded=False)
    pl.play_spans([(10.0, 15.0)])
    assert mp.positions == [] and mp.played == 0
    mp.mediaStatusChanged.emit(S.LoadedMedia)
    assert mp.positions == [10000] and mp.played == 1


def test_player_end_of_media_clears_spans(qtbot):
    pl, mp = make_player(qtbot)
    pl.play_spans([(95.0, 100.0)])
    mp.mediaStatusChanged.emit(S.EndOfMedia)
    assert pl._spans == []
    mp.positionChanged.emit(96000)
    assert mp.positions == [95000]


def fake_run(cmds):
    def _run(cmd, **kw):
        cmds.append(list(cmd))
        Path(cmd[-1]).write_bytes(b"x")

    return _run


def test_player_error_before_play_then_fallback_generates_previews(qtbot, monkeypatch):
    cmds = []
    monkeypatch.setattr(player_mod, "run", fake_run(cmds))
    pl, mp = make_player(qtbot)
    pl.tools = Tools("ffmpeg", "ffprobe")
    errors = []
    pl.error_occurred.connect(errors.append)
    mp._err = QMediaPlayer.Error.ResourceError
    mp.errorOccurred.emit(QMediaPlayer.Error.ResourceError, "cannot decode")  # no spans yet
    assert errors and not cmds
    pl.play_spans([(5.0, 8.0), (60.0, 80.0)])  # goes straight to previews
    assert len(cmds) == 2
    for c in cmds:
        for flag in ("-sn", "-dn", "-pix_fmt", "yuv420p", "libx264", "veryfast", "aac", "0:v:0", "0:a:0?"):
            assert flag in c
    assert cmds[0][cmds[0].index("-t") + 1] == "3.000"
    assert cmds[1][cmds[1].index("-t") + 1] == "10.000"
    tmp = pl._tmp
    assert tmp.exists() and mp.sources[-1].endswith("clip0.mp4")
    mp.mediaStatusChanged.emit(S.EndOfMedia)
    assert mp.sources[-1].endswith("clip1.mp4")
    mp.mediaStatusChanged.emit(S.EndOfMedia)
    assert mp.paused == 1 and not tmp.exists() and not pl._in_preview


def test_player_error_during_play_falls_back(qtbot, monkeypatch):
    cmds = []
    monkeypatch.setattr(player_mod, "run", fake_run(cmds))
    pl, mp = make_player(qtbot)
    pl.tools = Tools("ffmpeg", "ffprobe")
    pl.play_spans([(5.0, 8.0)])
    mp.errorOccurred.emit(QMediaPlayer.Error.FormatError, "bad")
    assert len(cmds) == 1 and pl._in_preview


def test_player_interrupted_preview_leaves_no_stale_state(qtbot, monkeypatch):
    cmds = []
    monkeypatch.setattr(player_mod, "run", fake_run(cmds))
    pl, mp = make_player(qtbot)
    pl.tools = Tools("ffmpeg", "ffprobe")
    pl._source_failed = True
    pl.play_spans([(5.0, 8.0), (20.0, 25.0)])
    tmp = pl._tmp
    pl.load(Path("other.mkv"))  # interrupts the preview
    assert not tmp.exists() and pl._clips == [] and not pl._in_preview
    n = len(mp.sources)
    mp.mediaStatusChanged.emit(S.EndOfMedia)  # old source's end must be harmless
    assert len(mp.sources) == n and pl._clip_i == 0
    pl._source_failed = True
    pl.play_spans([(1.0, 2.0)])
    pl.play_spans([(3.0, 4.0)])  # second fallback replaces the first
    mp.mediaStatusChanged.emit(S.EndOfMedia)
    assert not pl._in_preview


def test_player_missing_backend_reports_error(qtbot, monkeypatch):
    def boom(self):
        raise RuntimeError("no backend")

    monkeypatch.setattr(Player, "_create_backend", boom)
    pl = Player()
    qtbot.addWidget(pl)
    errors = []
    pl.error_occurred.connect(errors.append)
    pl.load(Path("ep.mkv"))
    pl.play_spans([(0, 1)])
    pl.seek(3)
    assert errors and "no backend" in errors[0]
    assert pl.position() == 3.0


def test_player_stop_keeps_playhead_and_drives_button(qtbot):
    pl, mp = make_player(qtbot)
    seen = []
    pl.playing_changed.connect(seen.append)
    assert pl.play_button.text() == "▶ Play" and pl.stop() is False
    pl.play_spans([(10.0, 100.0), (200.0, 210.0)])
    assert pl.is_playing() and pl.play_button.text() == "■ Stop"
    mp.pos = 42000
    mp.positionChanged.emit(42000)
    qtbot.mouseClick(pl.play_button, Qt.LeftButton)
    assert mp.paused == 1 and pl.position() == 42.0
    assert not pl.is_playing() and pl.play_button.text() == "▶ Play"
    mp.positionChanged.emit(100000)  # the second span must not start
    assert mp.positions == [10000] and seen == [True, False]


def test_player_stop_before_media_loads_never_starts(qtbot):
    pl, mp = make_player(qtbot, loaded=False)
    pl.play_spans([(10.0, 15.0)])
    assert pl.is_playing() and pl.stop() is True
    mp.emit_status(S.LoadedMedia)
    assert mp.played == 0 and not pl.is_playing()


def test_player_stop_during_preview_clip(qtbot, monkeypatch):
    monkeypatch.setattr(player_mod, "run", fake_run([]))
    pl, mp = make_player(qtbot)
    pl.tools = Tools("ffmpeg", "ffprobe")
    pl._source_failed = True
    pl.play_spans([(5.0, 8.0), (60.0, 80.0)])
    tmp, n = pl._tmp, len(mp.sources)
    assert pl.is_playing()
    mp.pos = 2000
    assert pl.stop() is True
    assert pl.position() == 7.0 and not tmp.exists() and not pl.is_playing()  # episode time
    mp.mediaStatusChanged.emit(S.EndOfMedia)
    assert len(mp.sources) == n


def test_player_position_during_and_after_a_capped_preview_clip(qtbot, monkeypatch):
    """I/O set a cut's edge from position(): it must be the moment shown, not the cut's end."""
    monkeypatch.setattr(player_mod, "run", fake_run([]))
    pl, mp = make_player(qtbot)
    pl.tools = Tools("ffmpeg", "ffprobe")
    pl._source_failed = True
    pl.play_spans([(3.0, 28.0)])  # the clip holds only the first 10 s
    mp.pos = 2000
    assert pl.position() == 5.0
    mp.mediaStatusChanged.emit(S.EndOfMedia)
    assert not pl.is_playing() and pl.position() == 13.0


@pytest.mark.parametrize("end", ["last_span", "end_of_media", "load", "error"])
def test_player_reports_not_playing_when_playback_ends(qtbot, end):
    pl, mp = make_player(qtbot)  # tools is None: an error has no fallback
    pl.play_spans([(5.0, 8.0)])
    assert pl.is_playing()
    {
        "last_span": lambda: (mp.positionChanged.emit(5100), mp.positionChanged.emit(8000)),
        "end_of_media": lambda: mp.mediaStatusChanged.emit(S.EndOfMedia),
        "load": lambda: pl.load(Path("other.mkv")),
        "error": lambda: mp.errorOccurred.emit(QMediaPlayer.Error.FormatError, "bad"),
    }[end]()
    assert not pl.is_playing()


@pytest.mark.parametrize("end", ["last_clip", "clip_error", "generation_failed"])
def test_player_reports_not_playing_when_previews_end(qtbot, monkeypatch, end):
    monkeypatch.setattr(player_mod, "run", fake_run([]))
    pl, mp = make_player(qtbot)
    pl.tools = Tools("ffmpeg", "ffprobe")
    pl.play_spans([(5.0, 8.0)])
    if end == "generation_failed":
        monkeypatch.setattr(player_mod, "run", raise_(OSError("no space")))
    mp.errorOccurred.emit(QMediaPlayer.Error.FormatError, "bad")
    if end != "generation_failed":
        assert pl.is_playing()  # falling back to generated clips is still playing
        if end == "last_clip":
            mp.mediaStatusChanged.emit(S.EndOfMedia)
        else:
            mp.errorOccurred.emit(QMediaPlayer.Error.FormatError, "bad clip")
    assert not pl.is_playing()


def test_player_unload_forgets_the_video(qtbot):
    pl, mp = make_player(qtbot)
    pl.play_spans([(5.0, 8.0)])
    pl.unload()
    assert mp.sources[-1] == "" and not pl.is_playing() and pl.position() == 0.0
    assert not pl._placeholder.isHidden()
    n = mp.played
    pl.play_spans([(5.0, 8.0)])  # nothing loaded: does nothing
    assert mp.played == n and not pl.is_playing()


def test_window_passes_tools_to_player(qtbot, tmp_path):
    w, fp = _window(qtbot, tmp_path)
    assert fp.tools is w.tools


# ---- real key events and focus behaviour ----
def _ready_window(qtbot, tmp_path, monkeypatch, cuts):
    w, fp = _window(qtbot, tmp_path)
    w.project.episodes["E1.mkv"].cuts.extend(cuts)
    monkeypatch.setattr(main_window, "probe", lambda t, p: info(p))
    w.tools = w.tools or object()
    w.show()
    qtbot.waitExposed(w)
    w.episode_list.setCurrentRow(0)
    return w, fp


def test_real_key_events_trigger_shortcuts(qtbot, tmp_path, monkeypatch):
    w, fp = _ready_window(qtbot, tmp_path, monkeypatch, [Cut("a", 10, 20)])
    cuts = w.project.episodes["E1.mkv"].cuts
    w.activateWindow()
    qtbot.waitUntil(w.isActiveWindow, timeout=3000)
    QTest.keyClick(w, Qt.Key_Tab)
    assert w.cut_panel.edge == "end"
    QTest.keyClick(w, Qt.Key_Right)
    assert cuts[0].end == pytest.approx(20.1)
    QTest.keyClick(w, Qt.Key_Space)
    assert fp.spans
    QTest.keyClick(w, Qt.Key_A)
    assert cuts[0].status == "approved"
    QTest.keyClick(w, Qt.Key_X)
    assert cuts[0].status == "rejected"


def test_clicking_a_time_selects_row_and_keeps_shortcuts(qtbot, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QLineEdit

    w, fp = _ready_window(qtbot, tmp_path, monkeypatch, [Cut("a", 10, 20), Cut("b", 30, 40)])
    cuts = w.project.episodes["E1.mkv"].cuts
    assert w.cut_panel.selected == 0
    edit = w.cut_panel.time_edit_widget(1, "start")
    QTest.mouseClick(edit, Qt.LeftButton)
    assert w.cut_panel.selected == 1
    fw = QApplication.focusWidget()
    assert not (isinstance(fw, QLineEdit) and not fw.isReadOnly())
    assert w.trigger_shortcut("X") is True
    assert cuts[1].status == "rejected" and cuts[0].status == "proposed"


def test_escape_stops_even_while_busy_and_open_folder_stops(qtbot, window_with_project, tmp_path):
    w, _ = window_with_project
    w.player.play_spans([(1, 2)])
    w._set_busy("Scanning")
    ran = w.trigger_shortcut("Esc")
    w._set_busy("")  # before asserting: closing a busy window opens a blocking dialog
    assert ran and not w.player.playing
    w.player.play_spans([(1, 2)])
    w.open_folder(tmp_path / "Show S1")
    assert not w.player.playing


def test_mark_reference_twice_updates_not_duplicates(qtbot, monkeypatch):
    p, fp, panel = make_panel(qtbot, [Cut("c", 154.0, 225.0)])
    panel.select(0)
    answers = iter([("OP", "OP 1"), ("ED", "Renamed")])
    monkeypatch.setattr(cut_panel, "ask_kind", lambda parent, default: next(answers))
    panel.mark_reference()
    panel.nudge(1.0)
    panel.mark_reference()
    assert len(p.references) == 1
    r = p.references[0]
    assert (r.kind, r.label) == ("ED", "Renamed")
    c = p.episodes["E1.mkv"].cuts[0]
    assert c.reference_id == r.id and r.start == c.start


def test_player_reload_same_file_does_not_hang(qtbot):
    pl, mp = make_player(qtbot)
    pl.load(Path("ep.mkv"))  # same source: Qt emits nothing
    pl.play_spans([(10.0, 15.0)])
    assert mp.positions == [10000] and not pl._pending


def test_player_position_after_preview_is_source_time(qtbot, monkeypatch):
    cmds = []
    monkeypatch.setattr(player_mod, "run", fake_run(cmds))
    pl, mp = make_player(qtbot)
    pl.tools = Tools("ffmpeg", "ffprobe")
    pl._source_failed = True
    pl.play_spans([(5.0, 8.0), (225.0, 228.0)])
    mp.mediaStatusChanged.emit(S.EndOfMedia)
    mp.mediaStatusChanged.emit(S.EndOfMedia)
    assert not pl._in_preview
    assert pl.position() == 228.0
    n = len(mp.positions)
    pl.seek(100.0)
    assert pl.position() == 100.0 and len(mp.positions) == n


# ---------------------------------------------------------------- edits and references (M2/M3)

def _with_reference(qtbot, pos=0.0):
    from oped.project import Reference

    p = project_with(["E1.mkv", "E2.mkv", "E3.mkv"])
    p.references.append(Reference("r", "OP", "OP 1", "E1.mkv", 30.0, 90.0))
    p.episodes["E1.mkv"].cuts = [Cut("own", 30.0, 90.0, "proposed", "r", None),
                                 Cut("hand", 200.0, 210.0, "approved")]
    p.episodes["E2.mkv"].cuts = [Cut("p2", 50.0, 110.0, "proposed", "r", 0.95),
                                 Cut("a2", 300.0, 310.0, "approved", "r", 0.9)]
    p.episodes["E3.mkv"].cuts = [Cut("x3", 40.0, 100.0, "rejected", "r", 0.9)]
    p.episodes["E3.mkv"].flags = ["OP 1 match weak", "other"]
    panel = CutPanel(player=FakePlayer(position=pos))
    qtbot.addWidget(panel)
    panel.set_episode(p, "E1.mkv", 400, 24.0)
    return p, panel


@pytest.mark.parametrize("how", ["nudge", "set_in", "edit_time"])
def test_editing_a_proposal_marks_it_edited_and_keeps_its_reference(qtbot, how):
    p, panel = _with_reference(qtbot, pos=52.0)
    panel.set_episode(p, "E2.mkv", 400, 24.0)
    panel.select(0)
    {"nudge": lambda: panel.nudge(1.0), "set_in": panel.set_in,
     "edit_time": lambda: panel.edit_time(0, "start", "0:52")}[how]()
    c = p.episodes["E2.mkv"].cuts[0]
    assert c.edited and c.start != 50.0
    assert (c.reference_id, c.status) == ("r", "proposed")
    assert (p.references[0].start, p.references[0].end) == (30.0, 90.0)  # not its own cut


def test_editing_the_reference_own_cut_updates_the_reference(qtbot):
    p, panel = _with_reference(qtbot)
    panel.select(0)
    panel.nudge(-1.0)
    panel.toggle_edge()
    panel.nudge(0.5)
    ref, c = p.references[0], p.episodes["E1.mkv"].cuts[0]
    assert (ref.start, ref.end) == (c.start, c.end) == (29.0, 90.5)
    assert c.reference_id == "r"


def test_deleting_the_reference_own_cut_asks_and_removes_the_reference(qtbot, monkeypatch):
    p, panel = _with_reference(qtbot)
    asked = []
    monkeypatch.setattr(cut_panel, "confirm_delete_reference",
                        lambda parent, label, proposed, decided: asked.append((label, proposed, decided)) or True)
    with qtbot.waitSignal(panel.changed, timeout=1000):
        panel.delete(0)
    assert asked == [("OP 1", 1, 2)]          # E2 proposal dropped; E2 approved + E3 rejected kept
    assert p.references == []
    assert [c.id for c in p.episodes["E1.mkv"].cuts] == ["hand"]
    assert [(c.id, c.reference_id) for c in p.episodes["E2.mkv"].cuts] == [("a2", None)]
    assert [(c.id, c.status, c.reference_id) for c in p.episodes["E3.mkv"].cuts] == [("x3", "rejected", None)]
    assert p.episodes["E3.mkv"].flags == ["other"]


def test_cancelled_reference_delete_changes_nothing(qtbot, monkeypatch):
    import copy

    p, panel = _with_reference(qtbot)
    before = copy.deepcopy(p)
    monkeypatch.setattr(cut_panel, "confirm_delete_reference", lambda *a: False)
    panel.delete(0)
    assert p == before


def test_deleting_other_cuts_does_not_ask(qtbot, monkeypatch):
    from conftest import raise_

    p, panel = _with_reference(qtbot)
    monkeypatch.setattr(cut_panel, "confirm_delete_reference", raise_(AssertionError("asked")))
    panel.delete(1)                                    # hand-added cut in the reference episode
    panel.set_episode(p, "E2.mkv", 400, 24.0)
    panel.delete(0)                                    # a matched proposal elsewhere
    assert len(p.references) == 1


# ---- + Add cut asks OP / ED / plain cut; OP or ED makes it a reference at once ----
@pytest.mark.parametrize("pos,kind", [(100.0, "OP"), (1000.0, "ED")])
def test_add_cut_as_op_or_ed_makes_a_confirmed_reference(qtbot, monkeypatch, pos, kind):
    asked = []
    monkeypatch.setattr(cut_panel, "ask_new_cut",
                        lambda parent, default: asked.append(default) or default)
    p, fp, panel = make_panel(qtbot, [], pos=pos, duration=1400)
    panel.add_cut()
    assert asked == [(kind, f"{kind} 1")]        # suggested from where the player is
    (c,) = p.episodes["E1.mkv"].cuts
    (ref,) = p.references
    assert (ref.kind, ref.label, ref.episode, ref.confirmed) == (kind, f"{kind} 1", "E1.mkv", True)
    assert (ref.start, ref.end) == (c.start, c.end) == (pos, pos + 60)
    assert c.reference_id == ref.id
    assert f"{kind} 1" in panel.row_texts()[0]
    assert panel.edit_time(0, "end", "2:00:00.0") is False  # past the file: still refused
    panel.edit_time(0, "start", format_time(pos + 5))
    assert ref.start == pos + 5                     # editing the cut moves the reference


def test_add_cut_numbers_labels_per_kind(qtbot, monkeypatch):
    monkeypatch.setattr(cut_panel, "ask_new_cut", lambda parent, default: default)
    p, fp, panel = make_panel(qtbot, [], pos=100.0, duration=1400)
    panel.add_cut()
    fp.seek(300.0)
    panel.add_cut()
    assert [r.label for r in p.references] == ["OP 1", "OP 2"]


def test_add_plain_cut_makes_no_reference(qtbot, monkeypatch):
    plain_cut(monkeypatch)
    p, fp, panel = make_panel(qtbot, [], pos=100.0, duration=1400)
    panel.add_cut()
    (c,) = p.episodes["E1.mkv"].cuts
    assert c.reference_id is None and p.references == []


def test_cancelled_add_cut_adds_nothing(qtbot, monkeypatch):
    monkeypatch.setattr(cut_panel, "ask_new_cut", lambda parent, default: None)
    p, fp, panel = make_panel(qtbot, [], pos=100.0, duration=1400)
    with qtbot.assertNotEmitted(panel.changed):
        panel.add_cut()
    assert p.episodes["E1.mkv"].cuts == [] and p.references == []


@pytest.mark.parametrize("choice,expected", [
    ("Plain cut", (cut_panel.PLAIN_CUT, "")),
    ("ED", ("ED", "ED 1")),
])
def test_real_add_cut_dialog(qtbot, choice, expected):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit

    seen = {}

    def answer():
        dlg = QApplication.activeModalWidget()
        assert isinstance(dlg, QDialog)
        seen["title"] = dlg.windowTitle()
        combo = dlg.findChild(QComboBox)
        seen["items"] = [combo.itemText(i) for i in range(combo.count())]
        combo.setCurrentText(choice)
        seen["label_enabled"] = dlg.findChild(QLineEdit).isEnabled()
        dlg.accept()

    QTimer.singleShot(0, answer)
    assert cut_panel.ask_new_cut(None, ("OP", "OP 1")) == expected
    assert seen["title"] == "Add cut" and seen["items"] == ["OP", "ED", "Plain cut"]
    assert seen["label_enabled"] is (choice != "Plain cut")


# ---------------------------------------------------------------- Play/Stop on a row

def _play_texts(pn):
    return [b.text() for b in pn._play_buttons]


def test_row_play_button_toggles_to_stop_and_back(qtbot):
    _p, fp, pn = make_panel(qtbot, [Cut("a", 10, 100), Cut("b", 1300, 1390)])
    pn._play_buttons[1].click()
    assert _play_texts(pn) == ["▶ Play", "■ Stop"] and fp.playing
    pn._play_buttons[1].click()
    assert _play_texts(pn) == ["▶ Play", "▶ Play"] and not fp.playing
    pn._play_buttons[0].click()
    pn._play_buttons[1].click()  # another row's Play takes over
    assert _play_texts(pn) == ["▶ Play", "■ Stop"] and fp.spans == [(1300, 1390)]
    fp.stop()  # ended by itself, by Esc or by the Stop button
    assert _play_texts(pn) == ["▶ Play", "▶ Play"]
    pn.play_edge()  # Space on the selected cut
    assert _play_texts(pn) == ["▶ Play", "■ Stop"]
    pn.nudge(0.1)  # rebuilding the rows keeps the state
    assert _play_texts(pn) == ["▶ Play", "■ Stop"]


def test_playback_ending_does_not_drop_a_time_being_typed(qtbot):
    _p, fp, pn = make_panel(qtbot, [Cut("a", 10, 100)])
    pn.play_cut(0)
    field = pn.time_edit_widget(0, "start")
    field.begin_edit()
    field.setText("00:1")
    fp.stop()
    assert pn.time_edit_widget(0, "start") is field and field.text() == "00:1"


# ---------------------------------------------------------------- time bar

def test_tick_times_fit_the_width():
    assert tick_times(1400, 720) == [120.0 * i for i in range(12)]
    assert tick_times(1400, 1500) == [60.0 * i for i in range(24)]
    assert tick_times(20, 720) == [2.0 * i for i in range(11)]
    for duration, width in ((1400, 300), (7200, 900), (36000 * 4, 200), (3, 2000)):
        t = tick_times(duration, width)
        assert t[0] == 0 and t[-1] <= duration
        assert len(t) < 2 or (t[1] - t[0]) / duration * width >= 60
    assert tick_times(0, 720) == [] and tick_times(1400, 0) == []


def test_tick_label():
    assert [tick_label(t) for t in (0, 5, 90, 600, 3600, 5430)] == [
        "0:00", "0:05", "1:30", "10:00", "1:00:00", "1:30:30"]


def _bar(qtbot, cuts, selected=0, duration=1000):
    """A panel whose time bar is exactly 1000 px wide, so 1 px is 1 s."""
    p, fp, pn = make_panel(qtbot, cuts, duration=duration)
    pn.select(selected)
    pn.timeline.setFixedWidth(1000)
    pn.resize(1100, 500)
    pn.show()
    return p, pn, pn.timeline


def _mouse(w, kind, x, held=True, y=10):
    pos = QPointF(x, y)
    button = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    buttons = Qt.LeftButton if held and kind != QEvent.MouseButtonRelease else Qt.NoButton
    QApplication.sendEvent(w, QMouseEvent(kind, pos, w.mapToGlobal(pos), button, buttons, Qt.NoModifier))


def _drag(w, x0, x1, release=True, y=10):
    _mouse(w, QEvent.MouseButtonPress, x0, y=y)
    _mouse(w, QEvent.MouseMove, (x0 + x1) / 2, y=y)
    _mouse(w, QEvent.MouseMove, x1, y=y)
    if release:
        _mouse(w, QEvent.MouseButtonRelease, x1, y=y)


@pytest.mark.parametrize("x0,x1,expected", [
    (250, 300, (250, 350)),    # middle: moves, keeping its length
    (250, -900, (0, 100)),     # ... never before the start of the file
    (250, 5000, (900, 1000)),  # ... or past its end
    (201, 151, (150, 300)),    # start edge
    (201, 900, (299.95, 300)), # ... never past the end edge
    (299, 349, (200, 350)),    # end edge
    (299, 5000, (200, 1000)),
    (299, 10, (200, 200.05)),
    (303, 353, (200, 350)),    # just outside still grabs the edge
])
def test_dragging_the_selected_cut(qtbot, x0, x1, expected):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300, "approved")])
    changes = []
    pn.changed.connect(lambda: changes.append(1))
    _drag(bar, x0, x1)
    (c,) = p.episodes["E1.mkv"].cuts
    assert (c.start, c.end) == pytest.approx(expected)
    assert c.edited and c.status == "approved" and changes == [1]
    assert pn.time_edit_widget(0, "start").text() == format_time(c.start)
    assert pn.time_edit_widget(0, "end").text() == format_time(c.end)


def test_times_follow_while_dragging(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    _drag(bar, 299, 349, release=False)
    assert pn.time_edit_widget(0, "end").text() == format_time(350)
    _mouse(bar, QEvent.MouseButtonRelease, 349)
    assert pn.edge == "end"  # the arrow keys now fine-tune the edge just dragged


def test_click_selects_and_does_not_move(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300), Cut("b", 600, 700)])
    changes = []
    pn.changed.connect(lambda: changes.append(1))
    _drag(bar, 650, 652)  # an unsteady click on the other cut
    assert pn.selected == 1
    _drag(bar, 650, 652)  # and on the selected one
    _drag(bar, 450, 500)  # empty space
    assert pn.selected == 1 and changes == []
    assert [(c.start, c.end, c.edited) for c in p.episodes["E1.mkv"].cuts] == [
        (200, 300, False), (600, 700, False)]


def test_drag_without_the_button_held_ends(qtbot):
    """A release that never arrives (a dialog took it) must not glue the cut to the mouse."""
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    _drag(bar, 250, 300, release=False)
    _mouse(bar, QEvent.MouseMove, 700, held=False)
    _mouse(bar, QEvent.MouseMove, 800, held=False)
    (c,) = p.episodes["E1.mkv"].cuts
    assert (c.start, c.end) == (250, 350)


def test_changing_episode_mid_drag_keeps_what_was_dragged(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    p.episodes["E2.mkv"] = EpisodeState("E2.mkv", [Cut("z", 200, 300)])
    changes = []
    pn.changed.connect(lambda: changes.append(1))
    _drag(bar, 250, 300, release=False)
    pn.set_episode(p, "E2.mkv", 1000, 24.0)
    _mouse(bar, QEvent.MouseMove, 700)
    _mouse(bar, QEvent.MouseButtonRelease, 700)
    assert [(c.start, c.end) for c in p.episodes["E1.mkv"].cuts] == [(250, 350)]
    assert [(c.start, c.end) for c in p.episodes["E2.mkv"].cuts] == [(200, 300)] and changes == [1]


def test_dragging_a_reference_own_cut_moves_the_reference(qtbot):
    p, pn = _with_reference(qtbot)
    ref = p.references[0]
    pn.select(next(i for i, c in enumerate(pn._cuts()) if c.reference_id == ref.id))
    c = pn._current()
    pn.timeline.setFixedWidth(1000)
    pn.resize(1100, 500)
    pn.show()
    middle = (c.start + c.end) / 2 / pn.duration * 1000
    before = c.start
    _drag(pn.timeline, middle, middle + 20)
    assert c.start != before and (ref.start, ref.end) == (c.start, c.end)


# ---------------------------------------------------------------- playing the file, marker

def test_player_button_plays_the_file_from_the_playhead(qtbot):
    pl, mp = make_player(qtbot)
    mp.dur = 100000
    pl.seek(42.0)
    assert mp.positions[-1] == 42000 and mp.paused >= 1 and not pl.is_playing()  # shows the frame
    mp.pos = 42000
    pl.play_button.click()
    assert mp.positions[-1] == 42000 and mp.played == 1 and pl.is_playing()
    mp.pos = 90000
    mp.positionChanged.emit(42100)
    mp.positionChanged.emit(90000)
    assert pl.is_playing()  # no end point before the end of the file
    mp.pos = 100000
    mp.mediaStatusChanged.emit(S.EndOfMedia)
    assert not pl.is_playing()
    pl.play_button.click()  # at the end: from the start again
    assert mp.positions[-1] == 0 and pl.is_playing()


def test_player_button_needs_a_video(qtbot):
    pl = Player()
    qtbot.addWidget(pl)
    assert not pl.play_button.isEnabled()
    pl, _mp = make_player(qtbot)
    assert pl.play_button.isEnabled()
    pl.unload()
    assert not pl.play_button.isEnabled()


def test_player_seek_before_load_and_rapid_seeks(qtbot):
    pl, mp = make_player(qtbot, loaded=False)
    pl.seek(30.0)
    assert mp.positions == [] and pl.position() == 30.0
    mp.emit_status(S.LoadedMedia)
    assert mp.positions == [30000]
    for t in (31.0, 32.0, 33.0, 34.0):  # a drag: the decoder gets the latest, not each one
        pl.seek(t)
    assert pl.position() == 34.0
    qtbot.waitUntil(lambda: mp.positions[-1] == 34000, timeout=1000)
    assert len(mp.positions) < 5


def test_player_reports_position(qtbot):
    pl, mp = make_player(qtbot)
    seen = []
    pl.position_changed.connect(seen.append)
    pl.seek(5.0)
    assert seen[-1] == 5.0
    pl.play_spans([(10.0, 20.0)])
    mp.positionChanged.emit(5000)  # stale: from before the jump
    assert 5.0 not in seen[1:]
    mp.positionChanged.emit(10500)
    assert seen[-1] == 10.5


def test_player_play_with_nothing_to_play_stops_what_was_playing(qtbot):
    pl, _mp = make_player(qtbot)
    pl.play_spans([(5.0, 8.0)])
    pl.play_spans([(9.0, 9.0)])
    assert not pl.is_playing()


def test_clicking_the_bar_places_the_marker(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300), Cut("b", 600, 700)])
    fp = pn.player
    changes = []
    pn.changed.connect(lambda: changes.append(1))
    for x, selected in ((450, 0), (250, 0), (650, 1)):  # empty, selected cut, other cut
        _mouse(bar, QEvent.MouseButtonPress, x)
        _mouse(bar, QEvent.MouseButtonRelease, x)
        assert fp.position() == pytest.approx(x) and bar.marker == pytest.approx(x)
        assert pn.selected == selected and not fp.playing
    _drag(bar, 450, 480)  # empty space: drags the marker
    assert bar.marker == pytest.approx(480) and changes == []


def test_marker_can_be_dragged_over_a_cut_on_the_time_marks(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    _drag(bar, 250, 280, y=BAR_HEIGHT + 5)
    assert bar.marker == pytest.approx(280)
    assert p.episodes["E1.mkv"].cuts[0].start == 200


def test_moving_the_marker_while_playing_goes_on_from_there(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    pn.player.play_spans([(0, 10)])
    _drag(bar, 450, 480, release=False)
    assert not pn.player.playing
    _mouse(bar, QEvent.MouseButtonRelease, 480)
    assert pn.player.playing and pn.player.spans == [(pytest.approx(480), float("inf"))]


def test_marker_follows_playback_and_episode(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    pn.player.position_changed.emit(33.0)
    assert bar.marker == 33.0
    pn.player._pos = 0.0
    pn.set_episode(p, "E1.mkv", 1000, 24.0)
    assert bar.marker == 0.0
    pn.clear()
    assert bar.marker is None


@pytest.mark.parametrize("x0,x1,shown", [(250, 300, 250), (201, 151, 150), (299, 349, 350)])
def test_dragging_a_cut_previews_the_dragged_edge(qtbot, x0, x1, shown):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    pn.player.play_spans([(0, 10)])
    _drag(bar, x0, x1)
    assert pn.player.seeks[-1] == pytest.approx(shown) and not pn.player.playing


def test_dragging_to_the_file_end_previews_a_real_frame(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    _drag(bar, 299, 5000)
    assert p.episodes["E1.mkv"].cuts[0].end == 1000
    assert 999 < pn.player.seeks[-1] < 1000


# ---------------------------------------------------------------- Save / Reset

def _enabled(pn, i=0):
    return pn._save_buttons[i].isEnabled(), pn._reset_buttons[i].isEnabled()


@pytest.mark.parametrize("change", [
    lambda pn: _drag(pn.timeline, 250, 300),
    lambda pn: pn.nudge(1.0),
    lambda pn: pn.edit_time(0, "end", "05:30"),
    lambda pn: pn.set_in(),
])
def test_reset_brings_back_the_times(qtbot, change):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300, "approved"), Cut("b", 600, 700)])
    c = p.episodes["E1.mkv"].cuts[0]
    pn.player._pos = 210.0
    assert _enabled(pn) == (False, False)
    change(pn)
    pn.nudge(0.5)  # several changes: Reset undoes them all
    assert (c.start, c.end) != (200, 300) and _enabled(pn) == (True, True)
    assert _enabled(pn, 1) == (False, False)
    pn._reset_buttons[0].click()
    assert (c.start, c.end, c.edited, c.status) == (200, 300, False, "approved")
    assert _enabled(pn) == (False, False)
    assert pn.time_edit_widget(0, "start").text() == format_time(200)


def test_save_makes_the_new_times_the_ones_to_go_back_to(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    c = p.episodes["E1.mkv"].cuts[0]
    _drag(bar, 250, 300)
    changes = []
    pn.changed.connect(lambda: changes.append(1))
    pn._save_buttons[0].click()
    assert (c.start, c.end, c.edited) == (250, 350, True) and _enabled(pn) == (False, False)
    pn.nudge(5.0)
    pn._reset_buttons[0].click()
    assert (c.start, c.end, c.edited) == (250, 350, True) and len(changes) == 3


def test_save_and_reset_are_enabled_during_the_drag(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    _drag(bar, 250, 300, release=False)
    assert _enabled(pn) == (True, True)
    _mouse(bar, QEvent.MouseMove, 250)  # back where it was: nothing to save or reset
    assert _enabled(pn) == (False, False)
    _mouse(bar, QEvent.MouseButtonRelease, 250)
    assert not p.episodes["E1.mkv"].cuts[0].edited


def test_reset_of_a_reference_own_cut_moves_the_reference_back(qtbot):
    p, pn = _with_reference(qtbot)
    pn.select(0)
    pn.nudge(5.0)
    assert p.references[0].start == 35.0
    pn._reset_buttons[0].click()
    assert (p.references[0].start, p.references[0].end) == (30.0, 90.0)


def test_reset_is_still_possible_after_reopening(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    _drag(bar, 250, 300)
    again = Project.from_json(p.folder, json.loads(json.dumps(p.to_json())))
    pn.set_episode(again, "E1.mkv", 1000, 24.0)
    pn._reset_buttons[0].click()
    c = again.episodes["E1.mkv"].cuts[0]
    assert (c.start, c.end, c.edited) == (200, 300, False)


# ---------------------------------------------------------------- frames on the time bar

def _solid(color):
    img = QImage(160, 90, QImage.Format_RGB32)
    img.fill(QColor(color))
    return img


def _pixel(bar, x, y=BAR_HEIGHT // 2):
    shot = bar.grab()
    r = shot.devicePixelRatio()
    return shot.toImage().pixelColor(int(x * r), int(y * r))


def test_time_bar_shows_the_frames_under_the_cuts(qtbot):
    bar = Timeline()
    qtbot.addWidget(bar)
    bar.resize(1000, bar.height())
    bar.set_data(1000, [Cut("a", 600, 800)], 0, ["OP 1"])
    empty = _pixel(bar, 150)
    grid = thumb_times(1000, 24)
    bar.add_frame(grid[3], _solid("red"))  # 146 s
    bar.add_frame(grid[20], _solid("blue"))  # 854 s
    assert _pixel(bar, 150) == QColor("red") and _pixel(bar, 850) == QColor("blue")
    assert _pixel(bar, 550) == empty  # its frame is not loaded yet: no wrong picture
    bar.add_frame(grid[15], _solid("blue"))  # 646 s
    tinted = _pixel(bar, 640)
    assert tinted != QColor("blue") and tinted.blue() > 60  # the cut lets the frame show
    bar.clear_frames()
    assert _pixel(bar, 150) == empty


def test_panel_clear_drops_the_frames_but_a_refresh_keeps_them(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    bar.add_frame(50.0, _solid("red"))
    pn.set_episode(p, "E1.mkv", 1000, 24.0)  # what a finished scan does
    assert bar.frame_count() == 1
    pn.clear()
    assert bar.frame_count() == 0


def test_time_bar_paints_every_state(qtbot):
    bar = Timeline()
    qtbot.addWidget(bar)
    bar.resize(700, bar.height())
    bar.grab()  # nothing loaded
    cuts = [Cut("a", 0, 0.1), Cut("b", 10, 90, "approved"), Cut("c", 80, 120, "rejected")]
    bar.set_data(100, cuts, 1, ["Cut 1", "OP 1", "A label much longer than its cut"])
    for t in (0.0, 50.0, 100.0):
        bar.set_marker(t)
        bar.grab()
    bar.resize(1, bar.height())
    bar.grab()

def test_cut_labels_fit_or_are_left_out(qtbot):
    """A 90 s OP in a 24 min episode is only some 56 px wide on a normal window."""
    bar = Timeline()
    qtbot.addWidget(bar)
    bar.resize(888, bar.height())
    text_width = bar.fontMetrics().horizontalAdvance("OP 1")
    px = 1420 / 888  # seconds per pixel
    cuts = [Cut("a", 90, 90 + (text_width + 30) * px), Cut("b", 700, 700 + 20 * px),
            Cut("c", 900, 900 + 100 * px)]
    bar.set_data(1420, cuts, 0, ["OP 1", "Cut 2", "A label much longer than its cut"])
    assert bar.shown_label(0) == "OP 1" and bar.shown_label(1) == ""  # never a lone "…"
    long = bar.shown_label(2)
    assert long.startswith("A la") and long.endswith("…")


# ---------------------------------------------------------------- time under the video

def test_player_shows_the_time(qtbot):
    pl, mp = make_player(qtbot)
    mp.dur = 1420000
    pl.seek(0.0)
    assert pl.time_label.text() == "0:00 / 23:40"
    pl.play_spans([(60.0, 70.0)])
    mp.positionChanged.emit(61500)
    assert pl.time_label.text() == "1:01 / 23:40"
    mp.dur = 5025000
    mp.positionChanged.emit(62000)
    assert pl.time_label.text() == "0:01:02 / 1:23:45"  # same shape on both sides
    pl.unload()
    assert pl.time_label.text() == ""


def test_player_time_shows_the_length_once_loaded(qtbot):
    pl, mp = make_player(qtbot, loaded=False)
    assert pl.time_label.text() == "0:00"
    mp.dur = 90000
    mp.emit_status(S.LoadedMedia)
    assert pl.time_label.text() == "0:00 / 1:30"


def test_player_time_in_a_generated_clip_is_episode_time(qtbot, monkeypatch):
    monkeypatch.setattr(player_mod, "run", fake_run([]))
    pl, mp = make_player(qtbot)
    pl.tools = Tools("ffmpeg", "ffprobe")
    pl._source_failed = True
    pl.play_spans([(65.0, 70.0)])
    mp.pos, mp.dur = 2000, 5000  # the clip's own time and length
    mp.positionChanged.emit(2000)
    assert pl.time_label.text() == "1:07"


# ---------------------------------------------------------------- zoom

def _wheel(w, x, notches, ctrl=True):
    pos = QPointF(x, 10)
    QApplication.sendEvent(w, QWheelEvent(
        pos, w.mapToGlobal(pos), QPoint(), QPoint(0, 120 * notches), Qt.NoButton,
        Qt.ControlModifier if ctrl else Qt.NoModifier, Qt.NoScrollPhase, False))


def test_ctrl_wheel_zooms_around_the_pointer(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    assert bar.view() == (0, 1000) and not pn.full_button.isEnabled()
    _wheel(bar, 250, 3)
    start, end = bar.view()
    assert end - start < 600 and start + 0.25 * (end - start) == pytest.approx(250)
    assert pn.full_button.isEnabled()
    _wheel(bar, 250, 100)
    assert bar.view()[1] - bar.view()[0] == pytest.approx(MIN_SPAN)
    _wheel(bar, 900, -100)  # all the way out, wherever the pointer is
    assert bar.view() == (0, 1000)


def test_plain_wheel_and_scroll_bar_move_along_when_zoomed(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    _wheel(bar, 500, -1, ctrl=False)
    assert bar.view() == (0, 1000) and not pn.scroll.isEnabled()
    bar.set_view(400, 500)
    _wheel(bar, 500, -1, ctrl=False)
    assert bar.view() == pytest.approx((410, 510)) and pn.scroll.isEnabled()
    _wheel(bar, 500, 100, ctrl=False)
    assert bar.view() == pytest.approx((0, 100))
    pn.scroll.setValue(pn.scroll.maximum())
    assert bar.view() == pytest.approx((900, 1000))
    bar.set_view(400, 500)
    assert pn.scroll.value() == pytest.approx(0.4 * 1000 * 1000, abs=1)


@pytest.mark.parametrize("cut,view", [
    ((200, 300), (180, 320)),   # a fifth of the cut's length on each side
    ((500, 510), (495, 515)),   # at least 5 s
    ((900, 1000), (880, 1000)), # not past the end of the file
    ((0, 100), (0, 120)),
])
def test_zoom_to_cut_and_back(qtbot, cut, view):
    p, pn, bar = _bar(qtbot, [Cut("a", *cut)])
    pn.zoom_button.click()
    assert bar.view() == pytest.approx(view)
    pn.full_button.click()
    assert bar.view() == (0, 1000)


def test_zoom_to_cut_needs_a_selected_cut(qtbot):
    p, pn, bar = _bar(qtbot, [], selected=0)
    assert not pn.zoom_button.isEnabled()


def test_mouse_works_in_the_zoomed_view(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    bar.set_view(150, 350)  # 1 px is 0.2 s
    _drag(bar, 255, 305)  # the start edge, now at x = 250
    c = p.episodes["E1.mkv"].cuts[0]
    assert (c.start, c.end) == pytest.approx((210, 300))
    _mouse(bar, QEvent.MouseButtonPress, 50)
    _mouse(bar, QEvent.MouseButtonRelease, 50)
    assert bar.marker == pytest.approx(160)
    assert bar.view() == (150, 350)


def test_view_stays_put_while_dragging_past_its_edge(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    bar.set_view(150, 350)
    _drag(bar, 749, 1249)  # the end edge, 100 s to the right and out of view
    assert p.episodes["E1.mkv"].cuts[0].end == pytest.approx(400)


def test_selecting_a_cut_out_of_view_brings_it_in(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300), Cut("b", 800, 860)])
    pn.zoom_button.click()
    pn.select_relative(1)
    start, end = bar.view()
    assert start < 800 and end > 860 and end - start == pytest.approx(140)
    pn.select(0)
    pn.select(0)
    bar.set_view(600, 700)
    pn.nudge(0.1)  # not a new selection: the view is the user's
    assert bar.view() == (600, 700)


def test_view_follows_playback_but_not_when_moved_away(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    bar.set_view(100, 200)
    pn.player.position_changed.emit(199.0)
    assert bar.view() == (100, 200)
    pn.player.position_changed.emit(200.5)  # runs out of the view
    start, end = bar.view()
    assert start < 200.5 < end and end - start == pytest.approx(100)
    bar.set_view(700, 800)  # the user looks elsewhere
    pn.player.position_changed.emit(201.0)
    assert bar.view() == (700, 800)


def test_zoom_survives_a_refresh_but_not_another_episode(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    pn.zoom_button.click()
    pn.set_episode(p, "E1.mkv", 1000, 24.0)
    assert bar.view() == pytest.approx((180, 320))
    pn.clear()
    pn.set_episode(p, "E1.mkv", 1000, 24.0)
    assert bar.view() == (0, 1000)


def test_tick_times_in_a_zoomed_view():
    assert tick_times(100, 720, start=395) == [400.0 + 10 * i for i in range(10)]


def test_zooming_in_asks_for_the_frames_in_view(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    wanted = []
    bar.frames_wanted.connect(wanted.append)
    for i in range(24):
        bar.add_frame((i + 0.5) * 1000 / 24, _solid("red"))
    bar.set_view(180, 330)
    bar.set_view(180, 320)  # still turning the wheel: asked once, for where it stops
    qtbot.waitUntil(lambda: len(wanted) > 0, timeout=2000)
    assert len(wanted) == 1 and 5 <= len(wanted[0]) <= 60
    margin = 1000 / 24
    assert all(180 - margin < t < 320 + margin for t in wanted[0])
    dim = _pixel(bar, 40)
    assert dim != QColor("red")  # an overview frame stands in, dimmed
    for t in wanted[0]:
        bar.add_frame(t, _solid("blue"))
    assert _pixel(bar, 40) == QColor("blue")
    bar.set_view(181, 321)
    qtbot.wait(400)
    assert sum(len(w) for w in wanted[1:]) <= 2  # those already there are not asked again
    bar.show_all()
    assert _pixel(bar, 40) == QColor("red")
    for start in range(0, 900, 20):  # looking around a lot does not pile up pictures
        bar.set_view(start, start + 20)
        for t in bar.missing_frames():
            bar.add_frame(t, _solid("blue"))
    assert bar.frame_count() <= MAX_FRAMES + 24

# ---------------------------------------------------------------- marker over a cut

@pytest.mark.parametrize("press,y", [
    (250, 40),  # on the line
    (254, 40),  # near it
    (257, 5),   # the tick at its top is wider
])
def test_marker_wins_over_the_selected_cut(qtbot, press, y):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    pn.player.position_changed.emit(250.0)
    _mouse(bar, QEvent.MouseMove, press, held=False, y=y)
    assert bar.cursor().shape() == Qt.SplitHCursor
    _mouse(bar, QEvent.MouseButtonPress, press, y=y)
    assert bar.marker == 250.0  # does not jump to the pointer
    _mouse(bar, QEvent.MouseMove, press + 60, y=y)
    assert bar.marker == pytest.approx(310)
    _mouse(bar, QEvent.MouseMove, press + 1, y=y)  # and back again
    _mouse(bar, QEvent.MouseButtonRelease, press + 1, y=y)
    assert bar.marker == pytest.approx(251)
    c = p.episodes["E1.mkv"].cuts[0]
    assert (c.start, c.end) == (200, 300)


def test_beside_the_marker_the_cut_is_dragged(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    pn.player.position_changed.emit(250.0)
    _mouse(bar, QEvent.MouseMove, 257, held=False, y=40)  # below the tick
    assert bar.cursor().shape() == Qt.OpenHandCursor
    _drag(bar, 257, 307, y=40)
    c = p.episodes["E1.mkv"].cuts[0]
    assert (c.start, c.end) == pytest.approx((250, 350))


@pytest.mark.parametrize("marker,press,expected", [
    (200, 208, (250, 300)),  # Play leaves the marker on the start
    (200, 192, (250, 300)),
    (300, 292, (200, 350)),
    (300, 308, (200, 350)),
])
def test_an_end_under_the_marker_can_still_be_dragged(qtbot, marker, press, expected):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    pn.player.position_changed.emit(float(marker))
    _drag(bar, press, press + 50, y=40)
    c = p.episodes["E1.mkv"].cuts[0]
    assert (c.start, c.end) == pytest.approx(expected)


def test_marker_wins_over_a_cut_that_is_not_selected(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300), Cut("b", 600, 700)])
    pn.player.position_changed.emit(650.0)
    _drag(bar, 650, 680, y=40)
    assert bar.marker == pytest.approx(680) and pn.selected == 0


def test_marker_out_of_view_is_not_grabbed(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    pn.player.position_changed.emit(199.0)
    bar.set_view(200, 300)  # the marker would be at x = -10
    _drag(bar, 0, 100, y=5)
    assert p.episodes["E1.mkv"].cuts[0].start == pytest.approx(210)


def test_marker_has_a_tick_and_lights_up_under_the_mouse(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    pn.player.position_changed.emit(250.0)
    lime = QColor("lime")
    assert _pixel(bar, 253, 2) == lime and _pixel(bar, 253, 40) != lime
    plain = _pixel(bar, 251.5, 40)
    _mouse(bar, QEvent.MouseMove, 250, held=False, y=40)
    assert _pixel(bar, 251.5, 40) == lime != plain
    QApplication.sendEvent(bar, QEvent(QEvent.Leave))
    assert _pixel(bar, 251.5, 40) == plain

# ---------------------------------------------------------------- frames line up with the cut

def _load_missing(bar, first):
    """Give the bar what it lacks: red up to ``first``, blue from there on."""
    times = bar.missing_frames()
    for t in times:
        bar.add_frame(t, _solid("red" if t < first else "blue"))
    return times


def test_zoomed_frames_begin_where_the_cut_begins(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300)])
    pn.zoom_button.click()
    assert 200 in _load_missing(bar, 200) and bar.missing_frames() == []
    film = bar._filmstrip()  # without the cut drawn over it
    r = film.devicePixelRatio()
    colors = [film.toImage().pixelColor(round((bar._x(200) + dx) * r), 20) for dx in (-3, 3)]
    assert colors == [QColor("red"), QColor("blue")]
    width = BAR_HEIGHT * 16 / 9
    times = sorted(bar._tile_times())
    assert [round(b - a, 1) for a, b in zip(times, times[1:])] == [round(width * 0.14, 1)] * (len(times) - 1)


def test_zoomed_frames_follow_a_changed_or_other_cut(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 200, 300), Cut("b", 250, 330)])
    pn.zoom_button.click()
    _load_missing(bar, 200)
    before = bar._tile_times()
    _drag(bar, bar._x(200) + 1, bar._x(210) + 1, release=False)
    assert bar._tile_times() == before  # nothing jumps under the mouse
    _mouse(bar, QEvent.MouseButtonRelease, bar._x(210) + 1)
    start = p.episodes["E1.mkv"].cuts[0].start
    wanted = []
    bar.frames_wanted.connect(wanted.append)
    assert any(t == pytest.approx(start, abs=0.001) for t in bar.missing_frames())
    qtbot.waitUntil(lambda: bool(wanted), timeout=2000)
    pn.select(1)
    assert 250 in bar.missing_frames()


def test_zoomed_frames_at_the_edges_of_the_file(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 3, 90), Cut("b", 910, 1000)])
    for i in (0, 1):
        pn.select(i)
        pn.zoom_button.click()
        assert all(0 <= t < 1000 for t in bar._tile_times())
        assert p.episodes["E1.mkv"].cuts[i].start in bar._tile_times()


def test_zoom_to_a_long_cut_lines_up_too(qtbot):
    p, pn, bar = _bar(qtbot, [Cut("a", 123, 600)])  # hardly zoomed in
    pn.zoom_button.click()
    assert 123 in bar.missing_frames()
