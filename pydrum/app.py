"""pyDrum main window."""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time

import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QComboBox, QDoubleSpinBox, QGridLayout,
                               QGroupBox, QHBoxLayout, QLabel, QMainWindow, QMessageBox,
                               QPushButton, QVBoxLayout, QWidget)

from . import __version__
from .buffer import DrumBuffer, StreamFilter
from .config import parse_args
from .helicorder import HelicorderWidget, utc
from .mapwidget import StationMap
from .widgets import ElidedLabel
from .sources import DemoSource, SeedLinkSource
from .sync import UdpSync
from .zoom import TRACE, ZoomWindow

log = logging.getLogger("pydrum")


def lookup_coordinates(fdsn: str, sid, out: dict) -> None:
    """Look up lat/lon from the FDSN service (runs in a thread)."""
    try:
        from obspy.clients.fdsn import Client
        inv = Client(fdsn, timeout=20).get_stations(
            network=sid.net, station=sid.sta, location=sid.loc or "--", channel=sid.cha,
            level="channel")
        ch = inv[0][0][0]
        out["coords"] = (ch.latitude, ch.longitude)
        log.info("Coordinates from %s: %.4f %.4f", fdsn, ch.latitude, ch.longitude)
    except Exception as exc:  # noqa: BLE001
        log.warning("FDSN coordinates not available (%s): %s", fdsn, exc)


