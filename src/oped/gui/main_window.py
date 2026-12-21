"""Main window: folder open, episode list, banner, autosave."""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Callable, Sequence

import platformdirs

from PySide6.QtCore import QSettings, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QApplication,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..discovery import VIDEO_EXTS, Season, discover
from ..export import (Clip, EpisodeResult, OutputFolderError, clip_file, existing_outputs, export_clip,
                      export_episode, export_season, op_ed_clips, output_folder, work_estimate)
from ..fingerprint import default_cache_dir
from ..media import Tools, ToolsMissing, find_tools, probe, run
from ..progress import Progress, time_left_text
from ..project import (EpisodeState, Project, Reference, confidence_level, load_project,
                       local_path, project_path, save_project)
from ..scan import make_feature_source, reference_candidates, scan
from .cut_panel import CutPanel, format_time
from .episode_list import EpisodeList, StatusList
from .player import PLAY_TEXT, STOP_TEXT, Player
from .section import Section
from .thumb_loader import ThumbLoader
from .timeline_bar import tick_label
from .workers import Cancelled, Worker

AUTOSAVE_MS = 500
TOOL_CHECK_TIMEOUT = 5.0
NO_CANDIDATES_MESSAGE = ("No repeating opening/ending found — mark one by hand: select an "
                         "episode, Ctrl+N and choose OP or ED, then Scan.")
OVERWRITE_LIST_MAX = 10
PROGRESS_STEPS = 1000  # of the progress bar
# Shortcuts that only navigate or play; everything else edits cuts and is blocked while busy.
_SAFE_WHILE_BUSY = {"Space", "Esc", "Tab", "Up", "Down", "PageUp", "PageDown"}
FALLBACK_CHOICES = (
    ("reencode", "Exact re-encode (slow)"),
    ("keyframe", "Fast keyframe cut (may keep ~2 s)"),
    ("skip", "Skip"),
)


# ---------------------------------------------------------------- dialogs
# Module-level so tests can monkeypatch them on ``main_window``.

@dataclasses.dataclass
class CandidateRow:
    ref: Reference
    support: int
    check: QCheckBox
    label: QLineEdit
    play: QPushButton
    default_label: str

    def text(self) -> str:
        return (f"{self.ref.kind}  {self.ref.episode}  "
                f"{format_time(self.ref.start)}–{format_time(self.ref.end)}  "
                f"found in {self.support} episodes")


class CandidatesDialog(QDialog):
    """Lists reference candidates; the checked ones become confirmed references.

    ``stop`` stops a preview and returns whether one was playing. The dialog is modal, so
    the player's own Stop button cannot be reached while it is open. ``playing_changed`` is
    the player's signal; it turns a row's Stop back into Play when playback ends."""

    def __init__(self, parent, candidates: list[tuple[Reference, int]],
                 play: Callable[[Reference], None], stop: Callable[[], bool], playing_changed):
        super().__init__(parent)
        self._play, self._stop = play, stop
        self._playing: CandidateRow | None = None
        playing_changed.connect(self._on_playing_changed)
        self.setWindowTitle("Confirm opening/ending")
        col = QVBoxLayout(self)
        col.addWidget(QLabel("These pieces repeat across episodes. Tick the ones to cut "
                             "everywhere; Play previews one."))
        grid = QGridLayout()
        for c, h in enumerate(("Use", "Kind", "Episode", "Span", "Support", "Label", "")):
            grid.addWidget(QLabel(f"<b>{h}</b>"), 0, c)
        counts: dict[str, int] = {}
        self.rows: list[CandidateRow] = []
        for i, (ref, support) in enumerate(candidates, start=1):
            counts[ref.kind] = counts.get(ref.kind, 0) + 1
            default = f"{ref.kind} {counts[ref.kind]}"
            check = QCheckBox()
            check.setChecked(True)
            label = QLineEdit(default)
            play_button = QPushButton(PLAY_TEXT)
            row = CandidateRow(ref, support, check, label, play_button, default)
            play_button.clicked.connect(lambda _checked=False, r=row: self._toggle_play(r))
            self.rows.append(row)
            for c, wdg in enumerate((check, QLabel(ref.kind), QLabel(ref.episode),
                                     QLabel(f"{format_time(ref.start)}–{format_time(ref.end)}"),
                                     QLabel(f"{support} episodes"), label, play_button)):
                grid.addWidget(wdg, i, c)
        col.addLayout(grid)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Scan")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.stop_button = QPushButton("■ Stop")
        self.stop_button.setAutoDefault(False)
        self.stop_button.clicked.connect(lambda: self._stop())
        bottom = QHBoxLayout()
        bottom.addWidget(self.stop_button)
        bottom.addWidget(buttons, 1)
        col.addLayout(bottom)

    def _toggle_play(self, row: CandidateRow) -> None:
        if row is self._playing:
            self._stop()
            return
        self._play(row.ref)
        self._show_playing(row)

    def _on_playing_changed(self, on: bool) -> None:
        if not on:
            self._show_playing(None)

    def _show_playing(self, playing: CandidateRow | None) -> None:
        self._playing = playing
        for row in self.rows:
            row.play.setText(STOP_TEXT if row is playing else PLAY_TEXT)

    def keyPressEvent(self, event) -> None:
        """Escape first stops a playing preview; only a new press with nothing playing
        cancels (a key held down repeats)."""
        if event.key() == Qt.Key_Escape and (event.isAutoRepeat() or self._stop()):
            event.accept()
            return
        super().keyPressEvent(event)

    def chosen(self) -> list[Reference]:
        """Copies of the checked candidates, confirmed and labelled (inputs untouched)."""
        return [dataclasses.replace(r.ref, label=r.label.text().strip() or r.default_label,
                                    confirmed=True)
                for r in self.rows if r.check.isChecked()]


def confirm_candidates(parent, candidates: list[tuple[Reference, int]],
                       play: Callable[[Reference], None],
                       stop: Callable[[], bool], playing_changed) -> list[Reference] | None:
    """The confirmed references, or None if the user cancelled."""
    dlg = CandidatesDialog(parent, candidates, play, stop, playing_changed)
    return dlg.chosen() if dlg.exec() == QDialog.Accepted else None


