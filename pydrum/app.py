"""pyDrum main window."""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time

import pyqtgraph as pg
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont, QFontMetrics, QKeySequence, QShortcut
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QMainWindow, QSizePolicy,
                               QVBoxLayout, QWidget)

from . import __version__
from .buffer import DrumBuffer, StreamFilter
from .config import parse_args
from .helicorder import HelicorderWidget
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
        # Compact header: optional map on the left, channel name (font fitted to the
        # window) and, right below it, connection status and latency.
        header = QHBoxLayout()
        header.setContentsMargins(8, 4, 8, 4)
        header.setSpacing(10)
        self.map = None
        has_coords = args.lat is not None and args.lon is not None
        if not args.no_map and (has_coords or args.fdsn):
            self.map = StationMap(args.tile_url, args.map_zoom, sid.sta)
            self.map.setVisible(False)          # shown once coordinates are known
            header.addWidget(self.map, 0, Qt.AlignmentFlag.AlignTop)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.lbl_channel = QLabel(sid.seed_id)
        self.lbl_channel.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_channel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.lbl_status = ElidedLabel()
        titles.addWidget(self.lbl_channel)
        titles.addWidget(self.lbl_status)
        titles.addStretch(1)
        header.addLayout(titles, 1)

        # -------------------------------------------------------------- helicorder
        self.heli = HelicorderWidget(self.drum, args.scale, args.clip, args.color_list,
                                     args.grid_minutes)
        self.heli.selected.connect(self.open_local)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(header)
        lay.addWidget(self.heli, 1)
        hint = ElidedLabel("  click two points: zoom  ·  right click / Esc: cancel selection")
        hint.setStyleSheet("color:#888; font-size:10px; padding:2px")
        lay.addWidget(hint)
        self.setCentralWidget(central)
        QShortcut(QKeySequence("Escape"), self, activated=self.heli.cancel_pick)

        if self.filter.active:
            log.info("Filter: %s", self.filter.describe())
        self._map_ready = False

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
                try:
                    y = self.filter.process(t0, fs, x)
                except ValueError as exc:      # e.g. band above Nyquist
                    log.error("Filter not applicable (%s): disabled", exc)
                    self.filter.set_spec("")
                    y = x
                self.drum.insert(t0, fs, x, now, filtered=y)
        except queue.Empty:
            pass
        self.drum.advance_to(now)
        self.heli.refresh(now)

        status = self.source.status
        if self.drum.latest is not None:
            lat = now - self.drum.latest
            status += f" · latency {lat:.0f} s"
            color = "#2e7d32" if lat < 30 else ("#ef6c00" if lat < 300 else "#c62828")
        else:
            color = "#c62828"
        self.lbl_status.setText(status)
        self.lbl_status.setStyleSheet(f"color:{color}")

        if not self._coords_set and "coords" in self._coords and self.map is not None:
            self.map.set_position(*self._coords["coords"])
            self._coords_set = True
            self._map_ready = True
            self._fit_header()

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
        else:
            # new zoom window: place it exactly over this instance's window
            self.zoom.setGeometry(self.geometry())
        self.zoom.closed.connect(self._zoom_closed)
        self.zoom.mode_changed.connect(self._zoom_mode_changed)
        self.zoom.view_changed.connect(self._zoom_view_changed)
        self.zoom.show()
        self.zoom.raise_()
        if geom is None:
            self._cover_later(self.zoom)
        self.heli.set_region(self.zoom.stack[-1])

    def _cover_zoom(self, z, final: bool = False) -> None:
        """Make the zoom window cover this instance's main window exactly."""
        if z is not self.zoom or not self.isVisible():
            return                      # closed, replaced, or main window hidden
        g = self.geometry()
        if z.geometry() != g:
            if final:
                log.warning("zoom window not placed exactly: wanted %s, got %s", g, z.geometry())
            z.setGeometry(g)

    def _cover_later(self, z) -> None:
        """The window manager may move or resize a new window after it is mapped
        (decorations, placement policy), so repeat the placement shortly after show()."""
        for ms, final in ((50, False), (200, False), (500, True)):
            QTimer.singleShot(ms, lambda z=z, final=final: self._cover_zoom(z, final))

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

    def _filter_desc(self) -> str:
        return self.filter.describe() if self.filter.active else ""

    # -------------------------------------------------------------- layout
    def _fit_header(self) -> None:
        """Scale the header to the window: channel font fitted to the free width
        (and limited by the window height), map size proportional to the height."""
        w, h = max(self.width(), 1), max(self.height(), 1)
        avail = w - 16
        if self.map is not None:
            map_h = int(min(150, max(60, 0.16 * h)))
            map_w = int(map_h * 1.5)
            show = self._map_ready and w >= 3 * map_w
            self.map.setFixedSize(map_w, map_h)
            self.map.setVisible(show)
            if show:
                avail -= map_w + 10
        f = QFont()
        f.setBold(True)
        f.setPixelSize(100)
        ref = QFontMetrics(f).horizontalAdvance(self.lbl_channel.text()) or 1
        px = int(100 * avail * 0.95 / ref)                 # fit the width
        px = max(10, min(px, int(0.07 * h), 64))           # and the window height
        f.setPixelSize(px)
        self.lbl_channel.setFont(f)
        self.lbl_channel.setFixedHeight(QFontMetrics(f).height())
        fs = QFont()
        fs.setPixelSize(max(10, min(14, int(px * 0.4))))
        self.lbl_status.setFont(fs)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._fit_header()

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
