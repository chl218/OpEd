"""The time bar: the episode as a strip of frames, with its cuts, the marker and time marks."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from ..project import Cut

BAR_HEIGHT, RULER_HEIGHT = 56, 28
RADIUS = 8
GRIPS_MIN_PX = 24  # a narrower cut has no room for its handles
LABEL_PAD = 8
GRAB_PX = 6  # how close to a cut's end the mouse grabs that end
DRAG_THRESHOLD = 3  # px; less is an unsteady click, not a drag
TICK_MIN_PX = 60
TICK_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600)
TRACK_COLOR = QColor("#2b2f38")
MARKER_COLOR = QColor("lime")
MIN_FRAMES = 24  # frames expected per episode: how far one may be from its place
STATUS_COLORS = {
    "proposed": QColor("#f5b83d"),
    "approved": QColor("#34c77b"),
    "rejected": QColor("#ef5b5b"),
}


def tick_times(duration: float, width: float) -> list[float]:
    """Times to mark on a bar ``width`` px wide: round steps at least TICK_MIN_PX apart."""
    if duration <= 0 or width <= 0:
        return []
    need = duration * TICK_MIN_PX / width
    step = next((s for s in TICK_STEPS if s >= need), None)
    if step is None:
        step = math.ceil(need / 3600) * 3600
    return [float(i * step) for i in range(int(duration // step) + 1)]


def tick_label(t: float) -> str:
    h, rem = divmod(int(round(t)), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class Timeline(QWidget):
    """The episode as a strip of frames with its cuts, and time marks below it.

    It only reports what the mouse does; the panel changes the cuts. Clicking a cut selects
    it. Clicking anywhere, or dragging on free space or on the time marks, moves the marker.
    Dragging the selected cut reports ``part`` ("start", "end" or "move") and the
    distance in seconds since the press."""

    cut_clicked = Signal(int)
    dragged = Signal(str, float)
    drag_finished = Signal()
    marker_moved = Signal(float)
    marker_released = Signal()

    def __init__(self):
        super().__init__()
        self.setFixedHeight(BAR_HEIGHT + RULER_HEIGHT)
        self.setMouseTracking(True)  # for the cursor shapes
        self.setFocusPolicy(Qt.ClickFocus)  # a press first commits a time being typed
        self.setToolTip("Click to place the marker. Drag the selected cut to move it, "
                        "or one of its ends to adjust it.")
        self.duration = 0.0
        self.cuts: list[Cut] = []
        self.labels: list[str] = []
        self._frames: dict[float, QImage] = {}
        self._film: QPixmap | None = None
        self._film_key: tuple = ()
        self.selected = -1
        self.marker: float | None = None  # where playback is, or starts
        # What a press grabbed: a part of the selected cut, "marker", or "click" (another cut)
        self._part: str | None = None
        self._press_x = 0.0
        self._dragging = False  # the press moved past DRAG_THRESHOLD

    def set_data(self, duration: float, cuts: list[Cut], selected: int,
                 labels: list[str] | None = None) -> None:
        self.duration, self.cuts, self.selected = duration, cuts, selected
        self.labels = labels or []
        self.update()

    def set_marker(self, t: float | None) -> None:
        self.marker = t
        self.update()

    # ---- mouse ----
    def _time_at(self, x: float) -> float:
        return min(max(0.0, x / self.width() * self.duration), self.duration)

    def _span_px(self, c: Cut) -> tuple[float, float]:
        return c.start / self.duration * self.width(), c.end / self.duration * self.width()

    def _part_at(self, x: float) -> str | None:
        """The part of the selected cut under ``x``. The ends reach GRAB_PX outside the cut
        and at most a quarter of its width inside, so a narrow cut can still be moved."""
        if self.duration <= 0 or not 0 <= self.selected < len(self.cuts):
            return None
        x0, x1 = self._span_px(self.cuts[self.selected])
        inside = min(GRAB_PX, (x1 - x0) / 4)
        if x0 - GRAB_PX <= x <= x0 + inside:
            return "start"
        if x1 - inside <= x <= x1 + GRAB_PX:
            return "end"
        return "move" if x0 < x < x1 else None

    def _cut_at(self, x: float) -> int:
        """The topmost cut under ``x`` (later cuts are drawn over earlier ones), or -1."""
        if self.duration > 0:
            for i in reversed(range(len(self.cuts))):
                x0, x1 = self._span_px(self.cuts[i])
                if x0 <= x <= max(x1, x0 + 2):
                    return i
        return -1

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        x = event.position().x()
        self._press_x, self._dragging = x, False
        if self.duration <= 0:
            return
        self._part = self._part_at(x) if event.position().y() < BAR_HEIGHT else "marker"
        if self._part is None:
            i = self._cut_at(x)
            self._part = "click" if i >= 0 else "marker"
            if i >= 0:
                self.cut_clicked.emit(i)
        if self._part == "marker":
            self.marker_moved.emit(self._time_at(x))

    def mouseMoveEvent(self, event) -> None:
        x = event.position().x()
        if self._part is not None and not event.buttons() & Qt.LeftButton:
            self._finish_drag()  # the release went elsewhere, e.g. to a dialog
        if self._part is None:
            part = self._part_at(x) if event.position().y() < BAR_HEIGHT else None
            self.setCursor(Qt.ArrowCursor if part is None else
                           Qt.OpenHandCursor if part == "move" else Qt.SizeHorCursor)
            return
        if not self._dragging and abs(x - self._press_x) < DRAG_THRESHOLD:
            return
        if self._part == "marker":
            self.marker_moved.emit(self._time_at(x))
            return
        self._dragging = True
        if self._part == "click":
            return  # only the selected cut can be dragged
        self.dragged.emit(self._part, (x - self._press_x) / self.width() * self.duration)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton:
            self._finish_drag()

    def _finish_drag(self) -> None:
        part, dragged = self._part, self._dragging
        self.cancel_drag()
        if part == "marker":
            self.marker_released.emit()
        elif dragged and part != "click":
            self.drag_finished.emit()
        elif part is not None and not dragged:  # a click on a cut
            self.marker_moved.emit(self._time_at(self._press_x))
            self.marker_released.emit()

    def cancel_drag(self) -> None:
        """Forget the press: further moves do nothing until the next one."""
        self._part, self._dragging = None, False

    # ---- frames ----
    def add_frame(self, t: float, image: QImage) -> None:
        self._frames[t] = image
        self._film = None
        self.update()

    def clear_frames(self) -> None:
        self._frames.clear()
        self._film = None
        self.update()

    def frame_count(self) -> int:
        return len(self._frames)

    def _filmstrip(self) -> QPixmap:
        """The frames side by side, kept until one arrives or the width changes: the marker
        repaints the bar many times a second."""
        w, ratio = self.width(), self.devicePixelRatioF()
        if self._film is not None and self._film_key == (w, ratio, self.duration):
            return self._film
        film = QPixmap(max(1, round(w * ratio)), round(BAR_HEIGHT * ratio))
        film.setDevicePixelRatio(ratio)
        film.fill(TRACK_COLOR)
        if self._frames and self.duration > 0:
            first = next(iter(self._frames.values()))
            count = max(1, round(w / (BAR_HEIGHT * first.width() / max(1, first.height()))))
            tile = w / count
            p = QPainter(film)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            for i in range(count):
                middle = (i + 0.5) * self.duration / count
                t = min(self._frames, key=lambda t: abs(t - middle))
                if abs(t - middle) > self.duration / count + self.duration / MIN_FRAMES:
                    continue  # its own frame has not arrived: better none than a wrong one
                img = self._frames[t]
                # fill the tile, cropping what does not fit
                iw, ih = img.width(), img.height()
                sw = min(iw, ih * tile / BAR_HEIGHT)
                sh = min(ih, iw * BAR_HEIGHT / tile)
                p.drawImage(QRectF(i * tile, 0, tile, BAR_HEIGHT), img,
                            QRectF((iw - sw) / 2, (ih - sh) / 2, sw, sh))
            p.end()
        self._film, self._film_key = film, (w, ratio, self.duration)
        return film

    # ---- painting ----
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        track = QPainterPath()
        track.addRoundedRect(QRectF(0, 0, self.width(), BAR_HEIGHT), RADIUS, RADIUS)
        p.save()
        p.setClipPath(track)
        p.drawPixmap(0, 0, self._filmstrip())
        if self.duration > 0:
            order = [i for i in range(len(self.cuts)) if i != self.selected]
            if 0 <= self.selected < len(self.cuts):
                order.append(self.selected)  # on top, so its handles are always visible
            for i in order:
                self._paint_cut(p, i)
        p.restore()
        if self.duration > 0:
            self._paint_ruler(p)
            if self.marker is not None:
                self._paint_marker(p, self.marker)
        p.end()

    def _paint_cut(self, p: QPainter, i: int) -> None:
        c, selected = self.cuts[i], i == self.selected
        x0, x1 = self._span_px(c)
        r = QRectF(x0, 0, max(3.0, x1 - x0), BAR_HEIGHT)
        color = STATUS_COLORS.get(c.status, STATUS_COLORS["proposed"])
        fill = QColor(color)
        fill.setAlpha(150 if selected else 105)
        inner = r.adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor("white") if selected else color, 2))
        p.setBrush(fill)
        p.drawRoundedRect(inner, 5, 5)
        grips = selected and r.width() >= GRIPS_MIN_PX
        if grips:
            p.setPen(Qt.NoPen)
            p.setBrush(QColor("white"))
            for x in (r.left() + 5, r.right() - 8):
                p.drawRoundedRect(QRectF(x, BAR_HEIGHT / 2 - 10, 3, 20), 1.5, 1.5)
        text = self.shown_label(i)
        if not text:
            return
        metrics = p.fontMetrics()
        width = metrics.horizontalAdvance(text) + LABEL_PAD
        box = QRectF(r.center().x() - width / 2, (BAR_HEIGHT - metrics.height() - 4) / 2,
                     width, metrics.height() + 4)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(0, 0, 0, 150))  # readable over any frame
        p.drawRoundedRect(box, 4, 4)
        p.setPen(QColor("white"))
        p.drawText(box, Qt.AlignCenter, text)

    def shown_label(self, i: int) -> str:
        """The label as it fits inside the cut, or "" if hardly any of it would."""
        if self.duration <= 0 or i >= len(self.labels):
            return ""
        x0, x1 = self._span_px(self.cuts[i])
        grips = i == self.selected and x1 - x0 >= GRIPS_MIN_PX
        room = int(x1 - x0 - (18 if grips else 6) - LABEL_PAD)
        text = self.fontMetrics().elidedText(self.labels[i], Qt.ElideRight, max(0, room))
        return text if text == self.labels[i] or len(text) > 3 else ""

    def _paint_ruler(self, p: QPainter) -> None:
        w = self.width()
        color = self.palette().color(self.foregroundRole())
        faint = QColor(color)
        faint.setAlpha(90)
        metrics = p.fontMetrics()
        times = tick_times(self.duration, w)
        if len(times) > 1:
            p.setPen(QPen(faint, 1))
            minor = times[1] / 4
            for i in range(int(self.duration // minor) + 1):
                x = i * minor / self.duration * w
                p.drawLine(QPointF(x, BAR_HEIGHT + 4), QPointF(x, BAR_HEIGHT + 7))
        for t in times:
            x = min(t / self.duration * w, w - 1)
            p.setPen(QPen(color, 1))
            p.drawLine(QPointF(x, BAR_HEIGHT + 3), QPointF(x, BAR_HEIGHT + 9))
            text = tick_label(t)
            size = metrics.horizontalAdvance(text)
            left = min(max(0.0, x - size / 2), w - size)
            p.drawText(QPointF(left, BAR_HEIGHT + 10 + metrics.ascent()), text)

    def _paint_marker(self, p: QPainter, t: float) -> None:
        w = self.width()
        x = min(max(1.0, t / self.duration * w), w - 1)
        for color, width in ((QColor(0, 0, 0, 170), 4), (MARKER_COLOR, 2)):
            p.setPen(QPen(color, width))  # an outline first, to stand out on any frame
            p.drawLine(QPointF(x, 0), QPointF(x, BAR_HEIGHT + 8))
        metrics = p.fontMetrics()
        text = tick_label(int(t))  # seconds passed, as under the video
        width = metrics.horizontalAdvance(text) + 12
        box = QRectF(min(max(0.0, x - width / 2), max(0.0, w - width)), BAR_HEIGHT + 8,
                     width, metrics.height() + 2)
        p.setPen(Qt.NoPen)
        p.setBrush(MARKER_COLOR)
        p.drawRoundedRect(box, box.height() / 2, box.height() / 2)
        p.setPen(QColor("black"))
        p.drawText(box, Qt.AlignCenter, text)
