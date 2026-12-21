"""Review panel: timeline strip, cut rows, edge editing, reference marking."""
from __future__ import annotations

import math
import re

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..project import Cut, Project, Reference, confidence_level, new_id
from ..scan import variant_flag
from .player import PLAY_TEXT, STOP_TEXT
from .section import Section

MIN_GAP = 0.05
ADD_CUT_SECONDS = 60.0
DEFAULT_FPS = 24.0
STATUS_COLORS = {
    "proposed": QColor("#e0a800"),
    "approved": QColor("#2e9e4f"),
    "rejected": QColor("#c0392b"),
}

BAR_HEIGHT, RULER_HEIGHT = 28, 20
GRAB_PX = 6  # how close to a cut's end the mouse grabs that end
DRAG_THRESHOLD = 3  # px; less is an unsteady click, not a drag
TICK_MIN_PX = 60
MARKER_COLOR = QColor("lime")
SAME_TIME = 0.0005  # s; closer than the shown milliseconds
TICK_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600)

_TIME_RE = re.compile(r"^(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)$")


def edge_plan(cut: Cut, duration: float, lead: float = 5.0) -> list[tuple[float, float]]:
    spans = [(max(0, cut.start - lead), cut.start), (cut.end, min(duration, cut.end + lead))]
    return [s for s in spans if s[1] > s[0]]


def parse_time(s: str) -> float:
    m = _TIME_RE.match(s.strip())
    if m is None:
        raise ValueError(f"not a time: {s!r}")
    hours, minutes, seconds = m.group(1), int(m.group(2)), float(m.group(3))
    if seconds >= 60 or (hours is not None and minutes >= 60):
        raise ValueError(f"out of range: {s!r}")
    return (int(hours) * 3600 if hours is not None else 0) + minutes * 60 + seconds


