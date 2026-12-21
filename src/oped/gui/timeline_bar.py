"""The time bar: the episode as a strip of frames, with its cuts, the marker and time marks."""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QWidget

from ..project import Cut
from ..thumbs import BASE_FRAMES, frame_time

BAR_HEIGHT, RULER_HEIGHT = 56, 28
RADIUS = 8
GRIPS_MIN_PX = 24  # a narrower cut has no room for its handles
LABEL_PAD = 8
GRAB_PX = 6  # how close to a cut's end the mouse grabs that end
MARKER_GRAB_PX = 5  # how close to the marker's line the mouse grabs it
TICK_WIDTH, TICK_HEIGHT = 12, 11  # the marker's handle, at the top of its line
DRAG_THRESHOLD = 3  # px; less is an unsteady click, not a drag
TICK_MIN_PX = 60
TICK_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600)
TRACK_COLOR = QColor("#2b2f38")
MARKER_COLOR = QColor("lime")
MIN_SPAN = 2.0  # s; the closest zoom
ZOOM_STEP = 1.25  # per notch of the mouse wheel
SCROLL_STEP = 0.1  # of what is shown, per notch
FOLLOW_MARGIN = 0.1  # where the marker lands when the view follows playback
FRAMES_DELAY_MS = 250  # wait until the zooming stops before loading frames
LAST_FRAME = 0.2  # s before the end of the file; later there may be no frame to load
MAX_FRAMES = 200  # extra ones kept for zoomed-in views, about 90 KB each
STATUS_COLORS = {
    "proposed": QColor("#f5b83d"),
    "approved": QColor("#34c77b"),
    "rejected": QColor("#ef5b5b"),
}


def tick_step(span: float, width: float) -> float:
    """Seconds between marks: a round step, at least TICK_MIN_PX apart."""
    need = span * TICK_MIN_PX / width
    step = next((s for s in TICK_STEPS if s >= need), None)
    return step if step is not None else math.ceil(need / 3600) * 3600


