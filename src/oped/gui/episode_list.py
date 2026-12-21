"""Episode list, and the status panel with what there is to say about each episode."""
from __future__ import annotations

from typing import Collection

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import QListWidget, QListWidgetItem, QTreeWidget, QTreeWidgetItem

from ..project import Project

LINE_COLORS = {"✓": QColor("#34c77b"), "⚠": QColor("#f5b83d"), "●": QColor("#5aa9ff")}


def status_lines(project: Project, file: str) -> list[str]:
    state = project.episodes.get(file)
    if state is None:
        return []
    kinds = {r.id: r.kind for r in project.references}
    approved = [c for c in state.cuts if c.status == "approved"]
    waiting = sum(1 for c in state.cuts if c.status == "proposed")
    lines = [f"✓ {kinds.get(c.reference_id or '', 'Cut')} approved" for c in approved]
    lines += [f"⚠ {f}" for f in state.flags]
    if waiting:
        lines.append(f"● {waiting} cut{'' if waiting == 1 else 's'} to review")
    if state.scanned and not approved:
        lines.append("Nothing approved: copied unchanged")
    return lines or ["Not scanned"]


def _shown(project: Project, files: Collection[str] | None) -> list[str]:
    return [n for n in project.episodes if files is None or n in files]


class EpisodeList(QListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._sidecars: dict[str, list[str]] = {}

    def set_sidecars(self, sidecars: dict[str, list[str]]) -> None:
        self._sidecars = sidecars

    def refresh(self, project: Project, files: Collection[str] | None = None) -> None:
        """List the project's episodes, or only ``files``."""
        cur = self.currentItem()
        current = cur.data(Qt.UserRole) if cur else None
        self.blockSignals(True)
        self.clear()
        for name in _shown(project, files):
            item = QListWidgetItem(name)
            item.setData(Qt.UserRole, name)
            side = self._sidecars.get(name, [])
            item.setToolTip("\n".join(
                [name, "Subtitles: " + ", ".join(side) if side else "No sidecar subtitle files"]))
            self.addItem(item)
            if name == current:
                self.setCurrentItem(item)
        self.blockSignals(False)


class StatusList(QTreeWidget):
    """Each episode with its status comments below it. Clicking either picks the episode."""

    episode_clicked = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setItemsExpandable(False)
        self.setIndentation(14)
        self.setFocusPolicy(Qt.NoFocus)  # the arrow keys belong to the cuts
        self.itemClicked.connect(self._on_clicked)

    def _on_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        self.episode_clicked.emit((item.parent() or item).text(0))

    def refresh(self, project: Project, files: Collection[str] | None = None) -> None:
        cur = self.currentItem()
        current = (cur.parent() or cur).text(0) if cur is not None else None
        scroll = self.verticalScrollBar().value()
        self.clear()
        for name in _shown(project, files):
            top = QTreeWidgetItem(self, [name])
            font = top.font(0)
            font.setBold(True)
            top.setFont(0, font)
            top.setToolTip(0, name)
            for line in status_lines(project, name):
                child = QTreeWidgetItem(top, [line])
                child.setToolTip(0, line)
                if line[0] in LINE_COLORS:
                    child.setForeground(0, QBrush(LINE_COLORS[line[0]]))
        self.expandAll()
        self.select(current)
        self.verticalScrollBar().setValue(scroll)

    def _item(self, name: str | None) -> QTreeWidgetItem | None:
        tops = (self.topLevelItem(i) for i in range(self.topLevelItemCount()))
        return next((t for t in tops if t.text(0) == name), None)

    def select(self, name: str | None) -> None:
        self.setCurrentItem(self._item(name))

    def lines(self, name: str) -> list[str]:
        item = self._item(name)
        return [] if item is None else [item.child(i).text(0) for i in range(item.childCount())]
