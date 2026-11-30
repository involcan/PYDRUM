"""Zoom window: normalized seismogram or spectrogram.

Inside the window you can zoom further with two clicks; the intervals form a
stack and the "Back" button returns to the previous level.
"""

from __future__ import annotations

import math

import numpy as np
import pyqtgraph as pg
from PySide6.QtCore import QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QStackedWidget,
                               QVBoxLayout, QWidget)
from scipy import signal

from .helicorder import utc
from .widgets import ElidedLabel

TRACE, SPEC = "trace", "spectrogram"
MIN_SPAN = 0.2       # minimum zoom span, in seconds

# tick spacings (s) for the absolute time axis
_TICK_STEPS = (0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 20, 30, 60, 120, 300, 600,
               900, 1200, 1800, 3600, 7200, 10800, 21600, 43200, 86400)


class UtcTimeAxis(pg.AxisItem):
    """Bottom axis showing absolute UTC time.

    The plot keeps x in seconds from `t1` (large epoch values would lose precision
    in the drawing); the axis adds `t1` back, places the ticks on round times
    and writes them as HH:MM[:SS[.ff]], with the date where it changes.
    """

    def __init__(self, **kw):
        super().__init__("bottom", **kw)
        self.t1 = 0.0

    def set_origin(self, t1: float) -> None:
        self.t1 = t1
        self.picture = None
        self.update()

    def tickValues(self, minVal, maxVal, size):  # noqa: N802
        span = maxVal - minVal
        if span <= 0:
            return []
        target = max(2, int(size / 110))                 # about one label every 110 px
        step = next((s for s in _TICK_STEPS if span / s <= target), _TICK_STEPS[-1])
        minor = next((s for s in reversed(_TICK_STEPS) if s < step and step / s in (2, 4, 5, 6)),
                     step / 5)
        out = []
        for st in (step, minor):
            a = math.ceil((self.t1 + minVal) / st - 1e-9) * st
            vals, t = [], a
            while t <= self.t1 + maxVal + 1e-9 and len(vals) < 500:
                vals.append(t - self.t1)
                t = round((t + st) / st) * st if st >= 1 else t + st
            out.append((st, vals))
        self._step = step
        return out

    def tickStrings(self, values, scale, spacing):  # noqa: N802
        step = getattr(self, "_step", spacing)
        if spacing != step:
            return ["" for _ in values]
        fmt = "%H:%M" if step >= 60 else "%H:%M:%S"
        out, prev_day = [], None
        for v in values:
            d = utc(self.t1 + v)
            text = d.strftime(fmt)
            if step < 1:
                text += f".{d.microsecond // 10000:02d}" if step < 0.1 else f".{d.microsecond // 100000}"
            if prev_day is not None and d.date() != prev_day:
                text = d.strftime("%d ") + text           # day changes inside the window
            prev_day = d.date()
            out.append(text)
        return out


