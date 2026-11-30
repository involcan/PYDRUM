"""Helicorder widget: X horizontal traces of Y minutes each, scheli style."""

from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QGuiApplication, QPen
from PySide6.QtWidgets import QGraphicsRectItem
from numpy.lib.stride_tricks import sliding_window_view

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


def screen_px_per_cm(widget=None) -> float:
    """Logical pixels per centimetre of the screen showing `widget`."""
    scr = (widget.screen() if widget is not None else None) or QGuiApplication.primaryScreen()
    try:
        size_mm = scr.physicalSize().height()
        if size_mm > 20:
            return scr.geometry().height() / (size_mm / 10.0)
    except Exception:  # noqa: BLE001
        pass
    return 96.0 / 2.54


class HelicorderWidget(pg.PlotWidget):
    """Draw the content of a DrumBuffer. Emits `selected(t1, t2)` after two clicks.

    Seismogram mode: amplitudes are drawn with a physical scale, `scale` µm/s of
    ground velocity per centimetre on the screen, using the instrument
    sensitivity (counts per m/s). Spectrogram mode: each row shows the
    spectrogram of its data, frequency increasing upwards within the row.
    """

    selected = Signal(float, float)

    NBINS = 3000                    # min/max envelope points per trace
    DEFAULT_SENSITIVITY = 1.0e9     # counts per m/s, used when the response is unknown
    SPEC_MIN_INTERVAL = 2.0         # s between spectrogram updates of the current row

    def __init__(self, drum: DrumBuffer, scale: float, clip: bool, colors: list[str],
                 grid_minutes: float = 0, spectrogram: bool = False, spec_wlen: float = 5.0,
                 parent=None):
        self.drum = drum
        self.left_axis = RowTimeAxis(drum)
        super().__init__(parent=parent, axisItems={"left": self.left_axis}, background="w")
        self.scale = scale                  # µm/s per cm
        self.clip = bool(clip)
        self.colors = colors
        self.minutes = drum.row_sec / 60.0
        self.sensitivity: float | None = None
        self.units = "M/S"
        self.spectrogram = bool(spectrogram)
        self.spec_wlen = spec_wlen
        self.band: tuple[float | None, float | None] = (None, None)
        self._images: dict[int, pg.ImageItem] = {}
        self._spec_levels = None
        self._spec_last = 0.0
        self._lut = pg.colormap.get("viridis").getLookupTable(nPts=256, alpha=True)
        self._row_px = None
        self._trigger_times: list[float] = []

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
        self.now_marker.setZValue(20)
        self.addItem(self.now_marker)

        # STA/LTA triggers
        self.trigger_marks = pg.ScatterPlotItem(symbol="t", size=11, pen=pg.mkPen("#b71c1c"),
                                                brush=pg.mkBrush("#e53935"))
        self.trigger_marks.setZValue(21)
        self.addItem(self.trigger_marks)

        # selection
        self._first: float | None = None
        self._first_items = []
        self._region_items = []
        self._region: tuple[float, float] | None = None
        self.scene().sigMouseClicked.connect(self._on_click)
        self.setCursor(Qt.CursorShape.CrossCursor)
        if self.spectrogram:
            self.set_spectrogram(True)

    def _set_ranges(self) -> None:
        vb = self.getPlotItem().getViewBox()
        vb.setRange(xRange=(0, self.drum.row_sec / 60.0),
                    yRange=(-0.9, self.drum.rows - 0.1), padding=0)

    # ------------------------------------------------------------- settings
    def redraw_all(self) -> None:
        self.drum.dirty = set(range(self.drum.rows))

    def set_scale(self, scale: float) -> None:
        self.scale = scale
        self.redraw_all()

    def set_clip(self, clip: bool) -> None:
        self.clip = bool(clip)
        self.redraw_all()

    def set_sensitivity(self, sensitivity: float | None, units: str = "M/S") -> None:
        self.sensitivity = sensitivity
        self.units = units or "M/S"
        self.redraw_all()

    @property
    def calibrated(self) -> bool:
        return self.sensitivity is not None

    def set_spectrogram(self, on: bool) -> None:
        self.spectrogram = bool(on)
        for c in self.curves:
            c.setVisible(not self.spectrogram)
        for img in self._images.values():
            img.setVisible(self.spectrogram)
        self._spec_levels = None
        self.redraw_all()

    def set_band(self, fmin: float | None, fmax: float | None) -> None:
        """Frequency band shown in the spectrogram rows (None = 0 / Nyquist)."""
        self.band = (fmin, fmax)
        self._spec_levels = None
        if self.spectrogram:
            self.redraw_all()

    def set_spec_wlen(self, wlen: float) -> None:
        self.spec_wlen = wlen
        self._spec_levels = None
        if self.spectrogram:
            self.redraw_all()

    def band_text(self) -> str:
        if self.drum.fs is None:
            return ""
        lo, hi = self._band_limits()
        return f"{lo:g}–{hi:g} Hz"

    def _band_limits(self) -> tuple[float, float]:
        nyq = self.drum.fs / 2.0
        lo = self.band[0] if self.band[0] is not None else 0.0
        hi = self.band[1] if self.band[1] is not None else nyq
        return max(0.0, min(lo, nyq)), max(min(hi, nyq), 0.0)

    def add_trigger(self, t: float) -> None:
        self._trigger_times.append(t)
        self._trigger_times = self._trigger_times[-500:]
        self._draw_triggers()

    def _draw_triggers(self) -> None:
        d = self.drum
        xs, ys = [], []
        for t in self._trigger_times:
            if d.t0 <= t < d.t_end:
                r, x = d.time_to_row_x(t)
                xs.append(x)
                ys.append(r - 0.42)
        self.trigger_marks.setData(xs, ys)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        if hasattr(self, "_images") and not self.spectrogram:
            self.redraw_all()           # the physical scale depends on the row height

    # -------------------------------------------------------------- drawing
    def _rows_per_count(self) -> float:
        """Trace displacement (in row spacings) per count, from the physical scale."""
        vb = self.getPlotItem().getViewBox()
        row_px = max(vb.height(), 1.0) / (self.drum.rows + 0.8)
        sens = self.sensitivity or self.DEFAULT_SENSITIVITY
        um_per_count = 1.0e6 / sens                     # µm/s per count
        cm_per_count = um_per_count / max(self.scale, 1e-12)
        return cm_per_count * screen_px_per_cm(self) / row_px

    def refresh(self, now: float) -> None:
        d = self.drum
        if d.shifted:
            d.shifted = False
            self.left_axis.picture = None
            self.left_axis.update()
            self._redraw_selection()
            self._draw_triggers()
        if d.data is not None and d.dirty:
            if self.spectrogram:
                self._refresh_spectrogram(now)
            else:
                self._refresh_traces()
        row, x = d.time_to_row_x(now)
        if 0 <= row < d.rows:
            self.now_marker.setData([x, x], [row - 0.45, row + 0.45])

    def _refresh_traces(self) -> None:
        d = self.drum
        rows = sorted(d.dirty)
        d.dirty.clear()
        to_min = 1.0 / (d.fs * 60.0)
        gain = self._rows_per_count()
        for r in rows:
            y = d.row_data(r)
            idx, v = envelope(y, self.NBINS)
            finite = np.isfinite(v)
            if not finite.any():
                self.curves[r].setData([], [])
                continue
            v = (v - np.median(v[finite])) * gain
            if self.clip:
                np.clip(v, -0.5, 0.5, out=v)        # never invade the adjacent rows
            self.curves[r].setData(idx * to_min, r - v)

    # ---------------------------------------------------------- spectrogram
    def _refresh_spectrogram(self, now: float) -> None:
        d = self.drum
        last_row = d.rows - 1
        if (d.dirty == {last_row} and self._spec_levels is not None
                and now - self._spec_last < self.SPEC_MIN_INTERVAL):
            return                                   # throttle the current row
        rows = sorted(d.dirty)
        d.dirty.clear()
        self._spec_last = now
        results = {r: self._row_spectrogram(r) for r in rows}
        if self._spec_levels is None or len(rows) > d.rows // 2:
            vals = [db[np.isfinite(db)] for db, *_ in (v for v in results.values() if v)]
            vals = [v for v in vals if v.size]
            if vals:
                allv = np.concatenate(vals)
                if allv.size > 200000:
                    allv = allv[:: allv.size // 200000 + 1]
                lo, hi = np.percentile(allv, [5, 99.5])
                self._spec_levels = (lo, max(hi, lo + 1.0))
        if self._spec_levels is None:
            return
        lo, hi = self._spec_levels
        for r, res in results.items():
            img = self._images.get(r)
            if res is None:
                if img is not None:
                    img.clear()
                continue
            db, x0, width = res
            norm = np.clip((db - lo) / (hi - lo), 0.0, 1.0)
            idx = np.nan_to_num(norm * 255.0, nan=0.0).astype(np.uint8)
            rgba = self._lut[idx]
            rgba[..., 3] = np.where(np.isfinite(db), 255, 0)
            if img is None:
                img = pg.ImageItem(axisOrder="row-major")
                img.setZValue(-5)
                self.addItem(img)
                self._images[r] = img
            img.setImage(rgba, autoLevels=False)
            img.setRect(QRectF(x0, r - 0.47, width, 0.94))   # thin gap between rows
            img.setVisible(True)

    def _row_spectrogram(self, r: int):
        """dB image of row r: shape (n_freq, n_time), highest frequency first."""
        d = self.drum
        y = d.raw[r * d.row_n:(r + 1) * d.row_n]
        fs = d.fs
        nper = max(16, int(round(self.spec_wlen * fs)))
        step = max(1, nper // 2)
        if len(y) < nper or not np.isfinite(y).any():
            return None
        frames = sliding_window_view(y, nper)[::step]
        valid = np.isfinite(frames).all(axis=1)
        freqs = np.fft.rfftfreq(nper, 1.0 / fs)
        lo, hi = self._band_limits()
        sel = (freqs >= lo) & (freqs <= hi)
        if sel.sum() < 2:
            sel = np.ones_like(freqs, dtype=bool)
        db = np.full((len(frames), int(sel.sum())), np.nan, dtype=np.float32)
        if valid.any():
            fr = frames[valid].astype(np.float64)
            fr -= fr.mean(axis=1, keepdims=True)
            fr *= np.hanning(nper)
            p = np.abs(np.fft.rfft(fr, axis=1)[:, sel]) ** 2
            db[valid] = 10.0 * np.log10(p + 1e-20)
        x0 = (nper / 2.0 - step / 2.0) / fs / 60.0
        width = len(frames) * step / fs / 60.0
        return db.T[::-1].copy(), x0, width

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
