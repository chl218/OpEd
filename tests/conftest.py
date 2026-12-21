import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

from oped.media import ToolsMissing, find_tools


@pytest.fixture(scope="session")
def tools():
    try:
        return find_tools()
    except ToolsMissing as e:
        pytest.skip(str(e))


class FakeSignal:
    """The connect/emit part of a Qt signal."""

    def __init__(self):
        self._slots = []

    def connect(self, slot) -> None:
        self._slots.append(slot)

    def emit(self, *args) -> None:
        for slot in list(self._slots):
            slot(*args)


class FakePlayer:
    """Stand-in for oped.gui.player.Player (no QtMultimedia needed)."""

    def __init__(self, position: float = 0.0):
        self._pos = position
        self.loaded = None
        self.spans = None
        self.seeks = []
        self.playing = False
        self.playing_changed = FakeSignal()
        self.position_changed = FakeSignal()

    def position(self) -> float:
        return self._pos

    def seek(self, t: float) -> None:
        self.stop()
        self._pos = t
        self.seeks.append(t)
        self.position_changed.emit(t)

    def play_from(self, t: float) -> None:
        self.play_spans([(t, float("inf"))])

    def play_spans(self, spans) -> None:
        self.spans = list(spans)
        self._set_playing(True)

    def load(self, path) -> None:
        self.loaded = path
        self._set_playing(False)

    def stop(self) -> bool:
        was = self.playing
        self._set_playing(False)
        return was

    def unload(self) -> None:
        self.loaded = None
        self._set_playing(False)

    def is_playing(self) -> bool:
        return self.playing

    def _set_playing(self, on: bool) -> None:
        if on != self.playing:
            self.playing = on
            self.playing_changed.emit(on)


def raise_(exc):
    """Return a callable that raises exc (for monkeypatching)."""

    def _raiser(*args, **kwargs):
        raise exc

    return _raiser


@pytest.fixture
def window_with_project(qtbot, tmp_path, monkeypatch):
    """A MainWindow (FakePlayer, fake tools) with a 3-episode season folder open.

    Teardown waits for background workers so none outlives the test.
    """
    from PySide6.QtCore import QThreadPool
    from PySide6.QtWidgets import QApplication

    from oped.gui import main_window

    monkeypatch.setattr(main_window, "find_tools", lambda ffmpeg=None, ffprobe=None: "TOOLS")
    # A test that fails while the window is busy must not hang in the quit question.
    monkeypatch.setattr(main_window, "confirm_quit_while_busy", lambda *a: True)
    season = tmp_path / "Show S1"
    season.mkdir()
    for n in ("E1.mkv", "E2.mkv", "E3.mkv"):
        (season / n).write_bytes(b"")
    w = main_window.MainWindow(player=FakePlayer())
    qtbot.addWidget(w)
    w.open_folder(season)
    yield w, w.project
    QThreadPool.globalInstance().waitForDone(10000)
    QApplication.processEvents()


@pytest.fixture(autouse=True)
def _isolated_qsettings(tmp_path_factory):
    """Keep QSettings (saved ffmpeg paths) out of the user's real profile.

    The app uses IniFormat/UserScope settings (``main_window._settings``), so pointing
    that format's user path at a temp dir isolates them. Never touch
    ``QSettings("oped", "oped")``: that is NativeFormat (the registry on Windows) and
    ``setPath`` does not redirect it. Yields the temp dir.
    """
    try:
        from PySide6.QtCore import QSettings
    except ImportError:
        yield None
        return
    d = tmp_path_factory.mktemp("qsettings")
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(d))
    yield d
