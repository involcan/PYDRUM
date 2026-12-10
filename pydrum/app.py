"""pyDrum main window."""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time

import pyqtgraph as pg
from PySide6.QtCore import QObject, QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QKeySequence, QPalette, QShortcut
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QMainWindow, QSizePolicy,
                               QToolButton, QToolTip, QVBoxLayout, QWidget)

from . import __version__
from .alarm import Chirp, StaLta
from .buffer import DrumBuffer, StreamFilter
from .config import parse_args
from .helicorder import HelicorderWidget, utc
from .mapwidget import StationMap
from .panel import DEMO_SERVER, ControlPanel, spec_to_band
from .sources import DemoSource, SeedLinkSource
from .stationinfo import StationMeta, lookup_station, seedlink_streams
from .sync import UdpSync
from .widgets import AlarmIndicator, ElidedLabel
from .zoom import SPEC, TRACE, ZoomWindow

log = logging.getLogger("pydrum")

DEMO_STREAMS = {("XX", "DEMO", "", "HHZ"): None, ("XX", "DEMO", "", "EHZ"): None,
                ("XX", "DEMO2", "00", "HHZ"): None}


class _Bridge(QObject):
    """Delivers results of worker threads to the GUI thread."""
    streams_loaded = Signal(str, object, object, str)     # server, streams, stations, error
    meta_loaded = Signal(int, object)                     # stream generation, StationMeta


