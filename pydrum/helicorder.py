"""Helicorder widget: X horizontal traces of Y minutes each, scheli style."""

from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPen
from PySide6.QtWidgets import QGraphicsRectItem

from .buffer import DrumBuffer, envelope


def utc(t: float) -> datetime:
    return datetime.fromtimestamp(t, tz=timezone.utc)


class RowTimeAxis(pg.AxisItem):
    """Left axis: HH:MM of each trace start, with DD when the day changes."""

    def __init__(self, drum: DrumBuffer, **kw):
        super().__init__("left", **kw)
        self.drum = drum
        self.min_px = 15

    def _day_change(self, r: int) -> bool:
        if r == 0:
            return True
        return utc(self.drum.row_start(r)).date() != utc(self.drum.row_start(r - 1)).date()

    def tickValues(self, minVal, maxVal, size):
        rows = self.drum.rows
        step = max(1, math.ceil(self.min_px / max(size / rows, 1e-6)))
        vals = [r for r in range(rows) if r % step == 0 or self._day_change(r)]
        # keep a day-change label from overlapping the previous one
        out = []
        for r in vals:
            if out and r - out[-1] < step:
                if self._day_change(r):
                    out[-1] = r
                continue
            out.append(r)
        return [(1.0, out)]

    def tickStrings(self, values, scale, spacing):
        labels = []
        for v in values:
            r = int(round(v))
            d = utc(self.drum.row_start(r))
            labels.append(d.strftime("%d  %H:%M") if self._day_change(r) else d.strftime("%H:%M"))
        return labels