def format_time(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    h, rem = divmod(ms, 3600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    if h:
        return f"{h}:{m:02d}:{s:02d}.{ms:03d}"
    return f"{m:02d}:{s:02d}.{ms:03d}"


PLAIN_CUT = "Plain cut"  # ask_new_cut's choice for a cut that is not a reference


def ask_kind(parent, default: tuple[str, str], title: str = "Mark as reference",
             plain: bool = False) -> tuple[str, str] | None:
    """Small dialog: OP/ED (or, with ``plain``, PLAIN_CUT) and a label. Returns
    (kind, label) or None if cancelled."""
    dlg = QDialog(parent)
    dlg.setWindowTitle(title)
    kind = QComboBox()
    kind.addItems(["OP", "ED"] + ([PLAIN_CUT] if plain else []))
    kind.setCurrentText(default[0])
    label = QLineEdit(default[1])
    state = {"edited": False}
    label.textEdited.connect(lambda _t: state.update(edited=True))

    def kind_changed(k):
        label.setEnabled(k != PLAIN_CUT)
        if not state["edited"] and k != PLAIN_CUT:
            n = default[1].rsplit(" ", 1)[-1]
            label.setText(f"{k} {n}")

    kind.currentTextChanged.connect(kind_changed)
    form = QFormLayout(dlg)
    form.addRow("Kind", kind)
    form.addRow("Label", label)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    form.addRow(buttons)
    if dlg.exec() != QDialog.Accepted:
        return None
    if kind.currentText() == PLAIN_CUT:
        return PLAIN_CUT, ""
    return kind.currentText(), label.text().strip() or default[1]


def ask_new_cut(parent, default: tuple[str, str]) -> tuple[str, str] | None:
    """What a cut added by hand is: (OP or ED, label) makes it a reference at once,
    (PLAIN_CUT, "") a plain cut. None if cancelled. Module-level so tests can patch it."""
    return ask_kind(parent, default, title="Add cut", plain=True)


def confirm_delete_reference(parent, label: str, proposed: int, decided: int) -> bool:
    """Ask before deleting a reference together with its own cut. Module-level so tests
    can monkeypatch it."""
    lines = [f'This cut is the reference "{label}". Deleting it deletes the reference, '
             "so a re-scan no longer looks for it."]
    if proposed:
        lines.append(f"{proposed} unreviewed proposal(s) from it in other episodes will be removed.")
    if decided:
        lines.append(f"{decided} approved, rejected or edited cut(s) from it are kept as "
                     "hand-added cuts.")
    lines.append("Delete it?")
    return QMessageBox.question(parent, "Delete reference?", "\n\n".join(lines)) == QMessageBox.Yes


class TimeEdit(QLineEdit):
    """Read-only time field; double-click to edit. Reports text through `submitted`."""

    submitted = Signal(str)
    clicked = Signal()

    def __init__(self, text: str):
        super().__init__(text)
        self._orig = text
        self.setReadOnly(True)
        self.setFocusPolicy(Qt.NoFocus)  # a read-only field must not take focus (or shortcuts)
        self.setFixedWidth(96)
        self.setFrame(False)
        self.editingFinished.connect(self._finished)

    def mousePressEvent(self, event) -> None:
        if self.isReadOnly():
            self.clicked.emit()
        super().mousePressEvent(event)

    def _end_edit(self) -> None:
        self.setReadOnly(True)
        self.setFrame(False)
        self.setFocusPolicy(Qt.NoFocus)

    def begin_edit(self) -> None:
        self.setFocusPolicy(Qt.StrongFocus)
        self.setReadOnly(False)
        self.setFrame(True)
        self.selectAll()

    def mouseDoubleClickEvent(self, event) -> None:
        self.begin_edit()
        self.setFocus()

    def show_time(self, text: str) -> None:
        self._orig = text
        self.setText(text)

    def mark_invalid(self, bad: bool) -> None:
        self.setStyleSheet("border: 2px solid red;" if bad else "")

    def _finished(self) -> None:
        if self.isReadOnly():
            return
        if self.text() == self._orig:
            self._end_edit()
            self.mark_invalid(False)
            return
        self.submitted.emit(self.text())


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
    """The episode as a bar with its cuts, and time marks below it.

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
        self.selected = -1
        self.marker: float | None = None  # where playback is, or starts
        # What a press grabbed: a part of the selected cut, "marker", or "click" (another cut)
        self._part: str | None = None
        self._press_x = 0.0
        self._dragging = False  # the press moved past DRAG_THRESHOLD

    def set_data(self, duration: float, cuts: list[Cut], selected: int) -> None:
        self.duration, self.cuts, self.selected = duration, cuts, selected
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

    # ---- painting ----
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        w = self.width()
        p.fillRect(0, 0, w, BAR_HEIGHT, QColor("#8a8a8a"))
        if self.duration <= 0:
            return
        for i, c in enumerate(self.cuts):
            x0, x1 = self._span_px(c)
            r = QRectF(x0, 0, max(2.0, x1 - x0), BAR_HEIGHT)
            p.fillRect(r, STATUS_COLORS.get(c.status, QColor("#e0a800")))
            if i == self.selected:
                p.setPen(QPen(QColor("black"), 2))
                p.drawRect(r.adjusted(1, 1, -1, -1))
        p.setPen(self.palette().color(self.foregroundRole()))
        metrics = p.fontMetrics()
        for t in tick_times(self.duration, w):
            x = min(t / self.duration * w, w - 1)
            p.drawLine(QPointF(x, BAR_HEIGHT), QPointF(x, BAR_HEIGHT + 4))
            text = tick_label(t)
            size = metrics.horizontalAdvance(text)
            left = min(max(0.0, x - size / 2), w - size)
            p.drawText(QPointF(left, BAR_HEIGHT + 4 + metrics.ascent()), text)
        if self.marker is not None:
            x = min(max(1.0, self.marker / self.duration * w), w - 1)
            p.setPen(QPen(QColor("black"), 4))  # an outline, to stand out on any cut colour
            p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
            p.setPen(QPen(MARKER_COLOR, 2))
            p.drawLine(QPointF(x, 0), QPointF(x, self.height()))
            p.setBrush(MARKER_COLOR)
            p.setPen(QPen(QColor("black"), 1))
            p.drawPolygon(QPolygonF([QPointF(x - 6, 0), QPointF(x + 6, 0), QPointF(x, 8)]))
        p.end()


class CutPanel(QWidget):
    changed = Signal()

    def __init__(self, player, parent=None):
        super().__init__(parent)
        self.player = player
        self.project: Project | None = None
        self.file = ""
        self.duration = 0.0
        self.fps: float | None = None
        self.selected = -1
        self.edge = "start"
        self._edits: dict[tuple[int, str], TimeEdit] = {}
        self._play_buttons: list[QPushButton] = []
        self._save_buttons: list[QPushButton] = []
        self._reset_buttons: list[QPushButton] = []
        self._resume = False  # the marker was moved while playing: go on from there
        self._playing_id: str | None = None  # the cut being played from this panel
        self._drag: tuple[Cut, float, float] | None = None  # dragged cut, times at the press
        player.playing_changed.connect(self._on_playing_changed)
        player.position_changed.connect(self._on_position_changed)

        self.add_button = QPushButton("+ Add cut")
        self.ref_button = QPushButton("Mark as reference")
        self.add_button.clicked.connect(self.add_cut)
        self.ref_button.clicked.connect(self.mark_reference)
        self.timeline = Timeline()
        self.timeline.cut_clicked.connect(self.select)
        self.timeline.dragged.connect(self._on_dragged)
        self.timeline.drag_finished.connect(self._end_drag)
        self.timeline.marker_moved.connect(self._on_marker_moved)
        self.timeline.marker_released.connect(self._on_marker_released)
        self.message = QLabel("")
        self.rows_host = QWidget()
        self.rows_layout = QVBoxLayout(self.rows_host)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.rows_host)

        top = QHBoxLayout()
        top.addWidget(self.add_button)
        top.addWidget(self.ref_button)
        top.addStretch(1)
        cuts = QWidget()
        cuts_col = QVBoxLayout(cuts)
        cuts_col.setContentsMargins(0, 0, 0, 0)
        cuts_col.addLayout(top)
        cuts_col.addWidget(self.message)
        cuts_col.addWidget(scroll, 1)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.addWidget(Section("Timeline", self.timeline))
        col.addWidget(Section("Cuts", cuts), 1)
        self._update_enabled()

    # ---- model access ----
    def _cuts(self) -> list[Cut]:
        if self.project is None or self.file not in self.project.episodes:
            return []
        return self.project.episodes[self.file].cuts

    def _current(self) -> Cut | None:
        cuts = self._cuts()
        return cuts[self.selected] if 0 <= self.selected < len(cuts) else None

    def set_episode(self, project: Project, file: str, duration: float, fps: float | None) -> None:
        self._end_drag()
        self.project, self.file, self.duration, self.fps = project, file, duration, fps
        self.edge = "start"
        self.selected = -1
        self.timeline.set_marker(self.player.position())
        self.message.setText("" if self._cuts() else "No cuts in this episode.")
        if self._cuts():
            self.selected = 0
        self._refresh()

    def clear(self, message: str = "") -> None:
        self._end_drag()
        self.project, self.file, self.duration, self.fps = None, "", 0.0, None
        self.selected = -1
        self.edge = "start"
        self.timeline.set_marker(None)
        self.message.setText(message)
        self._refresh()

    def _mutated(self) -> None:
        self._refresh()
        self.changed.emit()

    # ---- selection ----
    def select(self, index: int) -> None:
        if not 0 <= index < len(self._cuts()):
            return
        self.selected = index
        self._refresh()

    def select_relative(self, step: int) -> None:
        n = len(self._cuts())
        if n == 0:
            return
        self.select(min(n - 1, max(0, self.selected + step if self.selected >= 0 else 0)))

    def toggle_edge(self) -> None:
        self.edge = "end" if self.edge == "start" else "start"
        self._refresh()

    # ---- editing ----
    def _own_reference(self, c: Cut) -> Reference | None:
        """The reference whose own span ``c`` is (its cut in the reference episode)."""
        if self.project is None or not c.reference_id:
            return None
        return next((r for r in self.project.references
                     if r.id == c.reference_id and r.episode == self.file), None)

    def _edited(self, c: Cut) -> None:
        """Record a time edit. An edited proposal survives a re-scan (``Cut.edited``), and
        editing a reference's own cut moves the reference with it."""
        c.edited = True
        if c.revert is not None and (abs(c.start - c.revert[0]) < SAME_TIME
                                     and abs(c.end - c.revert[1]) < SAME_TIME):
            c.start, c.end, c.edited = c.revert  # changed back by hand
            c.revert = None
        self._sync_reference(c)

    def _remember(self, c: Cut) -> None:
        """Call before changing a cut's times: Reset goes back to the first ones remembered."""
        if c.revert is None:
            c.revert = [c.start, c.end, c.edited]

    def save_times(self, index: int) -> None:
        """Keep the changed times: Reset now goes back to these."""
        cuts = self._cuts()
        if 0 <= index < len(cuts) and cuts[index].revert is not None:
            cuts[index].revert = None
            self._mutated()

    def reset_times(self, index: int) -> None:
        """Undo every time change since the last save (or since the scan)."""
        cuts = self._cuts()
        if 0 <= index < len(cuts) and cuts[index].revert is not None:
            c = cuts[index]
            c.start, c.end, c.edited = c.revert
            c.revert = None
            self._sync_reference(c)
            self._mutated()

    def _sync_reference(self, c: Cut) -> None:
        ref = self._own_reference(c)
        if ref is not None:
            ref.start, ref.end = c.start, c.end

    def _apply_edge(self, value: float) -> bool:
        c = self._current()
        if c is None:
            return False
        self._remember(c)
        if self.edge == "start":
            c.start = min(max(0.0, value), c.end - MIN_GAP)
        else:
            c.end = max(min(self.duration, value), c.start + MIN_GAP)
        self._edited(c)
        return True

    def _on_dragged(self, part: str, delta: float) -> None:
        """Apply a drag on the time bar. Only the time fields and the bar are updated: the
        rows are rebuilt, and the change reported, once the drag ends."""
        if self._drag is None:
            c = self._current()
            if c is None:
                return
            self._drag = (c, c.start, c.end)
            if part != "move":
                self.edge = part
        c, start, end = self._drag
        self._remember(c)
        if part == "start":
            c.start = min(max(0.0, start + delta), end - MIN_GAP)
        elif part == "end":
            c.end = max(min(self.duration, end + delta), start + MIN_GAP)
        else:
            delta = min(max(delta, -start), max(0.0, self.duration - end))
            c.start, c.end = start + delta, end + delta
        self._edited(c)
        for edge, value in (("start", c.start), ("end", c.end)):
            self._edits[(self.selected, edge)].show_time(format_time(value))
        self._update_edit_buttons()
        self.timeline.update()
        self.player.seek(self._shown(c.end if part == "end" else c.start))

    def _shown(self, t: float) -> float:
        """``t``, but never past the last frame: there is no picture at the very end."""
        return max(0.0, min(t, self.duration - self.frame_step()))

    def _on_position_changed(self, t: float) -> None:
        if self.project is not None:
            self.timeline.set_marker(t)

    def _on_marker_moved(self, t: float) -> None:
        self._resume = self._resume or self.player.is_playing()
        self.player.seek(self._shown(t))

    def _on_marker_released(self) -> None:
        if self._resume:
            self._resume = False
            self.player.play_from(self.player.position())

    def _end_drag(self) -> None:
        self.timeline.cancel_drag()
        self._resume = False
        if self._drag is not None:
            self._drag = None
            self._mutated()

    def nudge(self, delta: float) -> None:
        c = self._current()
        if c is None:
            return
        if self._apply_edge((c.start if self.edge == "start" else c.end) + delta):
            self._mutated()

    def frame_step(self) -> float:
        return 1.0 / (self.fps if self.fps else DEFAULT_FPS)

    def set_in(self) -> None:
        self._set_edge_from_player("start")

    def set_out(self) -> None:
        self._set_edge_from_player("end")

    def _set_edge_from_player(self, edge: str) -> None:
        if self._current() is None:
            return
        self.edge = edge
        if self._apply_edge(self.player.position()):
            self._mutated()

    def _set_status(self, status: str) -> None:
        c = self._current()
        if c is not None:
            c.status = status
            self._mutated()

    def approve(self) -> None:
        self._set_status("approved")

    def reject(self) -> None:
        self._set_status("rejected")

    def add_cut(self) -> None:
        if self.project is None or self.file not in self.project.episodes:
            return
        start = min(max(0.0, self.player.position()), max(0.0, self.duration - MIN_GAP))
        end = min(self.duration, start + ADD_CUT_SECONDS)
        if end - start < MIN_GAP:
            return
        answer = ask_new_cut(self, self._default_kind(start))
        if answer is None:
            return
        cuts = self._cuts()
        c = Cut(new_id(), start, end, "proposed", None, None)
        cuts.append(c)
        if answer[0] != PLAIN_CUT:  # an OP/ED added by hand is the reference for the others
            self._new_reference(c, *answer)
        self.selected = len(cuts) - 1
        self._mutated()

    def _default_kind(self, start: float) -> tuple[str, str]:
        """Suggested (kind, label): OP in the first half of the file, ED in the second,
        numbered after the references of that kind."""
        assert self.project is not None
        kind = "OP" if start < self.duration / 2 else "ED"
        n = sum(1 for r in self.project.references if r.kind == kind) + 1
        return kind, f"{kind} {n}"

    def _new_reference(self, c: Cut, kind: str, label: str) -> Reference:
        """A confirmed reference whose own span is ``c``."""
        assert self.project is not None
        ref = Reference(new_id(), kind, label, self.file, c.start, c.end, True)
        self.project.references.append(ref)
        c.reference_id = ref.id
        return ref

    def delete(self, index: int) -> None:
        cuts = self._cuts()
        if not 0 <= index < len(cuts):
            return
        ref = self._own_reference(cuts[index])
        if ref is not None and not self._delete_reference(ref, cuts[index]):
            return
        del cuts[index]
        if not cuts:
            self.selected = -1
        elif self.selected == index:
            self.selected = min(index, len(cuts) - 1)
        elif self.selected > index:
            self.selected -= 1
        self._mutated()

    def _delete_reference(self, ref: Reference, own: Cut) -> bool:
        """Delete ``ref`` (after asking): its unreviewed, unedited proposals elsewhere go;
        approved, rejected and edited cuts stay as hand-added cuts. Its scan flags go too.
        Returns False if the user cancelled."""
        assert self.project is not None
        others = [c for st in self.project.episodes.values() for c in st.cuts
                  if c.reference_id == ref.id and c is not own]
        dropped = [c for c in others if c.status == "proposed" and not c.edited]
        if not confirm_delete_reference(self, ref.label, len(dropped), len(others) - len(dropped)):
            return False
        gone = {id(c) for c in dropped}
        stale_flags = {f"No {ref.label} found", f"{ref.label} match weak",
                       variant_flag(ref.label)}
        for st in self.project.episodes.values():
            st.cuts[:] = [c for c in st.cuts if id(c) not in gone]
            for c in st.cuts:
                if c.reference_id == ref.id and c is not own:
                    c.reference_id = None
            st.flags = [f for f in st.flags if f not in stale_flags]
        self.project.references.remove(ref)
        return True

    def play_edge(self) -> None:
        c = self._current()
        if c is None:
            return
        self._play(c, edge_plan(c, self.duration))

    def play_cut(self, index: int) -> None:
        """Select a cut and play all of it, from its start to its end."""
        cuts = self._cuts()
        if not 0 <= index < len(cuts):
            return
        self.select(index)
        c = cuts[index]
        self._play(c, [(c.start, min(c.end, self.duration))])

    def toggle_play(self, index: int) -> None:
        """The row button: stop if this cut is playing, else play it."""
        cuts = self._cuts()
        if 0 <= index < len(cuts) and cuts[index].id == self._playing_id:
            self.player.stop()
        else:
            self.play_cut(index)

    def _play(self, c: Cut, spans: list[tuple[float, float]]) -> None:
        if not spans:
            return
        self.player.play_spans(spans)
        self._playing_id = c.id if self.player.is_playing() else None
        self._update_play_buttons()

    def _on_playing_changed(self, on: bool) -> None:
        if not on:
            self._playing_id = None
            self._update_play_buttons()

    def _update_play_buttons(self) -> None:
        """In place: rebuilding the rows would drop a time being typed."""
        for c, b in zip(self._cuts(), self._play_buttons):
            b.setText(STOP_TEXT if c.id == self._playing_id else PLAY_TEXT)

    def _update_edit_buttons(self) -> None:
        for c, save, reset in zip(self._cuts(), self._save_buttons, self._reset_buttons):
            save.setEnabled(c.revert is not None)
            reset.setEnabled(c.revert is not None)

    def mark_reference(self) -> None:
        c = self._current()
        if c is None or self.project is None:
            return
        refs = self.project.references
        existing = next((r for r in refs if r.id == c.reference_id), None) if c.reference_id else None
        default = (existing.kind, existing.label) if existing is not None else self._default_kind(c.start)
        answer = ask_kind(self, default)
        if answer is None:
            return
        kind, label = answer
        if existing is not None:  # re-marking updates the reference, never duplicates it
            existing.kind, existing.label = kind, label
            existing.episode, existing.start, existing.end = self.file, c.start, c.end
            existing.confirmed = True
        else:
            self._new_reference(c, kind, label)
        self._mutated()

    def edit_time(self, index: int, edge: str, text: str) -> bool:
        """Apply typed time; returns False (and flags the field red) on bad input.

        A start typed past the end (or an end before the start) moves the whole cut,
        keeping its length within the file, so the edges can be typed in either order."""
        cuts = self._cuts()
        ok = False
        if 0 <= index < len(cuts):
            c = cuts[index]
            try:
                t = parse_time(text)
                if edge == "start":
                    ok = 0.0 <= t <= self.duration - MIN_GAP
                else:
                    ok = MIN_GAP <= t <= self.duration
            except ValueError:
                ok = False
            if ok:
                self._remember(c)
                length = c.end - c.start
                if edge == "start":
                    if t > c.end - MIN_GAP:
                        c.end = min(self.duration, t + length)
                    c.start = t
                else:
                    if t < c.start + MIN_GAP:
                        c.start = max(0.0, t - length)
                    c.end = t
                self._edited(c)
                self.selected, self.edge = index, edge
                self._mutated()
                return True
        w = self._edits.get((index, edge))
        if w is not None:
            w.mark_invalid(True)
        return False

    def time_edit_widget(self, index: int, edge: str) -> TimeEdit:
        return self._edits[(index, edge)]

    # ---- view ----
    def _update_enabled(self) -> None:
        self.add_button.setEnabled(self.project is not None)
        self.ref_button.setEnabled(self._current() is not None)

    def row_texts(self) -> list[str]:
        out = []
        for i in range(self.rows_layout.count() - 1):
            w = self.rows_layout.itemAt(i).widget()
            parts = []
            for ch in w.findChildren(QWidget):
                if isinstance(ch, (QLabel, QLineEdit)) and ch.text():
                    parts.append(ch.text())
            out.append(" ".join(parts))
        return out

    def _refresh(self) -> None:
        while self.rows_layout.count() > 1:
            item = self.rows_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().hide()
                item.widget().deleteLater()
        self._edits = {}
        self._play_buttons, self._save_buttons, self._reset_buttons = [], [], []
        cuts = self._cuts()
        refs = {r.id: r for r in (self.project.references if self.project else [])}
        for i, c in enumerate(cuts):
            self.rows_layout.insertWidget(i, self._make_row(i, c, refs))
        self._update_play_buttons()
        self._update_edit_buttons()
        self.timeline.set_data(self.duration, cuts, self.selected)
        self._update_enabled()

    def _make_row(self, i: int, c: Cut, refs: dict[str, Reference]) -> QWidget:
        row = QFrame()
        row.setFrameShape(QFrame.StyledPanel)
        if i == self.selected:
            row.setStyleSheet("QFrame { background: palette(midlight); }")
        lay = QHBoxLayout(row)
        ref = refs.get(c.reference_id) if c.reference_id else None
        lay.addWidget(QLabel(f"{ref.label if ref else f'Cut {i + 1}'} [{c.status}]"), 1)
        for edge, value in (("start", c.start), ("end", c.end)):
            te = TimeEdit(format_time(value))
            if i == self.selected and edge == self.edge:
                te.setStyleSheet("QLineEdit { border: 2px solid #2a6df4; }")
            te.submitted.connect(lambda text, i=i, edge=edge: self.edit_time(i, edge, text))
            te.clicked.connect(lambda i=i: self._click_row(i))
            self._edits[(i, edge)] = te
            lay.addWidget(te)
            if edge == "start":
                lay.addWidget(QLabel("–"))
        lay.addWidget(QLabel(confidence_level(c.confidence)))
        for text, fn in (
            (PLAY_TEXT, lambda i=i: self.toggle_play(i)),
            ("Save", lambda i=i: self.save_times(i)),
            ("Reset", lambda i=i: self.reset_times(i)),
            ("Approve", lambda i=i: self._row_action(i, "approved")),
            ("Reject", lambda i=i: self._row_action(i, "rejected")),
            ("Delete", lambda i=i: self.delete(i)),
        ):
            b = QPushButton(text)
            # clicked passes `checked`, which would otherwise replace the row index
            b.clicked.connect(lambda _checked=False, fn=fn: fn())
            lay.addWidget(b)
            metrics = b.fontMetrics()  # narrower than the default, so the row fits
            b.setFixedWidth(20 + max(metrics.horizontalAdvance(t) for t in (
                (PLAY_TEXT, STOP_TEXT) if text == PLAY_TEXT else (text,))))
            buttons = {PLAY_TEXT: self._play_buttons, "Save": self._save_buttons,
                       "Reset": self._reset_buttons}.get(text)
            if buttons is not None:
                buttons.append(b)
            if text == "Save":
                b.setToolTip("Keep the changed times; Reset then goes back to these")
            elif text == "Reset":
                b.setToolTip("Go back to the times before your changes")
        row.mousePressEvent = lambda _e, i=i: self.select(i)
        return row

    def _click_row(self, i: int) -> None:
        if i != self.selected:
            self.select(i)

    def _row_action(self, i: int, status: str) -> None:
        cuts = self._cuts()
        if 0 <= i < len(cuts):
            self.selected = i
            cuts[i].status = status
            self._mutated()