class MainWindow(QMainWindow):
    def __init__(self, args):
        super().__init__()
        self.args = args
        self.interactive = bool(args.interactive)
        self.resize(1400, 900)

        self.filter = StreamFilter(args.filter)
        self.alarm = StaLta(args.sta_len, args.lta_len, args.sta_lta, args.filter)
        self.alarm_on = bool(args.alarm)
        self._chirp: Chirp | None = None
        self._last_alarm: float | None = None
        self._ring = QTimer(self)                 # repeats the chirp while STA/LTA > threshold
        self._ring.setInterval(1000)
        self._ring.timeout.connect(self._ring_tick)
        self.source = None
        self.drum: DrumBuffer | None = None
        self.heli: HelicorderWidget | None = None
        self.server: str | None = None
        self.sid = None
        self.title = "pyDrum"
        self._gen = 0                       # stream generation (discard stale results)
        self._bridge = _Bridge()
        self._bridge.streams_loaded.connect(self._on_streams_loaded)
        self._bridge.meta_loaded.connect(self._on_meta_loaded)

        # ---------------------------------------------------------------- header
        # Compact header: optional map on the left, channel name (font fitted to the
        # window) and, right below it, connection status and latency.
        header = QHBoxLayout()
        header.setContentsMargins(8, 4, 8, 4)
        header.setSpacing(10)
        self.map = None
        if not args.no_map:
            self.map = StationMap(args.tile_url, args.map_zoom, "")
            self.map.setVisible(False)          # shown once coordinates are known
            header.addWidget(self.map, 0, Qt.AlignmentFlag.AlignTop)
        self._map_ready = False
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.lbl_channel = QLabel("pyDrum")
        self.lbl_channel.setTextFormat(Qt.TextFormat.PlainText)
        self.lbl_channel.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.lbl_status = ElidedLabel()
        titles.addWidget(self.lbl_channel)
        titles.addWidget(self.lbl_status)
        titles.addStretch(1)
        header.addLayout(titles, 1)
        self.alarm_icon = AlarmIndicator()
        header.addWidget(self.alarm_icon, 0, Qt.AlignmentFlag.AlignTop)

        self.panel = None
        if self.interactive:
            self.btn_panel = QToolButton()
            self.btn_panel.setText("⚙")
            self.btn_panel.setToolTip("show / hide the settings")
            self.btn_panel.setCheckable(True)
            self.btn_panel.setChecked(True)
            header.addWidget(self.btn_panel, 0, Qt.AlignmentFlag.AlignTop)
            self.panel = ControlPanel(args)
            self.btn_panel.toggled.connect(self.panel.setVisible)
            self.panel.server_selected.connect(self.load_streams)
            self.panel.connect_requested.connect(self.start_stream)
            self.panel.filter_changed.connect(self.set_filter)
            self.panel.scale_changed.connect(self.set_scale)
            self.panel.spectrogram_toggled.connect(self.set_spectrogram)
            self.panel.clip_toggled.connect(self.set_clip)
            self.panel.alarm_changed.connect(self.set_alarm)
            self.panel.sync_toggled.connect(self.set_sync)
            self.panel.geometry_changed.connect(self.set_geometry)

        # ------------------------------------------------------------ drum area
        self.drum_area = QVBoxLayout()
        self.drum_area.setContentsMargins(0, 0, 0, 0)
        self.placeholder = QLabel("Choose a SeedLink server and a channel, then press Connect.")
        self.placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.placeholder.setWordWrap(True)
        self.placeholder.setStyleSheet("color:#777; font-size:14px")
        self.drum_area.addWidget(self.placeholder, 1)

        central = QWidget()
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addLayout(header)
        if self.panel is not None:
            lay.addWidget(self.panel)
        lay.addLayout(self.drum_area, 1)
        self.hint = ElidedLabel("  click two points: zoom  ·  right click / Esc: cancel selection")
        self.hint.setStyleSheet("color:#888; font-size:10px; padding:2px")
        lay.addWidget(self.hint)
        self.setCentralWidget(central)
        QShortcut(QKeySequence("Escape"), self,
                  activated=lambda: self.heli.cancel_pick() if self.heli else None)

        # ------------------------------------------------------------------ sync
        self.zoom: ZoomWindow | None = None
        self.sync = None
        if not args.no_sync:
            self.set_sync(True)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)
        self.alarm_icon.set_armed(self.alarm_on, self._alarm_info())

        if args.stream_id is not None and (args.server or args.demo):
            self.start_stream(DEMO_SERVER if args.demo else args.server, args.stream_id)
        else:
            self.setWindowTitle("pyDrum")
            self.lbl_status.setText("choose a server and a channel")
        if self.panel is not None and (args.server or args.demo):
            self.load_streams(DEMO_SERVER if args.demo else args.server)
        self.tick()

    # --------------------------------------------------------- stream lists
    def load_streams(self, server: str) -> None:
        if server == DEMO_SERVER:
            self._on_streams_loaded(server, dict(DEMO_STREAMS), {}, "")
            return

        def work():
            try:
                streams, stations = seedlink_streams(server)
                self._bridge.streams_loaded.emit(server, streams, stations, "")
            except Exception as exc:  # noqa: BLE001
                self._bridge.streams_loaded.emit(server, {}, {}, str(exc) or type(exc).__name__)
        threading.Thread(target=work, daemon=True).start()

    def _on_streams_loaded(self, server, streams, stations, error) -> None:
        if self.panel is None or server != self.panel.server:
            return
        if error:
            self.panel.set_info(f"cannot read the stream list: {error}")
            log.warning("Stream list of %s: %s", server, error)
            return
        self.panel.set_streams(streams, stations)

    # ------------------------------------------------------- stream start/stop
    def start_stream(self, server: str, sid) -> None:
        """(Re)start the drum on a server and channel."""
        a = self.args
        if self.source is not None:
            self.source.stop()
        if self.zoom is not None:
            self.zoom.close_silently()
        self._gen += 1
        self.server, self.sid = server, sid
        demo = server == DEMO_SERVER
        self.title = sid.seed_id
        self.setWindowTitle(f"pyDrum – {sid.seed_id}" + (f" – {a.area}" if a.area else ""))
        self.lbl_channel.setText(sid.seed_id)

        now = time.time()
        self.drum = DrumBuffer(a.rows, a.minutes, now)
        self.filter.reset()
        self.alarm.configure(self.alarm.sta_len, self.alarm.lta_len, self.alarm.threshold,
                             self.filter.spec)
        self._last_alarm = None
        backfill = None if a.no_backfill else a.rows * a.minutes * 60
        self.source = (DemoSource(sid, backfill) if demo
                       else SeedLinkSource(sid, server, backfill))

        self._pending_refilter = False
        self._make_heli()

        # coordinates and sensitivity
        self._map_ready = False
        if self.map is not None:
            self.map.label = sid.sta
            self.map.setVisible(False)
        given = (a.lat is not None and a.lon is not None
                 and (a.stream_id is None or sid.seed_id == a.stream_id.seed_id))
        if given and self.map is not None:
            self._set_map(a.lat, a.lon)
        if demo:
            self.heli.set_sensitivity(DemoSource.SENSITIVITY, "M/S")
        else:
            if a.sensitivity:
                self.heli.set_sensitivity(a.sensitivity, "M/S")
            gen = self._gen

            def work():
                meta = lookup_station(server, sid, a.fdsn, want_coords=not given)
                self._bridge.meta_loaded.emit(gen, meta)
            threading.Thread(target=work, daemon=True).start()

        self.source.start()
        self._fit_header()
        log.info("Stream %s from %s", sid.seed_id, "demo" if demo else server)

    def _make_heli(self, same_station: bool = False) -> None:
        """Create the drum widget for self.drum (replacing the previous one).

        same_station: the drum is only re-laid out (rows/minutes changed), so the
        sensitivity and the STA/LTA trigger marks are kept; for a new station they
        are dropped."""
        a = self.args
        old = self.heli
        self.heli = HelicorderWidget(self.drum, a.scale if self.panel is None
                                     else self.panel.spn_scale.value(),
                                     self._clip_state(), a.color_list, a.grid_minutes,
                                     self._spec_state(), a.spec_wlen)
        self.heli.set_band(*self._band())
        self.heli.selected.connect(self.open_local)
        if old is not None:
            if same_station:
                if old.calibrated:                   # keep what is already known
                    self.heli.set_sensitivity(old.sensitivity, old.units)
                for t in old._trigger_times:
                    self.heli.add_trigger(t)
            self.drum_area.removeWidget(old)
            old.deleteLater()
        if self.zoom is not None:
            self.heli.set_region(self.zoom.stack[-1])
        self.placeholder.setVisible(False)
        self.drum_area.addWidget(self.heli, 1)
        self._update_hint()

    def set_geometry(self, rows: int, minutes: int) -> None:
        """Change number of rows and minutes per row, keeping the data already received."""
        rows, minutes = max(1, int(round(rows))), max(1, int(round(minutes)))
        a = self.args
        if (rows, minutes) == (a.rows, a.minutes):
            return
        old_span = a.rows * a.minutes * 60
        a.rows, a.minutes = rows, minutes
        log.info("Drum: %d rows x %d min", rows, minutes)
        if self.drum is None:
            return
        old, now = self.drum, time.time()
        new = DrumBuffer(rows, minutes, now)
        if old.raw is not None:
            new._allocate(old.fs)
            i0 = int(round((old.t0 - new.t0) * old.fs))     # old sample 0 in the new array
            a0, a1 = max(i0, 0), min(i0 + len(old.raw), len(new.raw))
            if a1 > a0:
                new.raw[a0:a1] = old.raw[a0 - i0:a1 - i0]
                new.data[a0:a1] = old.data[a0 - i0:a1 - i0]
            new.latest = old.latest
        self.drum = new
        self._make_heli(same_station=True)
        if self.zoom is not None:
            self.zoom.reload()
        # a longer drum needs older data: ask the server again for the whole span
        if rows * minutes * 60 > old_span and not a.no_backfill and self.source is not None:
            self.source.stop()
            backfill = rows * minutes * 60
            self.source = (DemoSource(self.sid, backfill) if self.server == DEMO_SERVER
                           else SeedLinkSource(self.sid, self.server, backfill))
            self.source.start()
            self._pending_refilter = self.filter.active

    def _on_meta_loaded(self, gen: int, meta: StationMeta) -> None:
        if gen != self._gen or self.heli is None:
            return                          # result of a previous stream
        if meta.lat is not None and meta.lon is not None and not self._map_ready \
                and self.map is not None:
            self._set_map(meta.lat, meta.lon)
        if meta.sensitivity and not self.args.sensitivity:
            if meta.units and meta.units not in ("M/S", "M/SEC"):
                log.warning("Input units of %s are %s: the scale is per %s, not µm/s",
                            self.sid.seed_id, meta.units, meta.units)
            self.heli.set_sensitivity(meta.sensitivity, meta.units)

    def _set_map(self, lat: float, lon: float) -> None:
        self.map.set_position(lat, lon)
        self._map_ready = True
        self._fit_header()

    # ------------------------------------------------------------- options
    def _clip_state(self) -> bool:
        return self.panel.chk_clip.isChecked() if self.panel else bool(self.args.clip)

    def _spec_state(self) -> bool:
        return self.panel.chk_spec.isChecked() if self.panel else bool(self.args.spectrogram)

    def _band(self):
        lo, hi = spec_to_band(self.filter.spec)
        return (lo if lo > 0 else None), (hi if hi > 0 else None)

    def set_filter(self, spec: str) -> None:
        fs = self.drum.fs if self.drum is not None else None
        err = StreamFilter.validate(spec, fs)
        if err:
            if self.panel is not None:
                self.panel.set_info(f"filter: {err}")
                self.panel.set_filter_band(self.filter.spec)     # back to the active band
            return
        if spec == self.filter.spec:
            return
        self.filter.set_spec(spec)
        if self.drum is not None:
            self.drum.refilter(self.filter)
        self.alarm.configure(self.alarm.sta_len, self.alarm.lta_len, self.alarm.threshold, spec)
        if self.heli is not None:
            self.heli.set_band(*self._band())
        if self.zoom is not None:
            self.zoom.reload()
        self._update_hint()
        log.info("Filter: %s", self.filter.describe())

    def set_scale(self, scale: float) -> None:
        if self.heli is not None:
            self.heli.set_scale(scale)

    def set_clip(self, on: bool) -> None:
        if self.heli is not None:
            self.heli.set_clip(on)

    def set_spectrogram(self, on: bool) -> None:
        if self.heli is not None:
            self.heli.set_spectrogram(on)
        self._update_hint()

    def _alarm_info(self) -> str:
        a = self.alarm
        return f"STA {a.sta_len:g} s, LTA {a.lta_len:g} s, threshold {a.threshold:g}"

    def set_alarm(self, on: bool, sta: float, lta: float, thr: float) -> None:
        self.alarm_on = on
        self.alarm.configure(sta, lta, thr, self.filter.spec)
        self.alarm_icon.set_armed(on, self._alarm_info())
        self._update_ringing(time.time())
        log.info("Alarm %s: STA %g s, LTA %g s, threshold %g", "on" if on else "off", sta, lta, thr)

    def set_sync(self, on: bool) -> None:
        """Start or stop the UDP synchronization (sending and receiving)."""
        a = self.args
        if on and self.sync is None:
            bc = a.broadcast
            if str(bc).strip().lower() in ("none", "off", "no", ""):
                bc = "auto"
            sync = UdpSync(a.udp_port, bc, a.group, a.sync_interval, a.close_repeat, self)
            if sync.ok:
                sync.state_received.connect(self.apply_remote_state)
                self.sync = sync
                log.info("UDP synchronization on")
            else:
                sync.close()
                sync.deleteLater()
                if self.panel is not None:
                    self.panel.set_sync_checked(False)
        elif not on and self.sync is not None:
            self.sync.close()
            self.sync.deleteLater()
            self.sync = None
            log.info("UDP synchronization off: zoom commands are neither sent nor received")

    def _update_hint(self) -> None:
        text = "  click two points: zoom  ·  right click / Esc: cancel selection"
        if self.heli is not None and self.heli.spectrogram:
            band = self.heli.band_text()
            text += f"  ·  spectrogram rows: {band or 'full band'}, low → high frequency upwards"
        self.hint.setText(text)

    # ----------------------------------------------------------------- loop
    def tick(self) -> None:
        now = time.time()
        if self.source is None:
            return
        q = self.source.queue
        deadline = time.perf_counter() + 0.2      # do not freeze the GUI during backfill
        first = self.drum.fs is None
        try:
            while time.perf_counter() < deadline:
                t0, fs, x = q.get_nowait()
                if self.drum.fs is None and self.filter.active:
                    err = StreamFilter.validate(self.filter.spec, fs)
                    if err:
                        log.warning("Filter %s not applicable at fs=%g Hz (%s): disabled",
                                    self.filter.spec, fs, err)
                        self.filter.set_spec("")
                        if self.panel is not None:
                            self.panel.set_filter_band("")
                try:
                    y = self.filter.process(t0, fs, x)
                except ValueError as exc:      # e.g. band above Nyquist
                    log.error("Filter not applicable (%s): disabled", exc)
                    self.filter.set_spec("")
                    y = x
                self.drum.insert(t0, fs, x, now, filtered=y)
                if self.alarm_on:
                    for t in self.alarm.process(t0, fs, x):
                        self._on_trigger(t)
        except queue.Empty:
            pass
        if (getattr(self, "_pending_refilter", False) and q.empty()
                and self.drum.latest is not None and now - self.drum.latest < 60):
            # backfilled packets were filtered one by one: filter the whole drum again
            self._pending_refilter = False
            self.drum.refilter(self.filter)
        if first and self.drum.fs is not None:
            self.heli.set_band(*self._band())
            self._update_hint()
        self.drum.advance_to(now)
        self.heli.refresh(now)

        status = self.source.status
        if self.drum.latest is not None:
            lat = now - self.drum.latest
            status += f" · latency {lat:.0f} s"
            color = "#2e7d32" if lat < 30 else ("#ef6c00" if lat < 300 else "#c62828")
        else:
            color = "#c62828"
        if self.drum.latest is not None and not self.heli.calibrated:
            status += " · sensitivity unknown"
        self._update_ringing(now)
        alarm_recent = self._last_alarm is not None and now - self._last_alarm < 60
        if alarm_recent:
            status += f" · ALARM {utc(self._last_alarm):%H:%M:%S}"
            color = "#c62828"
        self.lbl_status.setText(status)
        self.lbl_status.setStyleSheet(f"color:{color}" + ("; font-weight:bold" if alarm_recent else ""))
        if self.panel is not None:
            self.panel.set_ratio(self.alarm.ratio if self.alarm_on else None,
                                 self.alarm.ratio > self.alarm.threshold)

    def _on_trigger(self, t: float) -> None:
        log.info("STA/LTA alarm at %s (ratio %.1f)", utc(t).strftime("%Y-%m-%d %H:%M:%S"),
                 self.alarm.ratio)
        self._last_alarm = t
        self.heli.add_trigger(t)
        self._update_ringing(time.time())

    def _update_ringing(self, now: float) -> None:
        """Chirp every second and animate the bell while STA/LTA is above the threshold."""
        active = self.alarm_on and self.alarm.active(now)
        self.alarm_icon.set_alarming(active, self._last_alarm)
        if active and not self._ring.isActive():
            self._play_chirp()
            self._ring.start()
        elif not active and self._ring.isActive():
            self._ring.stop()

    def _ring_tick(self) -> None:
        if self.alarm_on and self.alarm.active(time.time()):
            self._play_chirp()
        else:
            self._update_ringing(time.time())

    def _play_chirp(self) -> None:
        if self._chirp is None:
            self._chirp = Chirp()
        self._chirp.play()

    # ----------------------------------------------------------------- zoom
    def _fetch(self, t1: float, t2: float):
        if self.drum is None:
            return None
        res = self.drum.slice(t1, t2)
        if res is None:
            return None
        ts, y = res
        return ts, self.drum.fs, y, self.drum.latest

    def _zoom_geometry(self) -> QRect:
        """Same width as the main window, height:width about 1:5, placed over the
        top of the drum (the header with the channel name stays visible)."""
        g = self.geometry()
        top = g.y()
        if self.heli is not None and self.heli.isVisible():
            top = self.heli.mapToGlobal(QPoint(0, 0)).y()
        h = max(220, round(g.width() / 5))
        h = min(h, max(g.bottom() - top, 220))
        return QRect(g.x(), top, g.width(), h)

    def _show_zoom(self, stack, mode: str) -> None:
        if self.drum is None:
            return
        geom = None
        if self.zoom is not None:
            geom = self.zoom.geometry()
            self.zoom.close_silently()
        self.zoom = ZoomWindow(self.title + (f" – {self.args.area}" if self.args.area else ""),
                               stack, self._fetch, mode, filter_desc=self._filter_desc)
        self.zoom.setGeometry(geom if geom is not None else self._zoom_geometry())
        self.zoom.closed.connect(self._zoom_closed)
        self.zoom.mode_changed.connect(self._zoom_mode_changed)
        self.zoom.view_changed.connect(self._zoom_view_changed)
        self.zoom.show()
        self.zoom.raise_()
        if geom is None:
            self._place_later(self.zoom)
        self.heli.set_region(self.zoom.stack[-1])

    def _place_zoom(self, z, final: bool = False) -> None:
        """Put the zoom window back where it belongs if the window manager moved it."""
        if z is not self.zoom or not self.isVisible():
            return                      # closed, replaced, or main window hidden
        g = self._zoom_geometry()
        if z.geometry() != g:
            if final:
                log.warning("zoom window not placed exactly: wanted %s, got %s", g, z.geometry())
            z.setGeometry(g)

    def _place_later(self, z) -> None:
        """The window manager may move or resize a new window after it is mapped
        (decorations, placement policy), so repeat the placement shortly after show()."""
        for ms, final in ((50, False), (200, False), (500, True)):
            QTimer.singleShot(ms, lambda z=z, final=final: self._place_zoom(z, final))

    def _publish(self) -> None:
        if self.sync is None:
            return
        if self.zoom is None:
            self.sync.publish(False, [], self.sync.state.mode)
        else:
            self.sync.publish(True, self.zoom.stack, self.zoom.mode)

    def open_local(self, t1: float, t2: float) -> None:
        # zooming from the spectrogram drum opens the zoom directly as a spectrogram
        mode = SPEC if self.heli is not None and self.heli.spectrogram else TRACE
        self._show_zoom([(t1, t2)], mode)
        self._publish()

    def apply_remote_state(self, st) -> None:
        """Apply the state received from another pyDrum (without retransmitting it)."""
        if self.drum is None:
            return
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
            if self.heli is not None:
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
        avail = w - 16 - (40 if self.panel is not None else 0)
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
        icon = max(20, min(QFontMetrics(f).height(), 64))
        self.alarm_icon.setFixedSize(icon, icon)
        fs = QFont()
        fs.setPixelSize(max(10, min(14, int(px * 0.4))))
        self.lbl_status.setFont(fs)

    def resizeEvent(self, ev) -> None:  # noqa: N802
        super().resizeEvent(ev)
        self._fit_header()

    def closeEvent(self, ev) -> None:
        if self.source is not None:
            self.source.stop()
        if self.zoom is not None:
            self.zoom.close_silently()
        super().closeEvent(ev)