class MainWindow(QMainWindow):
    def __init__(self, args):
        super().__init__()
        self.args = args
        sid = args.stream_id
        self.title = sid.seed_id
        self.setWindowTitle(f"pyDrum – {sid.seed_id}" + (f" – {args.area}" if args.area else ""))
        self.resize(1400, 900)

        now = time.time()
        self.drum = DrumBuffer(args.rows, args.minutes, now)
        self.filter = StreamFilter(args.filter)
        backfill = None if args.no_backfill else args.rows * args.minutes * 60
        if args.demo:
            self.source = DemoSource(sid, backfill)
        else:
            self.source = SeedLinkSource(sid, args.server, backfill)

        # ---------------------------------------------------------------- header
        header = QHBoxLayout()
        header.setContentsMargins(8, 6, 8, 2)
        self.map = None
        if not args.no_map:
            self.map = StationMap(args.tile_url, args.map_zoom, sid.sta)
            self.map.setFixedSize(230, 150)
            header.addWidget(self.map)
        titles = QVBoxLayout()
        self.lbl_channel = ElidedLabel(sid.seed_id)
        f = QFont()
        f.setPointSize(26)
        f.setBold(True)
        self.lbl_channel.setFont(f)
        self.lbl_area = ElidedLabel(args.area)
        f2 = QFont()
        f2.setPointSize(18)
        self.lbl_area.setFont(f2)
        self.lbl_area.setStyleSheet("color:#1a3c6e")
        self.lbl_info = ElidedLabel()
        self.lbl_info.setStyleSheet("color:#555")
        titles.addStretch(1)
        titles.addWidget(self.lbl_channel)
        titles.addWidget(self.lbl_area)
        titles.addWidget(self.lbl_info)
        titles.addStretch(1)
        header.addSpacing(12)
        header.addLayout(titles, 1)
        self.filter_box = self._build_filter_panel()
        header.addWidget(self.filter_box)
        self._filter_index = header.indexOf(self.filter_box)
        header.addSpacing(12)
        self.lbl_clock = ElidedLabel()
        f3 = QFont("DejaVu Sans Mono")
        f3.setPointSize(16)
        self.lbl_clock.setFont(f3)
        self.lbl_clock.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lbl_status = ElidedLabel()
        self.lbl_status.setAlignment(Qt.AlignmentFlag.AlignRight)
        right = QVBoxLayout()
        right.addStretch(1)
        right.addWidget(self.lbl_clock)
        right.addWidget(self.lbl_status)
        right.addStretch(1)
        header.addLayout(right, 0)

        # -------------------------------------------------------------- helicorder
        self.heli = HelicorderWidget(self.drum, args.scale, args.clip, args.color_list,
                                     args.grid_minutes)
        self.heli.selected.connect(self.open_local)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(header)
        # second header row, used for the filter panel when the window is narrow
        self.header, self.header2 = header, QHBoxLayout()
        self.header2.setContentsMargins(8, 0, 8, 4)
        lay.addLayout(self.header2)
        lay.addWidget(self.heli, 1)
        hint = ElidedLabel("  click two points: zoom  ·  right click / Esc: cancel selection")
        hint.setStyleSheet("color:#888; font-size:10px; padding:2px")
        lay.addWidget(hint)
        self.setCentralWidget(central)
        QShortcut(QKeySequence("Escape"), self, activated=self.heli.cancel_pick)

        self._update_info()
        self._compact = False

        # ---------------------------------------------------------- coordinates
        self._coords: dict = {}
        if args.lat is not None and args.lon is not None:
            self._coords["coords"] = (args.lat, args.lon)
        elif args.fdsn and self.map is not None:
            threading.Thread(target=lookup_coordinates, args=(args.fdsn, sid, self._coords),
                             daemon=True).start()
        self._coords_set = False

        # ------------------------------------------------------------------ sync
        self.zoom: ZoomWindow | None = None
        self.sync = None
        if not args.no_sync:
            self.sync = UdpSync(args.udp_port, args.broadcast, args.group,
                                args.sync_interval, args.close_repeat, self)
            if self.sync.ok:
                self.sync.state_received.connect(self.apply_remote_state)
            else:
                self.sync = None

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)
        self.source.start()
        self.tick()

    # ----------------------------------------------------------------- loop
    def tick(self) -> None:
        now = time.time()
        q = self.source.queue
        deadline = time.perf_counter() + 0.2      # do not freeze the GUI during backfill
        try:
            while time.perf_counter() < deadline:
                t0, fs, x = q.get_nowait()
                if self.drum.fs is None and self.filter.active:
                    err = StreamFilter.validate(self.filter.spec, fs)
                    if err:
                        log.warning("Filter %s not applicable at fs=%g Hz (%s): disabled",
                                    self.filter.spec, fs, err)
                        self.filter.set_spec("")
                        self._set_filter_controls("")
                        self._update_info()
                try:
                    y = self.filter.process(t0, fs, x)
                except ValueError as exc:      # e.g. band above Nyquist
                    log.error("Filter not applicable (%s): disabled", exc)
                    self._set_filter_controls("")
                    self.apply_filter("")
                    y = x
                self.drum.insert(t0, fs, x, now, filtered=y)
        except queue.Empty:
            pass
        self.drum.advance_to(now)
        self.heli.refresh(now)

        self.lbl_clock.setText(utc(now).strftime("%H:%M:%S UTC" if self._compact
                                                 else "%Y-%m-%d  %H:%M:%S UTC"))
        status = self.source.status
        if self.drum.latest is not None:
            lat = now - self.drum.latest
            status += f" · latency {lat:.0f} s"
            color = "#2e7d32" if lat < 30 else ("#ef6c00" if lat < 300 else "#c62828")
        else:
            color = "#c62828"
        if self.sync is not None:
            status += " · " + self.sync.status_text()
        elif self.args.no_sync:
            status += " · sync: off"
        else:
            status += " · UDP sync not active"
        self.lbl_status.setText(status)
        self.lbl_status.setStyleSheet(f"color:{color}")

        if not self._coords_set and "coords" in self._coords and self.map is not None:
            self.map.set_position(*self._coords["coords"])
            self._coords_set = True

    # ----------------------------------------------------------------- zoom
    def _fetch(self, t1: float, t2: float):
        res = self.drum.slice(t1, t2)
        if res is None:
            return None
        ts, y = res
        return ts, self.drum.fs, y, self.drum.latest

    def _show_zoom(self, stack, mode: str) -> None:
        geom = None
        if self.zoom is not None:
            geom = self.zoom.geometry()
            self.zoom.close_silently()
        self.zoom = ZoomWindow(self.title + (f" – {self.args.area}" if self.args.area else ""),
                               stack, self._fetch, mode, filter_desc=self._filter_desc)
        if geom is not None:
            self.zoom.setGeometry(geom)
        self.zoom.closed.connect(self._zoom_closed)
        self.zoom.mode_changed.connect(self._zoom_mode_changed)
        self.zoom.view_changed.connect(self._zoom_view_changed)
        self.zoom.show()
        self.zoom.raise_()
        self.heli.set_region(self.zoom.stack[-1])

    def _publish(self) -> None:
        if self.sync is None:
            return
        if self.zoom is None:
            self.sync.publish(False, [], self.sync.state.mode)
        else:
            self.sync.publish(True, self.zoom.stack, self.zoom.mode)

    def open_local(self, t1: float, t2: float) -> None:
        mode = self.zoom.mode if self.zoom is not None else TRACE
        self._show_zoom([(t1, t2)], mode)
        self._publish()

    def apply_remote_state(self, st) -> None:
        """Apply the state received from another pyDrum (without retransmitting it)."""
        if not st.open:
            if self.zoom is not None:
                self.zoom.close_silently()
            return
        stack = [tuple(x) for x in st.stack]
        if self.zoom is None:
            self._show_zoom(stack, st.mode)
            return
        if [tuple(x) for x in self.zoom.stack] != stack:
            self.zoom.set_stack(stack)
            self.heli.set_region(stack[-1])
        if self.zoom.mode != st.mode:
            self.zoom.set_mode(st.mode)

    def _zoom_view_changed(self, stack) -> None:
        self.heli.set_region(stack[-1])
        self._publish()

    def _zoom_closed(self, by_user: bool) -> None:
        if self.sender() is self.zoom:
            self.zoom = None
            self.heli.set_region(None)
        if by_user:
            self._publish()

    def _zoom_mode_changed(self, mode: str) -> None:
        self._publish()

    # --------------------------------------------------------------- filter
    FILTER_KINDS = [("No filter", ""), ("Band-pass", "bp"),
                    ("High-pass", "hp"), ("Low-pass", "lp")]

    def _build_filter_panel(self) -> QGroupBox:
        box = QGroupBox("Real-time filter")
        g = QGridLayout(box)
        g.setContentsMargins(8, 4, 8, 6)
        self.cmb_filter = QComboBox()
        for label, _ in self.FILTER_KINDS:
            self.cmb_filter.addItem(label)
        self.sp_f1 = QDoubleSpinBox()
        self.sp_f2 = QDoubleSpinBox()
        for sp, v in ((self.sp_f1, 1.0), (self.sp_f2, 10.0)):
            sp.setDecimals(3)
            sp.setRange(0.001, 1000.0)
            sp.setSingleStep(0.5)
            sp.setSuffix(" Hz")
            sp.setValue(v)
            sp.setKeyboardTracking(False)
            sp.lineEdit().returnPressed.connect(self._apply_from_controls)
        self.lbl_f1, self.lbl_f2 = QLabel("f1"), QLabel("f2")
        btn = QPushButton("Apply")
        btn.clicked.connect(self._apply_from_controls)
        self.cmb_filter.currentIndexChanged.connect(self._filter_kind_changed)
        g.addWidget(self.cmb_filter, 0, 0, 1, 2)
        g.addWidget(btn, 0, 2, 1, 2)
        g.addWidget(self.lbl_f1, 1, 0)
        g.addWidget(self.sp_f1, 1, 1)
        g.addWidget(self.lbl_f2, 1, 2)
        g.addWidget(self.sp_f2, 1, 3)
        self._set_filter_controls(self.args.filter)
        return box

    def _set_filter_controls(self, spec: str) -> None:
        p = spec.strip().lower().split(":") if spec else [""]
        kinds = [k for _, k in self.FILTER_KINDS]
        idx = kinds.index(p[0]) if p[0] in kinds else 0
        self.cmb_filter.blockSignals(True)
        self.cmb_filter.setCurrentIndex(idx)
        self.cmb_filter.blockSignals(False)
        try:
            if p[0] == "bp" and len(p) == 3:
                self.sp_f1.setValue(float(p[1]))
                self.sp_f2.setValue(float(p[2]))
            elif p[0] == "hp" and len(p) == 2:
                self.sp_f1.setValue(float(p[1]))
            elif p[0] == "lp" and len(p) == 2:
                self.sp_f2.setValue(float(p[1]))
        except ValueError:
            pass
        self._filter_kind_changed(apply=False)

    def _filter_kind_changed(self, *_, apply: bool = True) -> None:
        kind = self.FILTER_KINDS[self.cmb_filter.currentIndex()][1]
        self.sp_f1.setEnabled(kind in ("bp", "hp"))
        self.lbl_f1.setEnabled(kind in ("bp", "hp"))
        self.sp_f2.setEnabled(kind in ("bp", "lp"))
        self.lbl_f2.setEnabled(kind in ("bp", "lp"))
        if apply and kind == "":
            self.apply_filter("")

    def _apply_from_controls(self) -> None:
        kind = self.FILTER_KINDS[self.cmb_filter.currentIndex()][1]
        f1, f2 = self.sp_f1.value(), self.sp_f2.value()
        spec = {"": "", "bp": f"bp:{f1:g}:{f2:g}", "hp": f"hp:{f1:g}", "lp": f"lp:{f2:g}"}[kind]
        self.apply_filter(spec)

    def apply_filter(self, spec: str) -> None:
        err = StreamFilter.validate(spec, self.drum.fs)
        if err:
            QMessageBox.warning(self, "Invalid filter", err)
            return
        if spec == self.filter.spec and spec:
            return
        t = time.perf_counter()
        self.filter.set_spec(spec)
        self.drum.refilter(self.filter)
        log.info("Filter: %s (recomputed in %.2f s)", self.filter.describe(), time.perf_counter() - t)
        self.heli.refresh(time.time())
        self._update_info()
        if self.zoom is not None:
            self.zoom.reload()

    def _filter_desc(self) -> str:
        return self.filter.describe() if self.filter.active else ""

    def _update_info(self) -> None:
        a = self.args
        src = "demo" if a.demo else f"SeedLink {a.server}"
        self.lbl_info.setText(f"{src} · {a.rows} traces × {a.minutes:g} min · "
                              f"scale {a.scale:g} · {self.filter.describe()}")

    # -------------------------------------------------------------- layout
    MAP_MIN_WIDTH = 1000      # below this window width the map is hidden
    COMPACT_WIDTH = 800       # below this width: filter panel on its own row, clock time only

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        w = self.width()
        if self.map is not None:
            self.map.setVisible(w >= self.MAP_MIN_WIDTH)
        compact = w < self.COMPACT_WIDTH
        if compact != self._compact:
            self._compact = compact
            if compact:
                self.header.removeWidget(self.filter_box)
                self.header2.addWidget(self.filter_box)
                self.header2.addStretch(1)
            else:
                self.header2.removeWidget(self.filter_box)
                while self.header2.count():      # drop the stretch
                    self.header2.takeAt(0)
                self.header.insertWidget(self._filter_index, self.filter_box)
            self.tick()

    def closeEvent(self, ev) -> None:
        self.source.stop()
        if self.zoom is not None:
            self.zoom.close_silently()
        super().closeEvent(ev)


def main(argv=None) -> None:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if args.verbose:
        logging.getLogger("pydrum").setLevel(logging.DEBUG)
    pg.setConfigOptions(antialias=False, background="w", foreground="k")
    app = QApplication(sys.argv[:1])
    app.setApplicationName("pyDrum")
    app.setApplicationVersion(__version__)
    win = MainWindow(args)
    win.show()
    sys.exit(app.exec())
