"""Loads the time bar's pictures in the background, one episode at a time."""
from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from ..media import Tools
from ..thumbs import BASE_FRAMES, load_order, thumb_times, thumbnail
from .workers import Worker

THUMB_COUNT = BASE_FRAMES
CACHED_EPISODES = 12  # about 2 MB each
MAX_FAILURES = 3  # in a row: the file cannot be read, stop trying


class ThumbLoader(QObject):
    """``load`` replaces what was loading. Pictures arrive one by one through
    ``frame_ready(time, QImage)``; a file that cannot be read just gives none.
    ``load_more`` adds pictures for a zoomed-in part; those are not kept here."""

    frame_ready = Signal(float, QImage)
    _loaded = Signal(int, float, QImage, bool)  # from the worker thread, so queued

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cache: OrderedDict[Path, dict[float, QImage]] = OrderedDict()
        self._cancel = threading.Event()
        self._cancel_more = threading.Event()
        self._token = 0
        self._tools: Tools | None = None
        self._path: Path | None = None
        self._workers: list[tuple[Worker, threading.Event]] = []  # kept alive while running
        self._loaded.connect(self._on_loaded)

    def cancel(self) -> None:
        self._cancel.set()
        self._cancel_more.set()
        self._token += 1
        self._path = None

    def load(self, tools: Tools, path: Path, duration: float) -> None:
        self.cancel()
        self._tools, self._path = tools, path
        cached = self._cache.setdefault(path, {})
        self._cache.move_to_end(path)
        while len(self._cache) > CACHED_EPISODES:
            self._cache.popitem(last=False)
        for t, img in cached.items():
            self.frame_ready.emit(t, img)
        times = thumb_times(duration, THUMB_COUNT)
        todo = [times[i] for i in load_order(THUMB_COUNT) if times and times[i] not in cached]
        if todo:
            self._cancel = self._start(todo, exact=False)

    def load_more(self, times: list[float]) -> None:
        """Also load the exact frames at ``times``, instead of what was asked before."""
        if self._path is not None and times:
            self._cancel_more.set()
            self._cancel_more = self._start(list(times), exact=True)

    def _start(self, todo: list[float], exact: bool) -> threading.Event:
        """Load in the background; set the returned event to stop."""
        tools, path = self._tools, self._path
        token, cancel, done = self._token, threading.Event(), threading.Event()

        def work(progress):
            failures = 0
            try:
                for i, t in enumerate(todo):
                    progress(path.name, i / len(todo))  # stops here once cancelled
                    try:
                        img = QImage.fromData(
                            thumbnail(tools, path, t, exact=True) if exact else thumbnail(tools, path, t))
                    except Exception:  # noqa: BLE001 - decoration only: never an error to show
                        failures += 1
                        if failures == MAX_FAILURES:
                            return
                        continue
                    failures = 0
                    if not img.isNull():
                        self._loaded.emit(token, t, img, not exact)
            finally:
                done.set()

        worker = Worker(work, cancel)
        self._workers = [(w, d) for w, d in self._workers if not d.is_set()] + [(worker, done)]
        worker.start()
        return cancel

    def _on_loaded(self, token: int, t: float, img: QImage, keep: bool) -> None:
        if token != self._token or self._path is None:
            return  # another episode was selected meanwhile
        if keep:
            self._cache[self._path][t] = img
        self.frame_ready.emit(t, img)
