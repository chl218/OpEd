"""Loads the time bar's pictures in the background, one episode at a time."""
from __future__ import annotations

import threading
from collections import OrderedDict
from pathlib import Path

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QImage

from ..media import Tools
from ..thumbs import load_order, thumb_times, thumbnail
from .workers import Worker

THUMB_COUNT = 24
CACHED_EPISODES = 12  # about 2 MB each
MAX_FAILURES = 3  # in a row: the file cannot be read, stop trying


class ThumbLoader(QObject):
    """``load`` replaces what was loading. Pictures arrive one by one through
    ``frame_ready(time, QImage)``; a file that cannot be read just gives none."""

    frame_ready = Signal(float, QImage)
    _loaded = Signal(int, float, QImage)  # from the worker thread, so queued

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cache: OrderedDict[Path, dict[float, QImage]] = OrderedDict()
        self._cancel = threading.Event()
        self._token = 0
        self._path: Path | None = None
        self._workers: list[tuple[Worker, threading.Event]] = []  # kept alive while running
        self._loaded.connect(self._on_loaded)

    def cancel(self) -> None:
        self._cancel.set()
        self._token += 1
        self._path = None

    def load(self, tools: Tools, path: Path, duration: float) -> None:
        self.cancel()
        self._path = path
        cached = self._cache.setdefault(path, {})
        self._cache.move_to_end(path)
        while len(self._cache) > CACHED_EPISODES:
            self._cache.popitem(last=False)
        for t, img in cached.items():
            self.frame_ready.emit(t, img)
        times = thumb_times(duration, THUMB_COUNT)
        todo = [times[i] for i in load_order(THUMB_COUNT) if times and times[i] not in cached]
        if not todo:
            return
        token, cancel, done = self._token, threading.Event(), threading.Event()
        self._cancel = cancel

        def work(progress):
            failures = 0
            try:
                for i, t in enumerate(todo):
                    progress(path.name, i / len(todo))  # stops here once cancelled
                    try:
                        img = QImage.fromData(thumbnail(tools, path, t))
                    except Exception:  # noqa: BLE001 - decoration only: never an error to show
                        failures += 1
                        if failures == MAX_FAILURES:
                            return
                        continue
                    failures = 0
                    if not img.isNull():
                        self._loaded.emit(token, t, img)
            finally:
                done.set()

        worker = Worker(work, cancel)
        self._workers = [(w, d) for w, d in self._workers if not d.is_set()] + [(worker, done)]
        worker.start()

    def _on_loaded(self, token: int, t: float, img: QImage) -> None:
        if token != self._token or self._path is None:
            return  # another episode was selected meanwhile
        self._cache[self._path][t] = img
        self.frame_ready.emit(t, img)