def tick_times(span: float, width: float, start: float = 0.0) -> list[float]:
    """Times to mark on a bar ``width`` px wide that shows ``span`` seconds from ``start``."""
    if span <= 0 or width <= 0:
        return []
    step = tick_step(span, width)
    return [float(i * step)
            for i in range(math.ceil(start / step), int((start + span) // step) + 1)]


def tick_label(t: float) -> str:
    h, rem = divmod(int(round(t)), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class Timeline(QWidget):
    """The episode as a strip of frames with its cuts, and time marks below it.

    It only reports what the mouse does; the panel changes the cuts. Clicking a cut selects
    it. Clicking anywhere, or dragging on free space or on the time marks, moves the marker.
    Dragging the selected cut reports ``part`` ("start", "end" or "move") and the
    distance in seconds since the press.

    It shows the whole episode or, zoomed in, a part of it (``view``)."""

    cut_clicked = Signal(int)
    dragged = Signal(str, float)
    drag_finished = Signal()
    marker_moved = Signal(float)
    marker_released = Signal()
    view_changed = Signal()
    frames_wanted = Signal(list)  # times of the frames a zoomed-in view lacks

    def __init__(self):
        super().__init__()
        self.setFixedHeight(BAR_HEIGHT + RULER_HEIGHT)
        self.setMouseTracking(True)  # for the cursor shapes
        self.setFocusPolicy(Qt.ClickFocus)  # a press first commits a time being typed
        self.setToolTip("Click to place the marker. Drag the selected cut to move it, "
                        "or one of its ends to adjust it.\n"
                        "Ctrl + mouse wheel zooms; the wheel alone then moves along.")
        self.duration = 0.0
        self._start = self._end = 0.0  # the part shown
        self._anchor = 0.0  # where a picture begins when zoomed in: the selected cut's start
        self._frames_timer = QTimer(self)
        self._frames_timer.setSingleShot(True)
        self._frames_timer.setInterval(FRAMES_DELAY_MS)
        self._frames_timer.timeout.connect(self._ask_frames)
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
        self._grab = 0.0  # px from the press to the marker, so grabbing does not move it
        self._mouse: QPointF | None = None  # where the mouse hovers
        self._dragging = False  # the press moved past DRAG_THRESHOLD

    def set_data(self, duration: float, cuts: list[Cut], selected: int,
                 labels: list[str] | None = None) -> None:
        new_selection = selected != self.selected
        same = duration == self.duration
        self.duration, self.cuts, self.selected = duration, cuts, selected
        self.labels = labels or []
        if not same:
            self.show_all()
        elif new_selection and self._part is None and 0 <= selected < len(cuts):
            c = cuts[selected]
            if c.end <= self._start or c.start >= self._end:  # out of view: bring it in
                half = (self._end - self._start) / 2
                self.set_view((c.start + c.end) / 2 - half, (c.start + c.end) / 2 + half)
        self._line_up()
        self.update()

    def set_marker(self, t: float | None) -> None:
        """Move the marker. If it runs out of a zoomed-in view, the view follows; if the
        user has moved the view away from it, the view stays."""
        before, self.marker = self.marker, t
        if (before is not None and t is not None and self._part is None and self.zoomed()
                and self._start <= before <= self._end and not self._start <= t <= self._end):
            span = self._end - self._start
            self.set_view(t - FOLLOW_MARGIN * span, t + (1 - FOLLOW_MARGIN) * span)
        self.update()

    # ---- zoom ----
    def view(self) -> tuple[float, float]:
        return self._start, self._end

    def zoomed(self) -> bool:
        return self._end - self._start < self.duration

    def show_all(self) -> None:
        self.set_view(0.0, self.duration)

    def set_view(self, start: float, end: float) -> None:
        """Show ``start`` to ``end``, kept within the episode and at least MIN_SPAN long."""
        span = min(max(end - start, MIN_SPAN), self.duration)
        start = min(max(0.0, start), self.duration - span)
        if (start, start + span) == (self._start, self._end):
            return
        self._start, self._end = start, start + span
        self._frames_timer.start()
        self.view_changed.emit()
        self.update()

    def wheelEvent(self, event) -> None:
        notches = (event.angleDelta().y() or event.angleDelta().x()) / 120
        zoom = bool(event.modifiers() & Qt.ControlModifier)
        if self.duration <= 0 or self._part is not None or not (zoom or self.zoomed()):
            event.ignore()
            return
        span = self._end - self._start
        if zoom:
            share = event.position().x() / self.width()
            under = self._start + share * span  # stays under the pointer
            span = min(max(span * ZOOM_STEP ** -notches, MIN_SPAN), self.duration)
            self.set_view(under - share * span, under + (1 - share) * span)
        else:
            step = -notches * SCROLL_STEP * span
            self.set_view(self._start + step, self._end + step)
        event.accept()

    def resizeEvent(self, event) -> None:
        self._frames_timer.start()  # a wider bar may have room for more frames
        super().resizeEvent(event)

    # ---- mouse ----
    def _x(self, t: float) -> float:
        return (t - self._start) / (self._end - self._start) * self.width()

    def _time_at(self, x: float) -> float:
        t = self._start + x / self.width() * (self._end - self._start)
        return min(max(0.0, t), self.duration)

    def _span_px(self, c: Cut) -> tuple[float, float]:
        return self._x(c.start), self._x(c.end)

    def _on_marker(self, pos: QPointF) -> bool:
        """Whether ``pos`` is on the marker, which goes before any cut under it."""
        if self.marker is None or self.duration <= 0 or not self._start <= self.marker <= self._end:
            return False
        reach = TICK_WIDTH / 2 + 2 if pos.y() <= TICK_HEIGHT else MARKER_GRAB_PX
        return abs(pos.x() - self._x(self.marker)) <= reach

    def _marker_lit(self) -> bool:
        if self._part is not None:
            return self._part == "marker"
        return self._mouse is not None and self._on_marker(self._mouse)

    def _end_reach(self, x: float) -> float:
        """How far from the end of a cut at ``x`` the mouse grabs it: further when the marker
        covers it, as after playing the cut."""
        if self.marker is not None and abs(self._x(self.marker) - x) <= GRAB_PX + MARKER_GRAB_PX:
            return GRAB_PX + 2 * MARKER_GRAB_PX
        return GRAB_PX

    def _part_at(self, x: float) -> str | None:
        """The part of the selected cut under ``x``. The ends reach outside the cut and at
        most a quarter of its width inside, so a narrow cut can still be moved."""
        if self.duration <= 0 or not 0 <= self.selected < len(self.cuts):
            return None
        x0, x1 = self._span_px(self.cuts[self.selected])
        quarter = (x1 - x0) / 4
        reach0, reach1 = self._end_reach(x0), self._end_reach(x1)
        if x0 - reach0 <= x <= x0 + min(reach0, quarter):
            return "start"
        if x1 - min(reach1, quarter) <= x <= x1 + reach1:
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
        self._press_x, self._dragging, self._grab = x, False, 0.0
        if self.duration <= 0:
            return
        if self._on_marker(event.position()):
            self._part, self._grab = "marker", self._x(self.marker) - x
            self.update()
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
        lit = self._marker_lit()
        self._mouse = event.position()
        if self._marker_lit() != lit:
            self.update()
        if self._part is None:
            part = self._part_at(x) if event.position().y() < BAR_HEIGHT else None
            self.setCursor(Qt.SplitHCursor if self._marker_lit() else
                           Qt.ArrowCursor if part is None else
                           Qt.OpenHandCursor if part == "move" else Qt.SizeHorCursor)
            return
        if not self._dragging and abs(x - self._press_x) < DRAG_THRESHOLD:
            return
        self._dragging = True
        if self._part == "marker":
            self.marker_moved.emit(self._time_at(x + self._grab))
            return
        if self._part == "click":
            return  # only the selected cut can be dragged
        self.dragged.emit(
            self._part, (x - self._press_x) / self.width() * (self._end - self._start))

    def leaveEvent(self, event) -> None:
        self._mouse = None
        self.update()
        super().leaveEvent(event)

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
        self.update()  # the marker may no longer be held

    # ---- frames ----
    def add_frame(self, t: float, image: QImage) -> None:
        self._frames[t] = image
        if len(self._frames) > MAX_FRAMES + BASE_FRAMES:
            base = {frame_time(i, BASE_FRAMES, self.duration) for i in range(BASE_FRAMES)}
            middle = (self._start + self._end) / 2
            extra = [f for f in self._frames if f not in base]
            if extra:
                del self._frames[max(extra, key=lambda f: abs(f - middle))]
        self._film = None
        self.update()

    def clear_frames(self) -> None:
        self._frames.clear()
        self._film = None
        self.update()

    def frame_count(self) -> int:
        return len(self._frames)

    def _line_up(self) -> None:
        """Start the pictures of a zoomed-in view at the selected cut. Not while something is
        dragged: they would run along under the mouse."""
        if self._part is None:
            chosen = 0 <= self.selected < len(self.cuts)
            anchor = self.cuts[self.selected].start if chosen else 0.0
            if anchor != self._anchor:
                self._anchor = anchor
                self._frames_timer.start()

    def _tiles(self) -> tuple[float, list[tuple[float, float]]]:
        """How the pictures are laid out: the width of one, and per picture in view its x
        and the time of its frame.

        With the whole episode shown, they are spread evenly over it and use the BASE_FRAMES.
        Zoomed in, each shows the frame at its left edge and one begins where the selected
        cut does. Either way moving along slides them."""
        first = next(iter(self._frames.values()), None)
        shape = 16 / 9 if first is None else first.width() / max(1, first.height())
        w, tile = self.width(), BAR_HEIGHT * shape
        if not self.zoomed():
            count = max(1, round(w / tile))
            return w / count, [
                (i * w / count,
                 frame_time(int((i + 0.5) / count * BASE_FRAMES), BASE_FRAMES, self.duration))
                for i in range(count)]
        secs = tile * (self._end - self._start) / w
        times = [self._anchor + i * secs
                 for i in range(math.floor((self._start - self._anchor) / secs),
                                math.ceil((self._end - self._anchor) / secs))]
        last = self.duration - LAST_FRAME
        return tile, [(self._x(t), round(min(max(0.0, t), last), 3)) for t in times]

    def _tile_times(self) -> list[float]:
        return [t for _x, t in self._tiles()[1]]

    def missing_frames(self) -> list[float]:
        """The frames a zoomed-in view needs and lacks, from its middle outwards. The
        BASE_FRAMES of the whole episode are loaded without being asked for."""
        if self.width() <= 0 or not self.zoomed():
            return []
        middle = (self._start + self._end) / 2
        return sorted(set(self._tile_times()) - self._frames.keys(), key=lambda t: abs(t - middle))

    def _ask_frames(self) -> None:
        times = self.missing_frames()
        if times:
            self.frames_wanted.emit(times)

    def _picture(self, t: float) -> tuple[QImage | None, bool]:
        """The frame for ``t``, and whether it is the right one or only stands in."""
        if t in self._frames or not self._frames:
            return self._frames.get(t), True
        near = min(self._frames, key=lambda f: abs(f - t))
        if self.zoomed():
            return self._frames[near], False
        # one of its neighbours will do until it arrives, or if it cannot be read
        close = abs(near - t) < 1.5 * self.duration / BASE_FRAMES
        return (self._frames[near] if close else None), True

    def _filmstrip(self) -> QPixmap:
        """The frames side by side, kept until one arrives or the view changes: the marker
        repaints the bar many times a second."""
        w, ratio = self.width(), self.devicePixelRatioF()
        key = (w, ratio, self.duration, self._start, self._end, self._anchor)
        if self._film is not None and self._film_key == key:
            return self._film
        film = QPixmap(max(1, round(w * ratio)), round(BAR_HEIGHT * ratio))
        film.setDevicePixelRatio(ratio)
        film.fill(TRACK_COLOR)
        if self._frames and self.duration > 0:
            tile, shown = self._tiles()
            p = QPainter(film)
            p.setRenderHint(QPainter.SmoothPixmapTransform)
            for x, t in shown:
                img, right = self._picture(t)
                if img is None:
                    continue
                # fill the tile, cropping what does not fit
                iw, ih = img.width(), img.height()
                sw = min(iw, ih * tile / BAR_HEIGHT)
                sh = min(ih, iw * BAR_HEIGHT / tile)
                p.setOpacity(1.0 if right else 0.35)
                p.drawImage(QRectF(x, 0, tile, BAR_HEIGHT), img,
                            QRectF((iw - sw) / 2, (ih - sh) / 2, sw, sh))
            p.end()
        self._film, self._film_key = film, key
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
            if self.marker is not None and self._start <= self.marker <= self._end:
                self._paint_marker(p, self.marker)
        p.end()

    def _paint_cut(self, p: QPainter, i: int) -> None:
        c, selected = self.cuts[i], i == self.selected
        x0, x1 = self._span_px(c)
        if x1 < -3 or x0 > self.width() + 3:
            return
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
        left, right = max(0.0, x0), min(float(self.width()), x1)  # the part in view
        box = QRectF((left + right) / 2 - width / 2, (BAR_HEIGHT - metrics.height() - 4) / 2,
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
        x0, x1 = max(0.0, x0), min(float(self.width()), x1)
        room = int(x1 - x0 - (18 if grips else 6) - LABEL_PAD)
        text = self.fontMetrics().elidedText(self.labels[i], Qt.ElideRight, max(0, room))
        return text if text == self.labels[i] or len(text) > 3 else ""

    def _paint_ruler(self, p: QPainter) -> None:
        w = self.width()
        color = self.palette().color(self.foregroundRole())
        faint = QColor(color)
        faint.setAlpha(90)
        metrics = p.fontMetrics()
        span = self._end - self._start
        if w > 0:
            p.setPen(QPen(faint, 1))
            minor = tick_step(span, w) / 4
            for i in range(math.ceil(self._start / minor), int(self._end // minor) + 1):
                x = self._x(i * minor)
                p.drawLine(QPointF(x, BAR_HEIGHT + 4), QPointF(x, BAR_HEIGHT + 7))
        for t in tick_times(span, w, self._start):
            x = min(self._x(t), w - 1)
            p.setPen(QPen(color, 1))
            p.drawLine(QPointF(x, BAR_HEIGHT + 3), QPointF(x, BAR_HEIGHT + 9))
            text = tick_label(t)
            size = metrics.horizontalAdvance(text)
            left = min(max(0.0, x - size / 2), w - size)
            p.drawText(QPointF(left, BAR_HEIGHT + 10 + metrics.ascent()), text)

    def _paint_marker(self, p: QPainter, t: float) -> None:
        w = self.width()
        x = min(max(1.0, self._x(t)), w - 1)
        line = 4 if self._marker_lit() else 2
        tick = QPolygonF([QPointF(x - TICK_WIDTH / 2, 0), QPointF(x + TICK_WIDTH / 2, 0),
                          QPointF(x + TICK_WIDTH / 2, TICK_HEIGHT / 2), QPointF(x, TICK_HEIGHT),
                          QPointF(x - TICK_WIDTH / 2, TICK_HEIGHT / 2)])
        # an outline first, to stand out on any frame
        for color, extra in ((QColor(0, 0, 0, 170), 2), (MARKER_COLOR, 0)):
            p.setPen(QPen(color, line + extra))
            p.drawLine(QPointF(x, 0), QPointF(x, BAR_HEIGHT + 8))
            p.setPen(QPen(color, extra) if extra else Qt.NoPen)
            p.setBrush(color)
            p.drawPolygon(tick)
        metrics = p.fontMetrics()
        text = tick_label(int(t))  # seconds passed, as under the video
        if self._end - self._start < 120:
            text += f".{int(t * 10) % 10}"
        width = metrics.horizontalAdvance(text) + 12
        box = QRectF(min(max(0.0, x - width / 2), max(0.0, w - width)), BAR_HEIGHT + 8,
                     width, metrics.height() + 2)
        p.setPen(Qt.NoPen)
        p.setBrush(MARKER_COLOR)
        p.drawRoundedRect(box, box.height() / 2, box.height() / 2)
        p.setPen(QColor("black"))
        p.drawText(box, Qt.AlignCenter, text)
