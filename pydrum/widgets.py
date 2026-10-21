"""Small reusable widgets."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QLabel, QSizePolicy


class ElidedLabel(QLabel):
    """Plain-text label that shrinks freely, eliding its text ("…") when too narrow.

    A normal QLabel forces its window to be at least as wide as its text; this one
    only asks for its full width as a preference, so windows can be made narrow.
    The full text is available as a tooltip when it is elided.
    """

    def __init__(self, text: str = "", parent=None,
                 elide: Qt.TextElideMode = Qt.TextElideMode.ElideRight):
        super().__init__(parent)
        self._full = ""
        self._elide = elide
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802 (Qt naming)
        self._full = text or ""
        self._refresh()
        self.updateGeometry()

    def text(self) -> str:
        return self._full

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = self.fontMetrics()
        w = max((fm.horizontalAdvance(line) for line in self._full.split("\n")), default=0)
        return QSize(w + 4, super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(12, super().minimumSizeHint().height())

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._refresh()

    def changeEvent(self, ev) -> None:  # noqa: N802
        super().changeEvent(ev)
        self._refresh()

    def _refresh(self) -> None:
        fm = self.fontMetrics()
        width = max(self.width() - 2, 0)
        lines = [fm.elidedText(line, self._elide, width) for line in self._full.split("\n")]
        shown = "\n".join(lines)
        if shown != super().text():
            QLabel.setText(self, shown)
        self.setToolTip(self._full if shown != self._full else "")
