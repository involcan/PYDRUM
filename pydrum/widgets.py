"""Small reusable widgets."""

from __future__ import annotations

import time

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QLabel, QSizePolicy, QWidget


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


class AlarmIndicator(QWidget):
    """Bell symbol shown while the STA/LTA alarm is enabled.

    grey: alarm armed; red and blinking: STA/LTA is above the threshold.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._alarming = False
        self._last: float | None = None
        self._info = ""
        self._blink_on = True
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._blink)
        self.setFixedSize(36, 36)
        self.setVisible(False)

    @property
    def alarming(self) -> bool:
        return self._alarming

    def set_armed(self, on: bool, info: str = "") -> None:
        self.setVisible(on)
        self._info = info
        if not on:
            self.set_alarming(False)
        self._update_tip()

    def set_alarming(self, on: bool, last: float | None = None) -> None:
        if last is not None:
            self._last = last
        if on == self._alarming:
            return
        self._alarming = on
        self._blink_on = True
        if on:
            self._timer.start(500)
        else:
            self._timer.stop()
        self._update_tip()
        self.update()

    def _update_tip(self) -> None:
        tip = "STA/LTA alarm armed"
        if self._info:
            tip += f" ({self._info})"
        if self._alarming:
            tip += "\nALARM: STA/LTA above the threshold"
        if self._last is not None:
            tip += f"\nlast alarm {time.strftime('%H:%M:%S', time.gmtime(self._last))} UTC"
        self.setToolTip(tip)

    def _blink(self) -> None:
        self._blink_on = not self._blink_on
        self.update()

    def paintEvent(self, ev) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        s = min(self.width(), self.height())
        x0, y0 = (self.width() - s) / 2, (self.height() - s) / 2
        alarm = self.alarming
        if alarm and self._blink_on:
            p.setBrush(QColor("#ffebee"))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(x0, y0, s, s))
        color = QColor("#d32f2f") if alarm else QColor("#9e9e9e")
        fill = color if (alarm and self._blink_on) else QColor(0, 0, 0, 0)
        # bell body
        path = QPainterPath()
        path.moveTo(x0 + 0.22 * s, y0 + 0.72 * s)
        path.cubicTo(x0 + 0.30 * s, y0 + 0.62 * s, x0 + 0.27 * s, y0 + 0.22 * s,
                     x0 + 0.50 * s, y0 + 0.20 * s)
        path.cubicTo(x0 + 0.73 * s, y0 + 0.22 * s, x0 + 0.70 * s, y0 + 0.62 * s,
                     x0 + 0.78 * s, y0 + 0.72 * s)
        path.closeSubpath()
        pen = QPen(color, max(1.5, s * 0.06))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(fill)
        p.drawPath(path)
        p.drawLine(QPointF(x0 + 0.50 * s, y0 + 0.12 * s), QPointF(x0 + 0.50 * s, y0 + 0.20 * s))
        p.setBrush(color)
        p.drawEllipse(QPointF(x0 + 0.50 * s, y0 + 0.80 * s), s * 0.06, s * 0.06)
        if alarm:                                    # "ringing" marks
            p.setBrush(Qt.BrushStyle.NoBrush)
            for k in (-1, 1):
                cx = x0 + (0.5 + k * 0.40) * s
                p.drawLine(QPointF(cx, y0 + 0.28 * s), QPointF(cx + k * 0.06 * s, y0 + 0.22 * s))
                p.drawLine(QPointF(cx, y0 + 0.45 * s), QPointF(cx + k * 0.08 * s, y0 + 0.45 * s))
        p.end()