class EpisodePickDialog(QDialog):
    def __init__(self, parent, names: list[str], clips: Sequence[Clip] = ()):
        super().__init__(parent)
        self.setWindowTitle("Export")
        self.resize(620, 480)  # room for long file names
        self._clips = list(clips)
        col = QVBoxLayout(self)
        col.addWidget(QLabel("Episodes to export:"))
        self.list = self._checklist(names)
        self.clip_list = self._checklist([
            f"{c.label}  ({tick_label(c.start)} – {tick_label(c.end)} of {c.video})" for c in clips])
        self.clip_list.setMaximumHeight(110)
        self.clip_list.setVisible(bool(clips))
        self.clip_label = QLabel(
            "Openings and endings to save as their own videos:" if clips else
            "To also save an opening or ending as its own video, approve its cut first.")
        self.select_all_button = QPushButton("Select all")
        self.deselect_all_button = QPushButton("Deselect all")
        self.select_all_button.clicked.connect(lambda: self._check_all(Qt.Checked))
        self.deselect_all_button.clicked.connect(lambda: self._check_all(Qt.Unchecked))
        row = QHBoxLayout()
        for b in (self.select_all_button, self.deselect_all_button):
            b.setAutoDefault(False)  # Enter exports
            row.addWidget(b)
        row.addStretch(1)
        col.addLayout(row)
        col.addWidget(self.list, 1)
        col.addWidget(self.clip_label)
        col.addWidget(self.clip_list)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.export_button = buttons.button(QDialogButtonBox.Ok)
        self.export_button.setText("Export")
        for w in (self.list, self.clip_list):
            w.itemChanged.connect(lambda _item: self.export_button.setEnabled(
                bool(self.selected() or self.selected_clips())))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        col.addWidget(buttons)

    @staticmethod
    def _checklist(texts: list[str]) -> QListWidget:
        w = QListWidget()
        for text in texts:
            item = QListWidgetItem(text)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked)
            w.addItem(item)
        return w

    @staticmethod
    def _checked(w: QListWidget) -> list[int]:
        return [i for i in range(w.count()) if w.item(i).checkState() == Qt.Checked]

    def _check_all(self, state: Qt.CheckState) -> None:
        for w in (self.list, self.clip_list):
            for i in range(w.count()):
                w.item(i).setCheckState(state)

    def selected(self) -> list[str]:
        return [self.list.item(i).text() for i in self._checked(self.list)]

    def selected_clips(self) -> list[Clip]:
        return [self._clips[i] for i in self._checked(self.clip_list)]


def confirm_export(parent, names: list[str],
                   clips: list[Clip]) -> tuple[list[str], list[Clip]] | None:
    """The episodes and OP/ED videos to export, or None if the user cancelled."""
    dlg = EpisodePickDialog(parent, names, clips)
    return (dlg.selected(), dlg.selected_clips()) if dlg.exec() == QDialog.Accepted else None


def _cuts_word(n: int) -> str:
    return f"{n} cut" if n == 1 else f"{n} cuts"


def confirm_unreviewed(parent, n: int) -> bool:
    return QMessageBox.question(
        parent, "Cuts not reviewed",
        f"{_cuts_word(n)} not reviewed. Only approved cuts are applied, so these will not "
        "be cut. Export anyway?",
    ) == QMessageBox.Yes


def confirm_overwrite(parent, names: list[str]) -> bool:
    shown = names[:OVERWRITE_LIST_MAX]
    more = len(names) - len(shown)
    listing = "\n".join(shown) + (f"\n… and {more} more" if more else "")
    return QMessageBox.question(
        parent, "Overwrite exported files?",
        f"These files already exist in the output folder and will be replaced:\n\n{listing}",
    ) == QMessageBox.Yes


def ask_fallback(parent, file: str, msg: str) -> str:
    """'reencode', 'keyframe' or 'skip' for an episode whose smart cut failed."""
    box = QMessageBox(parent)
    box.setWindowTitle("Smart cut failed")
    box.setText(f"Smart cut failed for {file}:\n{msg}\n\nHow should it be cut?")
    buttons = {box.addButton(text, QMessageBox.AcceptRole): key for key, text in FALLBACK_CHOICES}
    skip = next(b for b, k in buttons.items() if k == "skip")
    box.setEscapeButton(skip)
    box.exec()
    return buttons.get(box.clickedButton(), "skip")


def confirm_quit_while_busy(parent, task: str) -> bool:
    """True to quit anyway while background work runs, False to keep the window open."""
    box = QMessageBox(parent)
    box.setWindowTitle("Work in progress")
    box.setText(f"{task} is still running.\n\nQuitting stops it after the current step; "
                "files being written are discarded and unfinished results are lost.")
    wait = box.addButton("Wait", QMessageBox.RejectRole)
    quit_ = box.addButton("Quit anyway", QMessageBox.DestructiveRole)
    box.setDefaultButton(wait)
    box.setEscapeButton(wait)
    box.exec()
    return box.clickedButton() is quit_


def open_url(path: Path) -> None:
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def _until_done(progress):
    """``progress`` for an export, except that a file that is done does not stop the work: a
    cancel then waits for the next one to begin, so the result of this one is not lost."""
    def report(name: str, frac: float) -> None:
        try:
            progress(name, frac)
        except Cancelled:
            if frac < 1:
                raise
    return report


def summarize(results: list[EpisodeResult], skipped: set[str], cancelled: Sequence[str] = ()) -> str:
    """``cancelled``: the files that were not exported because the user cancelled."""
    trimmed = [r for r in results if r.status == "trimmed" and not r.clip]
    clips = [r for r in results if r.status == "trimmed" and r.clip]
    copied = [r for r in results if r.status == "copied"]
    failed = [r for r in results if r.status not in ("trimmed", "copied") and r.file not in skipped]
    skip = [r.file for r in results if r.file in skipped]
    lines = [f"Export {'cancelled' if cancelled else 'finished'}: {len(trimmed)} trimmed, {len(copied)} copied unchanged, "
             f"{len(failed)} failed, {len(skip)} skipped."]
    if clips:
        lines += ["", f"Saved {len(clips)} OP/ED video{'s' if len(clips) != 1 else ''}:"]
        lines += [f"  {r.file}" for r in clips]
    if failed:
        lines += ["", "Failed:"] + [f"  {r.file}: {r.message or r.status}" for r in failed]
    if skip:
        lines += ["", "Skipped:"] + [f"  {f}" for f in skip]
    if cancelled:
        lines += ["", "Not exported:"] + [f"  {f}" for f in cancelled]
    return "\n".join(lines)


def _settings() -> QSettings:
    """The app's settings: an INI file in the per-user config location.

    Always IniFormat. ``QSettings("oped", "oped")`` would be NativeFormat (the registry
    on Windows, a plist on macOS), which ``QSettings.setPath`` cannot redirect, so tests
    could not keep it out of the user's real settings.
    """
    return QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, "oped", "oped")