def _use_light_theme(app: QApplication) -> None:
    """Light colors everywhere, whatever the desktop theme is.

    The drum and the control panel have a fixed light background: with a dark desktop
    theme the texts drawn by Qt would be white on it."""
    hints = app.styleHints()
    if hasattr(hints, "setColorScheme"):            # Qt >= 6.8
        hints.setColorScheme(Qt.ColorScheme.Light)
    if sys.platform == "darwin":                    # the native macOS style needs no palette
        return
    role, group = QPalette.ColorRole, QPalette.ColorGroup
    pal = QPalette()
    for r, color in ((role.Window, "#efefef"), (role.WindowText, "#000000"),
                     (role.Base, "#ffffff"), (role.AlternateBase, "#f7f7f7"),
                     (role.Text, "#000000"), (role.PlaceholderText, "#808080"),
                     (role.Button, "#efefef"), (role.ButtonText, "#000000"),
                     (role.BrightText, "#ffffff"), (role.Light, "#ffffff"),
                     (role.Midlight, "#cacaca"), (role.Mid, "#b8b8b8"),
                     (role.Dark, "#9f9f9f"), (role.Shadow, "#767676"),
                     (role.ToolTipBase, "#ffffdc"), (role.ToolTipText, "#000000"),
                     (role.Highlight, "#308cc6"), (role.HighlightedText, "#ffffff"),
                     (role.Link, "#0000ff"), (role.LinkVisited, "#800080")):
        pal.setColor(r, QColor(color))
    for r in (role.WindowText, role.Text, role.ButtonText):
        pal.setColor(group.Disabled, r, QColor("#a0a0a0"))
    app.setPalette(pal)
    QToolTip.setPalette(pal)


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
    _use_light_theme(app)
    win = MainWindow(args)
    win.show()
    sys.exit(app.exec())