class HelicorderWidget(pg.PlotWidget):
    """Draw the content of a DrumBuffer. Emits `selected(t1, t2)` after two clicks."""

    selected = Signal(float, float)

    NBINS = 3000   # min/max envelope points per trace

    def __init__(self, drum: DrumBuffer, scale: float, clip: float, colors: list[str],
                 grid_minutes: float = 0, parent=None):
        self.drum = drum
        self.left_axis = RowTimeAxis(drum)
        super().__init__(parent=parent, axisItems={"left": self.left_axis}, background="w")
        self.scale = scale
        self.clip = clip
        self.colors = colors
        self.minutes = drum.row_sec / 60.0

        pi = self.getPlotItem()
        pi.hideButtons()
        pi.setMenuEnabled(False)
        vb = pi.getViewBox()
        vb.setMouseEnabled(False, False)
        vb.invertY(True)
        vb.setDefaultPadding(0)
        vb.disableAutoRange()
        self._set_ranges()

        font = QFont("DejaVu Sans Mono")
        font.setPointSize(9)
        for name in ("left", "bottom"):
            ax = pi.getAxis(name)
            ax.setTickFont(font)
            ax.setPen(pg.mkPen("#444"))
            ax.setTextPen(pg.mkPen("#222"))
        self.left_axis.setWidth(78)
        self.left_axis.setLabel("UTC")
        bottom = pi.getAxis("bottom")
        bottom.setLabel("minutes from trace start")
        if grid_minutes > 0:
            major = grid_minutes
        else:
            major = next(s for s in (1, 2, 5, 10, 15, 30, 60, 120, 240, 1e9)
                         if self.minutes / s <= 12)
        bottom.setTickSpacing(major=major, minor=major / 5 if major >= 5 else major / 2)
        pi.showGrid(x=True, y=False, alpha=0.18)
        # fixed right margin with a frame line, so the plot never touches the
        # window edge whatever the window size
        pi.showAxis("right")
        right = pi.getAxis("right")
        right.setStyle(showValues=False, tickLength=0)
        right.setPen(pg.mkPen("#444"))
        right.setWidth(1)
        pi.showAxis("top")
        top = pi.getAxis("top")
        top.setStyle(showValues=False, tickLength=0)
        top.setPen(pg.mkPen("#444"))
        top.setHeight(1)
        pi.setContentsMargins(0, 4, 12, 0)

        self.curves = []
        for r in range(drum.rows):
            c = pg.PlotDataItem(pen=pg.mkPen(colors[r % len(colors)], width=1),
                                connect="finite", antialias=True)
            c.setClipToView(False)
            self.addItem(c)
            self.curves.append(c)

        # current-time cursor
        self.now_marker = pg.PlotDataItem(pen=pg.mkPen("#ff6d00", width=2))
        self.addItem(self.now_marker)

        # selection
        self._first: float | None = None
        self._first_items = []
        self._region_items = []
        self._region: tuple[float, float] | None = None
        self.scene().sigMouseClicked.connect(self._on_click)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def _set_ranges(self) -> None:
        vb = self.getPlotItem().getViewBox()
        vb.setRange(xRange=(0, self.drum.row_sec / 60.0),
                    yRange=(-0.9, self.drum.rows - 0.1), padding=0)

    # -------------------------------------------------------------- drawing
    def refresh(self, now: float) -> None:
        d = self.drum
        if d.shifted:
            d.shifted = False
            self.left_axis.picture = None
            self.left_axis.update()
            self._redraw_selection()
        if d.data is not None and d.dirty:
            rows = sorted(d.dirty)
            d.dirty.clear()
            to_min = 1.0 / (d.fs * 60.0)
            for r in rows:
                y = d.row_data(r)
                idx, v = envelope(y, self.NBINS)
                finite = np.isfinite(v)
                if not finite.any():
                    self.curves[r].setData([], [])
                    continue
                v = v - np.median(v[finite])
                v *= self.scale
                if self.clip > 0:
                    np.clip(v, -self.clip, self.clip, out=v)
                self.curves[r].setData(idx * to_min, r - v)
        row, x = d.time_to_row_x(now)
        if 0 <= row < d.rows:
            self.now_marker.setData([x, x], [row - 0.45, row + 0.45])

    # ------------------------------------------------------------ selection
    def _pos_to_time(self, scene_pos) -> float | None:
        vb = self.getPlotItem().getViewBox()
        if not vb.sceneBoundingRect().contains(scene_pos):
            return None
        p = vb.mapSceneToView(scene_pos)
        row = int(round(p.y()))
        row = max(0, min(row, self.drum.rows - 1))
        x = max(0.0, min(p.x(), self.drum.row_sec / 60.0))
        return self.drum.row_start(row) + x * 60.0

    def cancel_pick(self) -> None:
        self._first = None
        for it in self._first_items:
            self.removeItem(it)
        self._first_items = []

    def _on_click(self, ev) -> None:
        if ev.button() == Qt.MouseButton.RightButton:
            self.cancel_pick()
            ev.accept()
            return
        if ev.button() != Qt.MouseButton.LeftButton or ev.double():
            return
        t = self._pos_to_time(ev.scenePos())
        if t is None:
            return
        ev.accept()
        if self._first is None:
            self._first = t
            row, x = self.drum.time_to_row_x(t)
            line = pg.PlotDataItem([x, x], [row - 0.5, row + 0.5], pen=pg.mkPen("#d500f9", width=2))
            label = pg.TextItem(utc(t).strftime("%H:%M:%S"), color="#9c00b8", anchor=(0, 1))
            label.setPos(x, row - 0.5)
            for it in (line, label):
                self.addItem(it)
            self._first_items = [line, label]
        else:
            t1, t2 = sorted((self._first, t))
            self.cancel_pick()
            if t2 - t1 < 1.0:
                t2 = t1 + 1.0
            self.selected.emit(t1, t2)

    def set_region(self, region: tuple[float, float] | None) -> None:
        """Highlight the interval shown in the zoom window."""
        self._region = region
        self._redraw_selection()

    def _redraw_selection(self) -> None:
        for it in self._region_items:
            self.removeItem(it)
        self._region_items = []
        if self._region is None:
            return
        t1, t2 = self._region
        d = self.drum
        t1, t2 = max(t1, d.t0), min(t2, d.t_end)
        if t2 <= t1:
            return
        r1, _ = d.time_to_row_x(t1)
        r2, _ = d.time_to_row_x(t2 - 1e-6)
        for r in range(r1, r2 + 1):
            a = max(t1, d.row_start(r))
            b = min(t2, d.row_start(r) + d.row_sec)
            x0 = (a - d.row_start(r)) / 60.0
            rect = QGraphicsRectItem(QRectF(x0, r - 0.5, (b - a) / 60.0, 1.0))
            rect.setBrush(QBrush(QColor(255, 193, 7, 70)))
            rect.setPen(QPen(Qt.PenStyle.NoPen))
            rect.setZValue(-10)
            self.addItem(rect)
            self._region_items.append(rect)
