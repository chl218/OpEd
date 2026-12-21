"""Video player widget. QtMultimedia is imported lazily so that importing this module,
the cut panel or the main window never needs a working multimedia backend."""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ..media import Tools, run

PREVIEW_SECONDS = 10.0
PREVIEW_TIMEOUT = 120.0
PLAY_TEXT, STOP_TEXT = "▶ Play", "■ Stop"
SEEK_INTERVAL_MS = 50  # while dragging, the decoder gets the latest position this often
TO_END = float("inf")
LANDING_SLACK = 0.5  # positions below span start minus this are stale (pre-seek)


def clock(t: float, hours: bool) -> str:
    """Whole seconds passed, as a player shows them: 1:05, or 0:01:05 with ``hours``."""
    m, s = divmod(int(max(0.0, t)), 60)
    return f"{m // 60}:{m % 60:02d}:{s:02d}" if hours else f"{m}:{s:02d}"


class Player(QWidget):
    error_occurred = Signal(str)
    playing_changed = Signal(bool)
    position_changed = Signal(float)  # the playhead, in episode time

    def __init__(self, parent=None):
        super().__init__(parent)
        self.tools: Tools | None = None
        self._path: Path | None = None
        self._spans: list[tuple[float, float]] = []
        self._index = -1
        self._landing: tuple[float, float] | None = None  # window a fresh seek must land in
        self._pending = False  # play_spans requested before the media finished loading
        self._loaded = False
        self._source_failed = False
        self._mp = None
        self._video = None
        self._audio = None
        self._backend_failed = False
        self._tmp: Path | None = None
        self._clips: list[tuple[float, Path]] = []
        self._clip_i = 0
        self._preview_offset = 0.0  # source time of the loaded preview clip's start
        self._in_preview = False
        self._last_pos = 0.0
        self._seek_to: float | None = None  # requested, not yet given to the media player
        self._seek_timer = QTimer(self)
        self._seek_timer.setSingleShot(True)
        self._seek_timer.setInterval(SEEK_INTERVAL_MS)
        self._seek_timer.timeout.connect(self._apply_seek)
        self._playing = False  # playing, or waiting for the media to load
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._placeholder = QLabel("No video loaded")
        self._placeholder.setMinimumHeight(180)
        self._layout.addWidget(self._placeholder, 1)
        # Lives here, not in the cut panel: that is disabled while a scan or export runs.
        self.play_button = QPushButton(STOP_TEXT)
        self.play_button.setMinimumWidth(self.play_button.sizeHint().width())
        self.play_button.setToolTip("Play the episode from the marker, or stop (Esc)")
        self.play_button.setFocusPolicy(Qt.NoFocus)
        self.play_button.clicked.connect(self.toggle_play)
        self._update_button()
        controls = QHBoxLayout()
        controls.addWidget(self.play_button)
        self.time_label = QLabel("")
        self.time_label.setToolTip("Current time / length of the episode")
        self.position_changed.connect(self._show_time)
        controls.addSpacing(8)
        controls.addWidget(self.time_label)
        controls.addStretch(1)
        self._layout.addLayout(controls)

    # ---- backend (lazy) ----
    def _create_backend(self):
        from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
        from PySide6.QtMultimediaWidgets import QVideoWidget

        mp = QMediaPlayer(self)
        audio = QAudioOutput(self)
        video = QVideoWidget(self)
        mp.setAudioOutput(audio)
        mp.setVideoOutput(video)
        return mp, video, audio

    def _attach(self, mp) -> None:
        """Adopt a media player object (real or a test double) and connect its signals once."""
        self._mp = mp
        mp.positionChanged.connect(self._on_position)
        mp.errorOccurred.connect(self._on_error)
        mp.mediaStatusChanged.connect(self._on_status)
        mp.durationChanged.connect(lambda _ms: self._show_time(self.position()))

    def _ensure_backend(self) -> bool:
        if self._mp is not None:
            return True
        if self._backend_failed:
            return False
        try:
            mp, video, audio = self._create_backend()
        except Exception as e:  # missing/broken multimedia backend
            self._backend_failed = True
            self._placeholder.setText(f"Video playback is unavailable: {e}")
            self.error_occurred.emit(f"Video playback is unavailable: {e}")
            return False
        self._video, self._audio = video, audio
        self._attach(mp)
        self._layout.insertWidget(0, video, 1)
        video.setMinimumHeight(180)
        self._show_video(True)
        return True

    def _show_video(self, on: bool) -> None:
        """Show the video surface, or the "No video loaded" placeholder instead of it."""
        self._placeholder.setVisible(not on)
        if self._video is not None:
            self._video.setVisible(on)

    # ---- public API ----
    def load(self, path: Path) -> None:
        path = Path(path)
        same = path == self._path and not self._source_failed and not self._in_preview
        self._path = path
        self._set_playing(False)
        self._reset_sequence()
        self._reset_preview_state()
        if not same:
            self._loaded = False  # Qt ignores setSource(same url) and emits no status
        self._source_failed = False
        self._last_pos = 0.0
        ready = self._ensure_backend()
        self._update_button()
        self.position_changed.emit(0.0)
        if not ready:
            return
        self._show_video(True)
        self._mp.stop()
        self._mp.setSource(QUrl.fromLocalFile(str(self._path)))
        self._sync_loaded()

    def unload(self) -> None:
        """Stop and forget the current video, releasing its file."""
        self._path = None
        self._set_playing(False)
        self._reset_sequence()
        self._loaded = False
        self._source_failed = False
        self._last_pos = 0.0
        if self._mp is not None:
            self._mp.stop()
            self._mp.setSource(QUrl())
            self._show_video(False)
        self._show_time(0.0)
        self._reset_preview_state()  # after the clip's file is released
        self._update_button()

    def is_playing(self) -> bool:
        return self._playing

    def stop(self) -> bool:
        """Stop playback, leaving the playhead where it is. Returns whether anything was
        playing (or waiting for the media to load)."""
        if not self._playing:
            return False
        if self._in_preview:
            self._last_pos = self.position()
            self._mp.stop()
            self._restore_source()
        else:
            self._mp.pause()
            self._reset_sequence()
        self._set_playing(False)
        return True

    def play_from(self, t: float) -> None:
        """Play the file from ``t`` to its end; at the end, from the start again."""
        length = 0.0 if self._mp is None or self._source_failed else self._mp.duration() / 1000.0
        self.play_spans([(0.0 if 0 < length <= t + 0.05 else max(0.0, t), TO_END)])

    def toggle_play(self) -> None:
        if not self.stop():
            self.play_from(self.position())

    def _show_time(self, t: float) -> None:
        if self._path is None:
            self.time_label.setText("")
            return
        # On a generated clip the media player knows only the clip's length.
        known = self._loaded and not self._source_failed and self._mp is not None
        length = self._mp.duration() / 1000.0 if known else 0.0
        hours = max(t, length) >= 3600
        text = clock(t, hours)
        self.time_label.setText(f"{text} / {clock(length, hours)}" if length > 0 else text)

    def _update_button(self) -> None:
        self.play_button.setText(STOP_TEXT if self._playing else PLAY_TEXT)
        self.play_button.setEnabled(self._path is not None and not self._backend_failed)

    def _set_playing(self, on: bool) -> None:
        if on == self._playing:
            return
        self._playing = on
        self._update_button()
        if not on:
            self.position_changed.emit(self.position())
        self.playing_changed.emit(on)

    def _sync_loaded(self) -> None:
        """Seed `_loaded` from the player's own status (signals are not always emitted)."""
        if self._loaded or self._mp is None or not hasattr(self._mp, "mediaStatus"):
            return
        try:
            from PySide6.QtMultimedia import QMediaPlayer

            S = QMediaPlayer.MediaStatus
            if self._mp.mediaStatus() in (S.LoadedMedia, S.BufferedMedia, S.BufferingMedia, S.StalledMedia):
                self._loaded = True
        except Exception:
            pass

    def position(self) -> float:
        if self._seek_to is not None:
            return self._seek_to
        if self._in_preview:
            return self._mp.position() / 1000.0 + self._preview_offset
        if self._mp is None or self._source_failed:
            return self._last_pos  # the player may sit on a finished clip
        return self._mp.position() / 1000.0

    def seek(self, t: float) -> None:
        """Stop there: move the playhead to ``t`` and show that frame. Calls in quick
        succession (a drag) are thinned out; the last one always counts."""
        self.stop()
        self._reset_sequence()
        self._last_pos = max(0.0, float(t))
        if self._mp is not None and self._path is not None and not self._source_failed:
            self._seek_to = self._last_pos  # applied by _on_status if still loading
            if not self._seek_timer.isActive():
                self._apply_seek()
        self.position_changed.emit(self._last_pos)

    def _apply_seek(self) -> None:
        if self._seek_to is None:
            return
        self._sync_loaded()
        if not self._loaded:
            return
        t, self._seek_to = self._seek_to, None
        self._mp.pause()  # a stopped player shows no frame
        self._mp.setPosition(round(t * 1000))
        self._seek_timer.start()

    def play_spans(self, spans: list[tuple[float, float]]) -> None:
        spans = [s for s in spans if s[1] > s[0]]
        self._reset_sequence()
        if not spans:
            self.stop()  # not left running with no end point
        if not spans or self._path is None or not self._ensure_backend():
            return
        if self._in_preview:
            self._restore_source()
        self._sync_loaded()
        if self._source_failed or self._mp_errored():
            self._source_failed = True
            self._play_previews(spans)
            return
        self._spans = spans
        self._set_playing(True)
        if not self._loaded:
            self._pending = True  # started from _on_status once the media is ready
            return
        self._start_next()

    # ---- span sequencing ----
    def _reset_sequence(self) -> None:
        self._seek_to = None
        self._spans = []
        self._index = -1
        self._landing = None
        self._pending = False

    def _mp_errored(self) -> bool:
        try:
            from PySide6.QtMultimedia import QMediaPlayer

            return self._mp.error() != QMediaPlayer.Error.NoError
        except Exception:
            return False

    def _start_next(self) -> None:
        self._index += 1
        if self._index >= len(self._spans):
            self._mp.pause()
            self._reset_sequence()
            self._set_playing(False)
            return
        start, end = self._spans[self._index]
        self._landing = (start - LANDING_SLACK, end)
        self._mp.setPosition(int(start * 1000))
        self._mp.play()

    def _on_position(self, ms: int) -> None:
        if self._in_preview:
            if self._playing:
                self.position_changed.emit(self.position())
            return
        if not self._spans or not 0 <= self._index < len(self._spans):
            return
        pos = ms / 1000.0
        end = self._spans[self._index][1]
        if self._landing is not None:
            lo, hi = self._landing
            if not lo <= pos < hi:
                return  # stale position from before the seek took effect
            self._landing = None
        self.position_changed.emit(pos)
        if pos >= end:
            self._start_next()

    def _on_status(self, status) -> None:
        from PySide6.QtMultimedia import QMediaPlayer

        S = QMediaPlayer.MediaStatus
        if self._in_preview:
            if status == S.EndOfMedia:
                self._clip_i += 1
                if self._clip_i < len(self._clips):
                    self._load_clip()
                else:
                    self._mp.pause()
                    self._restore_source()
                    self._set_playing(False)
            return
        if status in (S.LoadedMedia, S.BufferedMedia, S.BufferingMedia, S.StalledMedia):
            self._loaded = True
            self._show_time(self.position())
            if self._pending:
                self._pending = False
                self._start_next()
            else:
                self._apply_seek()
        elif status in (S.NoMedia, S.LoadingMedia, S.InvalidMedia):
            self._loaded = False
        elif status == S.EndOfMedia:
            self._reset_sequence()
            self._set_playing(False)

    # ---- error fallback ----
    def _on_error(self, *args) -> None:
        msg = args[1] if len(args) > 1 else "playback error"
        if self._in_preview:
            self._set_playing(False)
            self.error_occurred.emit(f"Preview clip playback failed: {msg}")
            return
        self._source_failed = True
        spans = self._spans
        pending_spans = bool(spans) or self._pending
        if pending_spans and self.tools is not None and self._path is not None:
            self._reset_sequence()
            self.error_occurred.emit(f"Playback failed ({msg}); using generated preview clips.")
            self._play_previews(spans)
            return
        self._reset_sequence()
        self._set_playing(False)
        self.error_occurred.emit(f"Playback failed: {msg}")

    def _play_previews(self, spans: list[tuple[float, float]]) -> None:
        if self.tools is None or self._path is None:
            self._set_playing(False)
            self.error_occurred.emit("Playback failed and ffmpeg is unavailable for preview clips.")
            return
        self._cleanup_tmp()
        start, end = spans[-1]
        self._last_pos = min(end, start + PREVIEW_SECONDS)  # the playhead once previews finish
        self._tmp = Path(tempfile.mkdtemp(prefix="oped-preview-"))
        clips: list[tuple[float, Path]] = []
        try:
            for i, (start, end) in enumerate(spans):
                out = self._tmp / f"clip{i}.mp4"
                run(
                    [
                        self.tools.ffmpeg, "-y", "-ss", f"{start:.3f}", "-i", str(self._path),
                        "-t", f"{min(PREVIEW_SECONDS, end - start):.3f}",
                        "-map", "0:v:0", "-map", "0:a:0?", "-sn", "-dn",
                        "-pix_fmt", "yuv420p",
                        "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", str(out),
                    ],
                    timeout=PREVIEW_TIMEOUT,
                )
                clips.append((start, out))
        except Exception as e:
            self._set_playing(False)
            self.error_occurred.emit(f"Could not generate preview clips: {e}")
            self._cleanup_tmp()
            return
        self._clips = clips
        self._clip_i = 0
        self._in_preview = True
        self._set_playing(True)
        self._load_clip()

    def _load_clip(self) -> None:
        start, path = self._clips[self._clip_i]
        self._preview_offset = start
        self._mp.setSource(QUrl.fromLocalFile(str(path)))
        self._mp.play()

    def _reset_preview_state(self) -> None:
        self._in_preview = False
        self._preview_offset = 0.0
        self._clips = []
        self._clip_i = 0
        self._cleanup_tmp()

    def _restore_source(self) -> None:
        self._reset_preview_state()
        self._reset_sequence()
        self._loaded = False
        if self._mp is not None and self._path is not None and not self._source_failed:
            self._mp.setSource(QUrl.fromLocalFile(str(self._path)))

    def _cleanup_tmp(self) -> None:
        if self._tmp is not None:
            shutil.rmtree(self._tmp, ignore_errors=True)
            self._tmp = None

    def closeEvent(self, event) -> None:
        if self._mp is not None:
            self._mp.stop()
        self._cleanup_tmp()
        super().closeEvent(event)