def _tool_works(path: str) -> bool:
    """True if `path` exists and answers `-version`."""
    try:
        if not Path(path).is_file():
            return False
        run([path, "-version"], timeout=TOOL_CHECK_TIMEOUT)
        return True
    except Exception:
        return False


class MainWindow(QMainWindow):
    episode_selected = Signal(str)
    project_changed = Signal()

    def __init__(self, player=None):
        super().__init__()
        self.setWindowTitle("OpEd")
        self.tools: Tools | None = None
        self.season: Season | None = None  # the open episodes: the folder's, or the chosen files
        self._folder_season: Season | None = None  # every episode in the folder
        self._files: list[str] | None = None  # the chosen file names, None for a whole folder
        self.project: Project | None = None
        self._tools_error = ""
        self._tools_refusal = ""
        self._notices: list[str] = []
        self._episode_notice = ""
        self._task_notice = ""
        self._busy = ""  # non-empty while a background scan/export owns the project
        self._failure_prefix = ""
        self._worker: Worker | None = None
        self._feats = None
        self._export_ctx: dict = {}
        self._scan_files: list[str] | None = None  # what the running scan covers, None for all
        self._scan_run: tuple[Project, list[str], int] | None = None  # its project, done, total
        self._save_failed = False  # the last save failed: the project has unsaved changes
        self._closed = False  # set once the window closed; late worker signals are ignored
        self._cancel = threading.Event()  # of the running worker
        self.summary_dialog: QMessageBox | None = None
        self.open_output_button: QPushButton | None = None

        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(AUTOSAVE_MS)
        self._save_timer.timeout.connect(self._autosave)

        # Banner area
        self.banner = QLabel()
        self.banner.setWordWrap(True)
        self.banner.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.choose_ffmpeg_button = QPushButton("Choose ffmpeg…")
        self.choose_ffmpeg_button.clicked.connect(self.choose_ffmpeg)
        self.banner_frame = QWidget()
        row = QHBoxLayout(self.banner_frame)
        row.setContentsMargins(6, 4, 6, 4)
        row.addWidget(self.banner, 1)
        row.addWidget(self.choose_ffmpeg_button)
        self.banner_frame.setStyleSheet("background: #fff3cd; color: #533f03;")
        self.banner_frame.hide()

        # Scan and export progress, at the bottom
        self._progress: Progress | None = None
        self.progress_label = QLabel()
        self.progress_label.setTextFormat(Qt.PlainText)
        self.progress_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)  # long names
        self.time_left_label = QLabel()
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, PROGRESS_STEPS)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setToolTip("Stop. Episodes that are already done are kept.")
        self.cancel_button.setFocusPolicy(Qt.NoFocus)  # Space plays the video
        self.cancel_button.clicked.connect(self.cancel_work)
        self.progress_frame = QWidget()
        grid = QGridLayout(self.progress_frame)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.addWidget(self.progress_label, 0, 0)
        grid.addWidget(self.time_left_label, 0, 1)
        grid.addWidget(self.progress_bar, 1, 0, 1, 2)
        grid.addWidget(self.cancel_button, 0, 2, 2, 1)
        grid.setColumnStretch(0, 1)
        self.progress_frame.hide()
        self._time_left_timer = QTimer(self)
        self._time_left_timer.setInterval(1000)
        self._time_left_timer.timeout.connect(self._show_time_left)

        # Body
        self.episode_list = EpisodeList()
        self.episode_list.currentItemChanged.connect(self._on_current_changed)
        self.episode_selected.connect(self._on_episode_selected)
        self.status_list = StatusList()
        self.status_list.episode_clicked.connect(self._select_episode)
        self.player = player if player is not None else Player()
        if hasattr(self.player, "error_occurred"):
            self.player.error_occurred.connect(self._on_player_error)
        self.cut_panel = CutPanel(player=self.player)
        self.cut_panel.changed.connect(self._on_cuts_changed)
        self.cut_panel.fill_requested.connect(self.fill_gap)
        self.thumbs = ThumbLoader(self)
        self.thumbs.frame_ready.connect(self.cut_panel.timeline.add_frame)
        self.cut_panel.timeline.frames_wanted.connect(self.thumbs.load_more)
        right = QWidget()
        right_col = QVBoxLayout(right)
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(12)
        if isinstance(self.player, QWidget):
            right_col.addWidget(Section("Video", self.player), 2)
        right_col.addWidget(self.cut_panel, 3)
        left = QSplitter(Qt.Vertical)
        left.setHandleWidth(12)
        left.addWidget(Section("Episodes", self.episode_list))
        left.addWidget(Section("Status", self.status_list))
        left.setSizes([300, 300])
        split = QSplitter()
        split.setHandleWidth(12)
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(1, 1)

        central = QWidget()
        col = QVBoxLayout(central)
        col.setContentsMargins(12, 8, 12, 8)
        col.setSpacing(8)
        col.addWidget(self.banner_frame)
        col.addWidget(split, 1)
        col.addWidget(self.progress_frame)
        self.setCentralWidget(central)

        # Toolbar
        bar = self.toolbar = QToolBar("Main")
        bar.setMovable(False)
        bar.setStyleSheet("QToolBar { padding: 6px 8px; spacing: 6px; }")
        self.addToolBar(bar)
        self.action_open = QAction("Folder…", self)
        self.action_open_files = QAction("Files…", self)
        self.action_open_files.setToolTip("Open some of a folder's episodes instead of all")
        self.action_clear = QAction("Clear folder", self)
        self.action_clear.setToolTip("Close this folder. Your cuts stay saved with it.")
        self.action_scan = QAction("Scan all", self)
        self.action_scan.setToolTip("Look for the opening/ending in every episode listed")
        self.action_scan_selected = QAction("Scan selected", self)
        self.action_scan_selected.setToolTip("Look for it only in the selected episode")
        self.action_approve = QAction("Approve all high", self)
        self.action_approve.setToolTip(
            "Approve every proposed cut with high confidence, and every manual cut: the "
            "reference's own cut and cuts added by hand (Ctrl+N), including untouched "
            "60 s placeholders.")
        self.action_export = QAction("Export", self)
        self.action_open.triggered.connect(self._choose_folder)
        self.action_open_files.triggered.connect(self._choose_files)
        self.action_clear.triggered.connect(self.clear_folder)
        self.action_scan.triggered.connect(lambda: self.start_scan())
        self.action_scan_selected.triggered.connect(self._scan_selected)
        self.action_approve.triggered.connect(self.approve_all_high)
        self.action_export.triggered.connect(self.start_export)
        # One button, two choices: no system dialog picks both folders and files.
        self.open_button = QToolButton()
        self.open_button.setText("Open")
        self.open_button.setPopupMode(QToolButton.InstantPopup)
        menu = QMenu(self.open_button)
        menu.addActions([self.action_open, self.action_open_files])
        self.open_button.setMenu(menu)
        bar.addWidget(self.open_button)
        for a in (self.action_clear, self.action_scan, self.action_scan_selected,
                  self.action_approve, self.action_export):
            bar.addAction(a)

        self._shortcuts: dict[str, object] = {}
        self._install_shortcuts()

        self._try_find_tools()
        self._update_actions()
        self._update_banner()

    # ---- tools ----
    def _try_find_tools(self, ffmpeg: str | None = None, ffprobe: str | None = None) -> None:
        """Use the given (or stored) paths if they work, else search PATH."""
        if ffmpeg is None and ffprobe is None:
            s = _settings()
            ffmpeg = s.value("ffmpeg_path", None) or None
            ffprobe = s.value("ffprobe_path", None) or None
        if ffmpeg or ffprobe:
            if not (ffmpeg and ffprobe and _tool_works(ffmpeg) and _tool_works(ffprobe)):
                ffmpeg = ffprobe = None
        try:
            self.tools = find_tools(ffmpeg, ffprobe)
            self._tools_error = ""
        except ToolsMissing as e:
            self.tools = None
            self._tools_error = str(e)
        except Exception as e:  # unexpected failure while locating tools
            self.tools = None
            self._tools_error = f"Could not use ffmpeg: {e}"
        self.player.tools = self.tools

    def set_tool_paths(self, ffmpeg: str, ffprobe: str) -> None:
        if not (_tool_works(ffmpeg) and _tool_works(ffprobe)):
            self._try_find_tools(None, None)
            self._tools_refusal = (
                "The selected files were not accepted (they must exist and run "
                f"'-version' within {TOOL_CHECK_TIMEOUT:g} s): {ffmpeg}, {ffprobe}."
            )
            self._update_actions()
            self._update_banner()
            self._reload_current_episode()
            return
        self._tools_refusal = ""
        s = _settings()
        s.setValue("ffmpeg_path", ffmpeg)
        s.setValue("ffprobe_path", ffprobe)
        s.sync()
        self._try_find_tools(ffmpeg, ffprobe)
        self._update_actions()
        self._update_banner()
        self._reload_current_episode()

    def _reload_current_episode(self) -> None:
        """Re-probe the selected episode (e.g. once ffmpeg has become available)."""
        cur = self.episode_list.currentItem()
        if cur is not None and self.tools is not None:
            self._on_episode_selected(cur.data(Qt.UserRole))

    def choose_ffmpeg(self) -> None:
        ff, _ = QFileDialog.getOpenFileName(self, "Locate ffmpeg")
        if not ff:
            return
        fp, _ = QFileDialog.getOpenFileName(self, "Locate ffprobe", str(Path(ff).parent))
        if not fp:
            return
        self.set_tool_paths(ff, fp)

    # ---- banner / actions ----
    def _update_banner(self) -> None:
        lines: list[str] = []
        if self._tools_error:
            lines.append(self._tools_error)
        if self._tools_refusal:
            lines.append(self._tools_refusal)
        lines.extend(self._notices)
        if self._episode_notice:
            lines.append(self._episode_notice)
        if self._task_notice:
            lines.append(self._task_notice)
        if self.season is not None:
            lines.extend(self.season.warnings)
        self.banner.setText("\n".join(lines))
        self.choose_ffmpeg_button.setVisible(bool(self._tools_error or self._tools_refusal))
        self.banner_frame.setVisible(bool(lines))

    def _update_actions(self) -> None:
        has_work = (
            self.tools is not None and self.project is not None and bool(self.project.episodes)
        )
        has_work = has_work and not self._busy
        self.action_scan.setEnabled(has_work)
        self.action_scan_selected.setEnabled(
            has_work and self.episode_list.currentItem() is not None)
        self.action_export.setEnabled(has_work)
        self.action_approve.setEnabled(has_work)
        self.open_button.setEnabled(not self._busy)
        self.action_open.setEnabled(not self._busy)
        self.action_open_files.setEnabled(not self._busy)
        self.action_clear.setEnabled(self.season is not None and not self._busy)

    # ---- folder / project ----
    def _choose_folder(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Open season folder")
        if d:
            self.open_folder(Path(d))

    def _choose_files(self) -> None:
        start = str(self.season.folder) if self.season is not None else ""
        patterns = " ".join(f"*{ext}" for ext in sorted(VIDEO_EXTS))
        files, _ = QFileDialog.getOpenFileNames(self, "Open episodes", start, f"Videos ({patterns})")
        self.open_files([Path(f) for f in files])

    def open_files(self, paths: list[Path]) -> None:
        """Open only these episodes. They share their folder's project, so the cuts of the
        folder's other episodes are kept; those episodes are just not shown or changed."""
        if self._busy or not paths:
            return
        videos = [Path(p) for p in paths if Path(p).suffix.lower() in VIDEO_EXTS]
        if not videos:
            self._set_task_notice("No video files selected.")
            return
        if len({os.path.normcase(v.parent) for v in videos}) > 1:
            self._set_task_notice("Choose files from the same folder: a season is one folder.")
            return
        self._open(videos[0].parent, {os.path.normcase(v.name) for v in videos})

    def open_folder(self, path: Path) -> None:
        self._open(Path(path), None)

    def _open(self, path: Path, only: set[str] | None) -> None:
        """Open a folder, or ``only`` some of its videos (names as ``os.path.normcase``)."""
        if self._busy:
            return
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._autosave()
        self._notices = []
        self._episode_notice = ""
        self._task_notice = ""
        # Nothing stays selected: the same name in the new list would look selected with
        # no episode loaded, and clicking it would do nothing.
        self.episode_list.clear()
        self.status_list.clear()
        self.cut_panel.clear()
        self.player.unload()
        self._files = None
        self._save_failed = False
        try:
            self.season = self._folder_season = discover(path)
        except OSError as e:
            self.season = self._folder_season = None
            self.project = None
            self._notices.append(f"Could not read folder {path}: {e}")
            self._update_actions()
            self._update_banner()
            return
        title = f"OpEd - {path.name}"
        if only is not None:
            chosen = [ep for ep in self.season.episodes if os.path.normcase(ep.video.name) in only]
            title += f" ({len(chosen)} of {len(self.season.episodes)} episodes)"
            self.season = dataclasses.replace(self.season, episodes=chosen)
            self._files = [ep.video.name for ep in chosen]
        if not self.season.episodes:
            self._notices.append(f"No video files found in {path}.")
        try:
            self.project = load_project(self._folder_season)
        except OSError as e:
            # Locked, offline, permission denied: the file may be fine. Attach no project,
            # so no autosave can replace it; the user reopens the folder to retry.
            self.project = None
            self._notices.append(
                f"Could not read the project file ({e}). The project is not loaded and "
                "changes are not saved; fix the problem and open the folder again.")
            self.setWindowTitle(title)
            self._update_actions()
            self._update_banner()
            self.project_changed.emit()
            return
        except (ValueError, TypeError, KeyError, AttributeError) as e:
            self.project = self._fresh_project()
            self._notices.append(
                f"The saved project file was unreadable ({type(e).__name__}); "
                f"starting a fresh project. {self._backup_corrupt_project()}"
            )
        self.episode_list.set_sidecars(
            {ep.video.name: [s.name for s in ep.sidecars] for ep in self.season.episodes}
        )
        self._refresh_list()
        self.setWindowTitle(title)
        self._update_actions()
        self._update_banner()
        self.project_changed.emit()

    def _refresh_list(self) -> None:
        self.episode_list.refresh(self.project, self._files)
        self.status_list.refresh(self.project, self._files)

    def clear_folder(self) -> None:
        """Close the open folder. Its cuts stay saved; opening it again brings them back."""
        if self._busy or self.season is None:
            return
        self.player.stop()
        if self._save_timer.isActive() or self._save_failed:
            self._save_timer.stop()
            self._autosave()
            if self._save_failed:
                self._set_task_notice("The folder stays open, so the unsaved changes are not lost.")
                return
        name = Path(self.season.folder).name or str(self.season.folder)
        self.season = self._folder_season = self.project = None
        self._files = None
        self._feats = None
        self._notices = []
        self._episode_notice = ""
        self._task_notice = ""
        self.episode_list.clear()
        self.status_list.clear()
        self.episode_list.set_sidecars({})
        self.cut_panel.clear()
        self.player.unload()
        self.setWindowTitle("OpEd")
        self.statusBar().showMessage(f"Closed {name}. Its cuts are saved.", 10000)
        self._update_actions()
        self._update_banner()
        self.project_changed.emit()

    def _fresh_project(self) -> Project:
        assert self.season is not None
        project = Project(Path(self.season.folder), [], {})
        for ep in self._folder_season.episodes:
            project.episodes[ep.video.name] = EpisodeState(file=ep.video.name)
        return project

    def _backup_corrupt_project(self) -> str:
        """Copy the unreadable project file outside the season folder; report the real outcome."""
        assert self.season is not None
        try:
            src = project_path(self.season.folder) or local_path(self.season.folder)
            digest = hashlib.sha1(str(Path(self.season.folder).resolve()).encode("utf-8")).hexdigest()
            dest_dir = Path(platformdirs.user_data_dir("oped")) / "backups"
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / f"{digest}-{time.strftime('%Y%m%d-%H%M%S')}.json"
            shutil.copy2(src, dest)
            return f"The old file was backed up to {dest}."
        except OSError as e:
            return f"Backing up the old file failed ({e}); it will be overwritten on the next save."

    def mark_dirty(self) -> None:
        self._save_timer.start()

    def _autosave(self) -> None:
        if self.project is None:
            return
        try:
            saved = save_project(self.project)
        except OSError as e:
            self._save_failed = True
            self._notices = [n for n in self._notices if not n.startswith("Could not save")]
            self._notices.append(f"Could not save project: {e}")
            self._update_banner()
            return
        self._save_failed = False
        before = list(self._notices)
        self._notices = [n for n in self._notices
                         if not n.startswith(("Could not save", "The season folder is not writable"))]
        if saved != local_path(self.project.folder):
            self._notices.append(f"The season folder is not writable; the project is saved to {saved}.")
        if self._notices != before:
            self._update_banner()

    def closeEvent(self, event) -> None:
        if self._busy:
            if not confirm_quit_while_busy(self, self._busy.rstrip(":")):
                event.ignore()
                return
            self._closed = True
            self._cancel.set()  # the worker stops at its next progress report
            self.statusBar().clearMessage()
        if self._save_timer.isActive():
            self._save_timer.stop()
            self._autosave()
        self.thumbs.cancel()
        super().closeEvent(event)

    def _select_episode(self, name: str) -> None:
        for i in range(self.episode_list.count()):
            if self.episode_list.item(i).data(Qt.UserRole) == name:
                self.episode_list.setCurrentRow(i)

    def _on_current_changed(self, cur, _prev) -> None:
        self._update_actions()
        self.status_list.select(cur.data(Qt.UserRole) if cur is not None else None)
        self.thumbs.cancel()
        if cur is not None:
            self.episode_selected.emit(cur.data(Qt.UserRole))
        else:
            self._set_episode_notice("")
            self.cut_panel.clear()

    def _set_episode_notice(self, text: str) -> None:
        if text != self._episode_notice:
            self._episode_notice = text
            self._update_banner()

    def _on_episode_selected(self, name: str) -> None:
        if self.project is None or self.season is None or name not in self.project.episodes:
            self.cut_panel.clear()
            return
        path = Path(self.season.folder) / name
        self.cut_panel.clear()  # never keep the previous episode's state
        try:
            self.player.load(path)
        except Exception as e:
            self._set_episode_notice(f"Could not load {name} into the player: {e}")
            return
        if self.tools is None:
            self._set_episode_notice(f"Cannot review {name}: ffmpeg/ffprobe not available.")
            return
        try:
            info = probe(self.tools, path)
        except Exception as e:
            self._set_episode_notice(f"Could not read {name}: {e}")
            return
        self._set_episode_notice("")
        self.cut_panel.set_episode(self.project, name, info.duration, info.fps)
        self.thumbs.load(self.tools, path, info.duration)

    def _on_cuts_changed(self) -> None:
        self.mark_dirty()
        if self.project is not None:
            keep = self.episode_list.currentRow()
            self.episode_list.blockSignals(True)
            try:
                self._refresh_list()
                if keep >= 0:
                    self.episode_list.setCurrentRow(keep)
            finally:
                self.episode_list.blockSignals(False)

    def _on_player_error(self, msg: str) -> None:
        self._set_episode_notice(msg)

    # ---- shortcuts ----
    def _install_shortcuts(self) -> None:
        cp = self.cut_panel
        table = {
            "Space": cp.play_edge,
            "Esc": self.player.stop,
            "A": cp.approve,
            "X": cp.reject,
            "Tab": cp.toggle_edge,
            "Left": lambda: cp.nudge(-0.1),
            "Right": lambda: cp.nudge(0.1),
            "Shift+Left": lambda: cp.nudge(-1.0),
            "Shift+Right": lambda: cp.nudge(1.0),
            "Ctrl+Left": lambda: cp.nudge(-cp.frame_step()),
            "Ctrl+Right": lambda: cp.nudge(cp.frame_step()),
            "Up": lambda: cp.select_relative(-1),
            "Down": lambda: cp.select_relative(1),
            "PageUp": lambda: self._step_episode(-1),
            "PageDown": lambda: self._step_episode(1),
            "I": cp.set_in,
            "O": cp.set_out,
            "Ctrl+N": cp.add_cut,
        }
        self._shortcuts = table
        for key in table:
            sc = QShortcut(QKeySequence(key), self)
            sc.setContext(Qt.WindowShortcut)
            sc.activated.connect(lambda key=key: self.trigger_shortcut(key))

    def trigger_shortcut(self, key: str) -> bool:
        """Run a shortcut action unless a text field has focus. Returns whether it ran."""
        if self._busy and key not in _SAFE_WHILE_BUSY:
            return False
        fw = QApplication.focusWidget()
        if isinstance(fw, QLineEdit) and not fw.isReadOnly():
            return False
        fn = self._shortcuts.get(key)
        if fn is None:
            return False
        fn()
        return True

    def _step_episode(self, step: int) -> None:
        n = self.episode_list.count()
        if n == 0:
            return
        row = self.episode_list.currentRow()
        self.episode_list.setCurrentRow(min(n - 1, max(0, row + step if row >= 0 else 0)))

    # ---- background work ----
    # Threading model: a worker never sees the live Project. Scan and export run on a
    # deep copy taken on the GUI thread; scan results are copied back on the GUI thread
    # when the worker finishes. While a worker runs the window is "busy": Open/Clear/
    # Scan/Approve/Export are disabled, the cut panel is disabled and editing shortcuts are
    # ignored, so the live project cannot change under the copy and the copy-back loses
    # no edits. Navigation (episode list, playback) keeps working.
    def _ready(self) -> bool:
        return (not self._busy and self.tools is not None and self.season is not None
                and self.project is not None)

    def _set_busy(self, text: str) -> None:
        self._busy = text
        self.cut_panel.setEnabled(not text)
        self._update_actions()
        if text:
            self.statusBar().showMessage(text + "…")
        else:
            self._stop_progress()

    def _start_progress(self, work: dict[str, float]) -> None:
        """Show the progress bar for files that take ``work`` compared with each other."""
        self._progress = Progress(work)
        self.progress_bar.setValue(0)
        self.progress_label.setText(self._busy + "…")
        self.cancel_button.setEnabled(True)
        self._show_time_left()
        self._time_left_timer.start()
        self.progress_frame.show()

    def _stop_progress(self) -> None:
        self._progress = None
        self._time_left_timer.stop()
        self.progress_frame.hide()

    def cancel_work(self) -> None:
        """Stop the running scan or export: ffmpeg is stopped at once, any other step is
        finished first."""
        if self._progress is None:
            return
        self._cancel.set()
        self.cancel_button.setEnabled(False)
        self._time_left_timer.stop()
        self.time_left_label.clear()
        self.progress_label.setText("Cancelling…")
        self.statusBar().showMessage("Cancelling…")

    def _check_cancelled(self) -> None:
        """For a worker, during steps that report no progress."""
        if self._cancel.is_set():
            raise Cancelled("cancelled")

    def _show_time_left(self) -> None:
        if self._progress is not None:
            self.time_left_label.setText(time_left_text(self._progress.time_left()))

    def _set_task_notice(self, text: str) -> None:
        self._task_notice = text
        self._update_banner()

    def _start_worker(self, fn, on_finished, failure_prefix: str, on_failed=None) -> None:
        self._cancel = threading.Event()
        worker = Worker(fn, self._cancel)
        worker.signals.progress.connect(self._on_worker_progress)
        worker.signals.finished.connect(on_finished)
        worker.signals.failed.connect(on_failed or self._on_worker_failed)
        self._failure_prefix = failure_prefix
        self._worker = worker  # keep it alive until its signals have been delivered
        worker.start()

    def _on_worker_progress(self, name: str, frac: float) -> None:
        if self._closed or self._cancel.is_set():  # no widget updates
            return
        if self._progress is not None:
            self._progress.update(name, frac)
            self.progress_bar.setValue(round(self._progress.fraction * PROGRESS_STEPS))
            self.progress_label.setText(
                f"{self._busy} {self._progress.position(name)} of {self._progress.total}: {name}")

    def _on_worker_failed(self, msg: str) -> None:
        if self._closed:  # quit while running: no dialogs, no widget updates
            return
        self._set_busy("")
        self.statusBar().showMessage(f"{self._failure_prefix}.", 10000)
        self._set_task_notice(f"{self._failure_prefix}: {msg}")

    def _refresh_views(self) -> None:
        """Re-read the project into the episode list and the cut panel."""
        if self.project is None:
            return
        self._refresh_list()
        cp = self.cut_panel
        if cp.project is self.project and cp.file in self.project.episodes:
            keep, view = cp.selected, cp.timeline.view()
            cp.set_episode(self.project, cp.file, cp.duration, cp.fps)
            if keep >= 0:
                cp.select(keep)
            cp.timeline.set_view(*view)

    # ---- scan ----
    def _scan_selected(self) -> None:
        cur = self.episode_list.currentItem()
        if cur is not None:
            self.start_scan([cur.data(Qt.UserRole)])

    def start_scan(self, files: list[str] | None = None) -> None:
        """Scan ``files``, or every open episode. With no reference yet, one is first looked
        for in all open episodes: it takes several to see what repeats."""
        if not self._ready():
            return
        self._scan_files = files if files is not None else self._files
        self._set_task_notice("")
        # The whole folder: a reference may be in an episode that is not open.
        feats = make_feature_source(self.tools, self._folder_season, default_cache_dir())
        self._feats = feats
        if any(r.confirmed for r in self.project.references):
            self._run_scan()
            return
        names = [ep.video.name for ep in self.season.episodes if ep.video.name in self.project.episodes]
        view = Project(self.project.folder, [], {n: self.project.episodes[n] for n in names})

        def find(progress):
            feats.check = self._check_cancelled

            def named(name: str):
                progress(name, 0.0)
                try:
                    f = feats(name)
                except Exception as e:  # noqa: BLE001 - name the episode that broke the search
                    reason = e.args[0] if isinstance(e, KeyError) and e.args else e
                    raise RuntimeError(f"could not read {name}: {reason}") from e
                progress(name, 1.0)
                return f

            return reference_candidates(view, named, check=self._check_cancelled)

        self._scan_run = None
        self._set_busy("Looking for the opening/ending:")
        self._start_progress(self._scan_work(names))
        self._start_worker(find, self._on_candidates, "Looking for the opening/ending failed",
                           self._on_scan_failed)

    def _scan_work(self, names: list[str]) -> dict[str, float]:
        """How long each episode takes compared with the others: reading it is most of it."""
        sizes = {}
        for ep in self._folder_season.episodes:
            try:
                sizes[ep.video.name] = ep.video.stat().st_size
            except OSError:
                pass
        return {n: float(max(1, sizes.get(n, 1))) for n in names}

    def _on_candidates(self, candidates) -> None:
        if self._closed:  # quit while running: no dialogs, no widget updates
            return
        if self._cancel.is_set():  # too late to stop it, but ask nothing more
            self._on_scan_failed("")
            return
        self._stop_progress()  # not while the question below is open
        if not candidates:
            self._set_busy("")
            self.statusBar().clearMessage()
            self._set_task_notice(NO_CANDIDATES_MESSAGE)
            return
        self._played_candidate = False
        chosen = confirm_candidates(self, list(candidates), self._play_candidate, self.player.stop,
                                    self.player.playing_changed)
        self.player.stop()
        if self._played_candidate:
            self._restore_player()
        if not chosen:
            self._set_busy("")
            self.statusBar().showMessage(
                "Scan cancelled." if chosen is None else "No reference ticked; scan not run.", 10000)
            return
        self.project.references.extend(chosen)
        self.mark_dirty()
        self._run_scan()

    def _play_candidate(self, ref: Reference) -> None:
        self._played_candidate = True
        try:
            self.player.load(Path(self.season.folder) / ref.episode)
            self.player.play_spans([(ref.start, ref.end)])
        except Exception as e:  # noqa: BLE001
            self._set_episode_notice(f"Could not play {ref.episode}: {e}")

    def _restore_player(self) -> None:
        """Put the selected episode back into the player after a candidate preview."""
        cur = self.episode_list.currentItem()
        if cur is None or self.season is None:
            return
        name = cur.data(Qt.UserRole)
        try:
            self.player.load(Path(self.season.folder) / name)
        except Exception as e:  # noqa: BLE001
            self._set_episode_notice(f"Could not load {name} into the player: {e}")

    def _run_scan(self) -> None:
        snapshot = copy.deepcopy(self.project)
        feats, files = self._feats, self._scan_files
        names = [n for n in snapshot.episodes if files is None or n in files]  # in scan's order
        done: list[str] = []

        def work(progress):
            feats.check = self._check_cancelled

            def report(name: str, _frac: float) -> None:
                done.append(name)
                progress(name, 1.0)
                if len(done) < len(names):
                    progress(names[len(done)], 0.0)

            if names:
                progress(names[0], 0.0)
            scan(snapshot, feats, report, duration=getattr(feats, "duration", None), files=files,
                 fill=getattr(feats, "fill_gap", None))
            return snapshot

        self._scan_run = (snapshot, done, len(names))
        self._set_busy("Scanning")
        self._start_progress(self._scan_work(names))
        self._start_worker(work, self._on_scanned, "Scan failed", self._on_scan_failed)

    def _take_scan(self, scanned: Project) -> None:
        """Copy the scan's results into the live project."""
        for name, st in scanned.episodes.items():
            live = self.project.episodes.get(name)
            if live is not None:
                live.cuts, live.flags, live.scanned = st.cuts, st.flags, st.scanned
        self._set_busy("")
        self._refresh_views()
        self.mark_dirty()

    def _on_scan_failed(self, msg: str) -> None:
        if self._closed or not self._cancel.is_set():
            self._on_worker_failed(msg)
            return
        text = "Scan cancelled."
        if self._scan_run is not None:
            # scan() changes an episode only once it is done with it, so the others are as before
            snapshot, done, total = self._scan_run
            if done:
                self._take_scan(snapshot)
            text = f"Scan cancelled: {len(done)} of {total} episodes scanned."
        self._set_busy("")
        self.statusBar().showMessage(text, 10000)

    def _on_scanned(self, scanned: Project) -> None:
        if self._closed:  # quit while running: no dialogs, no widget updates
            return
        self._take_scan(scanned)
        files = self._scan_files
        done = [st for name, st in scanned.episodes.items() if files is None or name in files]
        flagged = sum(1 for st in done if st.flags)
        self.statusBar().showMessage(
            f"Scan finished: {len(done)} episode{'' if len(done) == 1 else 's'}, {flagged} flagged.", 10000)

    def fill_gap(self) -> None:
        """Extend the selected cut to the edge of the black (or silence) around it, whatever
        its status."""
        cut, name = self.cut_panel._current(), self.cut_panel.file
        if not self._ready() or cut is None:
            return
        feats = make_feature_source(self.tools, self._folder_season or self.season, default_cache_dir())
        start, end, kind = cut.start, cut.end, self.cut_panel.selected_kind()

        def done(times) -> None:
            if self._closed:  # quit while running: no dialogs, no widget updates
                return
            self._set_busy("")
            if tuple(times) == (start, end):
                self.statusBar().showMessage("There is no black or white picture, or silence, beyond the ends of this cut.", 10000)
                return
            self.cut_panel.set_times(cut, *times)
            self.statusBar().showMessage(
                f"Extended by {start - times[0]:.1f} s before and {times[1] - end:.1f} s after.", 10000)

        self._set_task_notice("")
        self._set_busy("Looking for black")
        self._start_worker(lambda _progress: feats.fill_gap(name, start, end, kind), done,
                           "Could not extend the cut")

    def _is_open(self, name: str) -> bool:
        return self._files is None or name in self._files

    # ---- approve ----
    def approve_all_high(self) -> None:
        if self.project is None or self._busy:
            return
        n = 0
        for name, st in self.project.episodes.items():
            if not self._is_open(name):
                continue
            for c in st.cuts:
                if c.status == "proposed" and confidence_level(c.confidence) in ("high", "manual"):
                    c.status = "approved"
                    n += 1
        if n:
            self.mark_dirty()
            self._refresh_views()
        self.statusBar().showMessage(f"Approved {_cuts_word(n)}.", 10000)

    # ---- export ----
    def start_export(self) -> None:
        if not self._ready():
            return
        try:
            out_dir = output_folder(self.season.folder)
        except OutputFolderError as e:
            self._set_task_notice(str(e))
            return
        names = [ep.video.name for ep in self.season.episodes if ep.video.name in self.project.episodes]
        chosen = confirm_export(self, names, op_ed_clips(self.project, names))
        if not chosen or not any(chosen):
            return
        files, clips = chosen
        unreviewed = sum(1 for f in files for c in self.project.episodes[f].cuts
                         if c.status == "proposed")
        if unreviewed and not confirm_unreviewed(self, unreviewed):
            return
        existing = existing_outputs(self.season, files, clips)
        if existing and not confirm_overwrite(self, [str(p.relative_to(out_dir)) for p in existing]):
            return
        self._set_task_notice("")
        snapshot = copy.deepcopy(self.project)
        tools, season = self.tools, self.season
        results: list[EpisodeResult] = []  # filled as files finish: a cancel keeps those
        by_file = {clip_file(season, c): c for c in clips}
        self._export_ctx = {"tools": tools, "season": season, "project": snapshot,
                            "out_dir": out_dir, "results": results, "skipped": set(),
                            "clips": by_file, "names": [*files, *by_file]}

        def work(progress):
            return export_season(tools, snapshot, season, list(files), progress=_until_done(progress),
                                 clips=clips, results=results)

        self._set_busy("Exporting")
        self._start_progress(work_estimate(snapshot, season, files, clips))
        self._start_worker(work, self._on_exported, "Export failed", self._on_export_failed)

    def _on_export_failed(self, msg: str) -> None:
        if not self._closed and self._cancel.is_set():
            self._finish_export()
        else:
            self._on_worker_failed(msg)

    def _on_exported(self, results) -> None:
        if self._closed:  # quit while running: no dialogs, no widget updates
            return
        ctx = self._export_ctx
        ctx["results"] = list(results)
        if self._cancel.is_set():  # too late to stop it, but ask nothing more
            self._finish_export()
            return
        self._stop_progress()  # not while the questions below are open
        reruns: dict[str, str] = {}
        for r in ctx["results"]:
            if r.status == "needs_fallback":
                choice = ask_fallback(self, r.file, r.message)
                if choice in ("reencode", "keyframe"):
                    reruns[r.file] = choice
                else:
                    ctx["skipped"].add(r.file)
        if not reruns:
            self._finish_export()
            return
        tools, season, snapshot, out_dir = ctx["tools"], ctx["season"], ctx["project"], ctx["out_dir"]
        by_name = {ep.video.name: ep for ep in season.episodes}
        clips = ctx["clips"]

        # Filled as episodes finish, so a worker failure keeps the results already made.
        out: dict[str, EpisodeResult] = {}

        def work(progress):
            progress = _until_done(progress)
            for f, mode in reruns.items():
                if f in clips:
                    out[f] = export_clip(tools, clips[f], season, out_dir, mode,
                                         progress=lambda x, f=f: progress(f, x))
                    continue
                ep = by_name.get(f)
                if ep is None:
                    out[f] = EpisodeResult(f, "failed", mode, "episode not found in the season folder")
                    continue
                out[f] = export_episode(tools, ep, season.folder, snapshot.approved_intervals(f),
                                        out_dir, mode=mode,
                                        progress=lambda x, f=f: progress(f, x))
            return out

        ctx["reruns"], ctx["rerun_results"] = dict(reruns), out
        self._set_busy("Re-exporting")
        self._start_progress(work_estimate(
            snapshot, season, [f for f in reruns if f not in clips],
            [clips[f] for f in reruns if f in clips]))
        self._start_worker(work, self._on_reexported, "Export failed", self._on_reexport_failed)

    def _on_reexported(self, out) -> None:
        if self._closed:  # quit while running: no dialogs, no widget updates
            return
        ctx = self._export_ctx
        ctx["results"] = [out.get(r.file, r) for r in ctx["results"]]
        self._finish_export()

    def _on_reexport_failed(self, msg: str) -> None:
        """The fallback re-run died: still summarize, with its episodes marked failed."""
        if self._closed:  # quit while running: no dialogs, no widget updates
            return
        ctx = self._export_ctx
        if self._cancel.is_set():
            self._on_reexported(ctx["rerun_results"])
            return
        reruns, done = ctx.get("reruns", {}), ctx.get("rerun_results", {})
        ctx["results"] = [
            done.get(r.file) or EpisodeResult(r.file, "failed", reruns[r.file],
                                              f"re-export failed: {msg}", r.clip)
            if r.file in reruns else r for r in ctx["results"]]
        self._finish_export()

    def _finish_export(self) -> None:
        ctx = self._export_ctx
        results, skipped = ctx["results"], ctx["skipped"]
        cancelled: list[str] = []
        if self._cancel.is_set():
            # A failed smart cut is not a result here: its question was not asked or not carried out.
            results = [r for r in results if r.status != "needs_fallback" or r.file in skipped]
            there = {r.file for r in results}
            cancelled = [f for f in ctx["names"] if f not in there]
        self._set_busy("")
        text = summarize(results, skipped, cancelled)
        self.statusBar().showMessage(text.splitlines()[0], 15000)
        failed = [r for r in results if r.status not in ("trimmed", "copied") and r.file not in skipped]
        if failed:
            self._set_task_notice(
                f"Export: {len(failed)} file{'s' if len(failed) != 1 else ''} failed (see the summary).")
        box = QMessageBox(self)
        box.setWindowTitle("Export cancelled" if cancelled else "Export finished")
        box.setText(text)
        out_dir = ctx["out_dir"]
        button = box.addButton("Open output folder", QMessageBox.ActionRole)
        button.clicked.connect(lambda: open_url(out_dir))
        box.addButton(QMessageBox.Close)
        box.setModal(False)
        self.summary_dialog = box
        self.open_output_button = button
        box.show()

