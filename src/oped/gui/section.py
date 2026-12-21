"""A titled part of the window: a title bar with the content below it."""
from __future__ import annotations

from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


class Section(QWidget):
    def __init__(self, title: str, content: QWidget, parent=None):
        super().__init__(parent)
        self._bar = QLabel(title)
        self._bar.setStyleSheet(
            "background: palette(mid); color: palette(bright-text); font-weight: bold; padding: 5px 10px; "
            "border-radius: 6px;")
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        col.addWidget(self._bar)
        col.addWidget(content, 1)

    def title(self) -> str:
        return self._bar.text()