class ZoomWindow(QWidget):
    closed = Signal(bool)          # True if closed by the user (to be broadcast)
    mode_changed = Signal(str)     # mode change requested by the user
    view_changed = Signal(object)  # new interval stack chosen by the user

    def __init__(self, title: str, stack, fetch, mode: str = TRACE, filter_desc=lambda: "",
                 parent=None):
        super().__init__(parent, Qt.WindowType.Window)
        self.title = title
        self.stack: list[tuple[float, float]] = [tuple(x) for x in stack]
        self.fetch = fetch            # callable(t1, t2) -> (tstart, fs, data, latest) | None
        self.filter_desc = filter_desc
        self.mode = mode if mode in (TRACE, SPEC) else TRACE
        self._silent = False
        self._complete = False
        self._first: float | None = None
        self._first_lines = []
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.resize(1000, 480)

        self.head = ElidedLabel()
        hf = self.head.font()
        hf.setBold(True)
        self.head.setFont(hf)
        self.lbl_level = QLabel()
        self.lbl_level.setStyleSheet("color:#9c00b8; font-weight:bold")
        self.info = ElidedLabel("")
        self.info.setStyleSheet("color:#555")
        self.btn_back = QPushButton("◀ Back  [⌫]")
        self.btn_back.clicked.connect(self._back_by_user)
        self.btn_mode = QPushButton()
        self.btn_mode.clicked.connect(self._toggle_by_user)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.close)
        # two header rows, so the window can be made narrow
        row1 = QHBoxLayout()
        row1.addWidget(self.head, 1)
        row1.addWidget(self.lbl_level)
        row2 = QHBoxLayout()
        row2.addWidget(self.info, 1)
        row2.addWidget(self.btn_back)
        row2.addWidget(self.btn_mode)
        row2.addWidget(btn_close)
        top = QVBoxLayout()
        top.setSpacing(2)
        top.addLayout(row1)
        top.addLayout(row2)

        font = QFont("DejaVu Sans Mono")
        font.setPointSize(9)
        self.trace_axis, self.spec_axis = UtcTimeAxis(), UtcTimeAxis()
        self.trace_plot = pg.PlotWidget(background="w", axisItems={"bottom": self.trace_axis})
        self.trace_curve = self.trace_plot.plot(pen=pg.mkPen("#0d47a1", width=1), connect="finite")
        self.spec_plot = pg.PlotWidget(background="w", axisItems={"bottom": self.spec_axis})
        self.spec_img = pg.ImageItem(axisOrder="row-major")
        self.spec_img.setColorMap(pg.colormap.get("viridis"))
        self.spec_plot.addItem(self.spec_img)
        for pw, ylab in ((self.trace_plot, "normalized amplitude"), (self.spec_plot, "frequency [Hz]")):
            pi = pw.getPlotItem()
            pi.setLabel("left", ylab)
            pi.showGrid(x=True, y=True, alpha=0.2)
            pi.setMenuEnabled(False)
            pi.hideButtons()
            pi.setContentsMargins(0, 4, 12, 0)   # keep a right margin
            pi.getViewBox().setMouseEnabled(False, False)
            for ax in ("left", "bottom"):
                pi.getAxis(ax).setTickFont(font)
            pw.scene().sigMouseClicked.connect(lambda ev, pw=pw: self._on_click(ev, pw))
            pw.setCursor(Qt.CursorShape.CrossCursor)
        self.trace_plot.setYRange(-1.05, 1.05, padding=0)
        self.stack_w = QStackedWidget()
        self.stack_w.addWidget(self.trace_plot)
        self.stack_w.addWidget(self.spec_plot)

        hint = ElidedLabel("click two points: zoom  ·  Back / Backspace: previous zoom  ·  "
                      "right click: cancel selection  ·  S: seismogram/spectrogram  ·  Esc: close")
        hint.setStyleSheet("color:#888; font-size:10px")

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 4)
        lay.addLayout(top)
        lay.addWidget(self.stack_w, 1)
        lay.addWidget(hint)

        QShortcut(QKeySequence("Escape"), self, activated=self.close)
        QShortcut(QKeySequence("S"), self, activated=self._toggle_by_user)
        QShortcut(QKeySequence("Backspace"), self, activated=self._back_by_user)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._maybe_reload)
        self.set_stack(self.stack)
        self.set_mode(self.mode)

    # -------------------------------------------------------------- interval
    @property
    def t1(self) -> float:
        return self.stack[-1][0]

    @property
    def t2(self) -> float:
        return self.stack[-1][1]

    def set_stack(self, stack) -> None:
        """Set the interval stack (also on remote request)."""
        self.stack = [tuple(x) for x in stack] or self.stack
        self._cancel_pick()
        t1, t2 = self.t1, self.t2
        level = len(self.stack)
        self.lbl_level.setText(f"[zoom {level}]" if level > 1 else "")
        self.head.setText(f"{self.title}   {utc(t1):%Y-%m-%d %H:%M:%S.%f}"[:-3]
                          + f" → {utc(t2):%H:%M:%S.%f}"[:-3] + f" UTC   ({t2 - t1:.2f} s)")
        self.setWindowTitle(f"pyDrum zoom – {self.title} – {utc(t1):%Y-%m-%d %H:%M:%S}")
        self.btn_back.setEnabled(level > 1)
        for pw in (self.trace_plot, self.spec_plot):
            pw.getPlotItem().setLabel("bottom", f"UTC  {utc(t1):%Y-%m-%d}")
        for ax in (self.trace_axis, self.spec_axis):
            ax.set_origin(t1)
        self._complete = False
        self.reload()
        self._timer.start(2000)

    def _push_by_user(self, t1: float, t2: float) -> None:
        self.set_stack(self.stack + [(t1, t2)])
        self.view_changed.emit(list(self.stack))

    def _back_by_user(self) -> None:
        if len(self.stack) > 1:
            self.set_stack(self.stack[:-1])
            self.view_changed.emit(list(self.stack))

    # -------------------------------------------------------------- selection
    def _cancel_pick(self) -> None:
        self._first = None
        for pw, line in self._first_lines:
            pw.removeItem(line)
        self._first_lines = []

    def _on_click(self, ev, pw) -> None:
        if ev.button() == Qt.MouseButton.RightButton:
            self._cancel_pick()
            ev.accept()
            return
        if ev.button() != Qt.MouseButton.LeftButton or ev.double():
            return
        vb = pw.getPlotItem().getViewBox()
        if not vb.sceneBoundingRect().contains(ev.scenePos()):
            return
        ev.accept()
        x = vb.mapSceneToView(ev.scenePos()).x()
        t = self.t1 + min(max(x, 0.0), self.t2 - self.t1)
        if self._first is None:
            self._first = t
            for p in (self.trace_plot, self.spec_plot):
                line = pg.InfiniteLine(pos=t - self.t1, angle=90,
                                       pen=pg.mkPen("#d500f9", width=2))
                p.addItem(line)
                self._first_lines.append((p, line))
        else:
            a, b = sorted((self._first, t))
            self._cancel_pick()
            if b - a >= MIN_SPAN:
                self._push_by_user(a, b)

    # ------------------------------------------------------------------ data
    def _maybe_reload(self) -> None:
        if self._complete:
            self._timer.stop()
        else:
            self.reload()

    def reload(self) -> None:
        span = self.t2 - self.t1
        res = self.fetch(self.t1, self.t2)
        if res is None:
            self.info.setText("data not available")
            return
        ts, fs, y, latest = res
        self._complete = latest is not None and latest >= self.t2
        t = ts - self.t1 + np.arange(len(y)) / fs
        finite = np.isfinite(y)
        if finite.sum() < 2:
            self.info.setText("data not available")
            self.trace_curve.setData([], [])
            return
        yd = y - np.mean(y[finite])
        peak = np.max(np.abs(yd[finite]))
        yn = yd / peak if peak > 0 else yd
        self.trace_curve.setData(t, yn)
        self.trace_plot.setXRange(0, span, padding=0)
        flt = self.filter_desc()
        self.info.setText(f"peak {peak:.4g}  ·  fs {fs:g} Hz" + (f"  ·  {flt}" if flt else ""))

        # spectrogram (gaps are set to zero)
        z = np.where(finite, yd, 0.0)
        n = len(z)
        if n < 16:
            self.spec_img.clear()
            return
        nper = int(2 ** np.clip(round(np.log2(max(n / 60, 16))), 5, 11))
        nper = min(nper, n)
        f, tt, sxx = signal.spectrogram(z, fs=fs, nperseg=nper, noverlap=int(nper * 0.9),
                                        detrend="linear", scaling="density")
        db = 10 * np.log10(sxx + 1e-20)
        ok = db[np.isfinite(db)]
        lo, hi = np.percentile(ok, [5, 99.7]) if ok.size else (0, 1)
        self.spec_img.setImage(db, levels=(lo, hi))
        dt = tt[1] - tt[0] if len(tt) > 1 else nper / fs
        x0 = ts - self.t1 + tt[0] - dt / 2
        self.spec_img.setRect(QRectF(x0, 0, dt * len(tt), fs / 2))
        self.spec_plot.setXRange(0, span, padding=0)
        self.spec_plot.setYRange(0, fs / 2, padding=0)

    # ------------------------------------------------------------------ mode
    def set_mode(self, mode: str) -> None:
        self.mode = mode if mode in (TRACE, SPEC) else TRACE
        self.stack_w.setCurrentIndex(0 if self.mode == TRACE else 1)
        self.btn_mode.setText("Spectrogram  [S]" if self.mode == TRACE else "Seismogram  [S]")

    def _toggle_by_user(self) -> None:
        self.set_mode(SPEC if self.mode == TRACE else TRACE)
        self.mode_changed.emit(self.mode)

    # --------------------------------------------------------------- closing
    def close_silently(self) -> None:
        self._silent = True
        self.close()

    def closeEvent(self, ev) -> None:
        self._timer.stop()
        self.closed.emit(not self._silent)
        super().closeEvent(ev)
