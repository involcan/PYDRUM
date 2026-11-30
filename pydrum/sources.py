"""Data sources: SeedLink client (thread) and synthetic generator for testing.

Sources run in separate threads and hand packets to the GUI through a
queue: (starttime_epoch, fs, numpy array).
"""

from __future__ import annotations

import logging
import queue
import threading
import time

import numpy as np
from obspy import UTCDateTime

from .config import StreamId

log = logging.getLogger(__name__)


class Source(threading.Thread):
    def __init__(self, stream: StreamId):
        super().__init__(daemon=True)
        self.stream = stream
        self.queue: queue.Queue = queue.Queue()
        self.status = "starting"
        self._stop_evt = threading.Event()

    def stop(self) -> None:
        self._stop_evt.set()


class SeedLinkSource(Source):
    """SeedLink client based on ObsPy SLClient, with automatic reconnection."""

    def __init__(self, stream: StreamId, server: str, backfill_sec: float | None):
        super().__init__(stream)
        self.server = server
        self.backfill_sec = backfill_sec
        self.last_end: float | None = None
        self._client = None

    def stop(self) -> None:
        super().stop()
        if self._client is not None:
            try:
                self._client.slconn.terminate()
            except Exception:
                pass

    def _handler(self, count, slpack) -> bool:
        if self._stop_evt.is_set():
            return True
        try:
            tr = slpack.get_trace()
        except Exception:
            return False          # INFO/keepalive packets
        if tr is None or tr.stats.npts == 0:
            return False
        st = tr.stats
        if not self.stream.matches(st.network, st.station, st.location, st.channel):
            return False
        t0 = float(st.starttime.timestamp)
        self.queue.put((t0, float(st.sampling_rate), np.asarray(tr.data, dtype=np.float64)))
        end = t0 + (st.npts - 1) / st.sampling_rate
        self.last_end = end if self.last_end is None else max(self.last_end, end)
        self.status = "connected"
        return False

    def run(self) -> None:
        from obspy.clients.seedlink.slclient import SLClient

        delay = 2.0
        while not self._stop_evt.is_set():
            try:
                self.status = f"connecting to {self.server}…"
                client = SLClient(timeout=30.0)
                client.slconn.set_sl_address(self.server)
                client.multiselect = f"{self.stream.net}_{self.stream.sta}:{self.stream.seedlink_selector}"
                if self.last_end is not None:
                    client.begin_time = UTCDateTime(self.last_end + 0.001)
                elif self.backfill_sec:
                    client.begin_time = UTCDateTime(time.time() - self.backfill_sec)
                client.slconn.set_net_timeout(120)
                client.slconn.set_net_delay(10)
                self._client = client
                client.initialize()
                log.info("SeedLink: %s, selection %s, start %s",
                         self.server, client.multiselect, client.begin_time)
                client.run(packet_handler=self._handler)
                if self._stop_evt.is_set():
                    break
                self.status = "connection closed, retrying…"
            except Exception as exc:  # noqa: BLE001
                log.warning("SeedLink error: %s", exc)
                self.status = f"error: {exc}"
            self._stop_evt.wait(delay)
            delay = min(delay * 2, 60.0)
        self.status = "stopped"


class DemoSource(Source):
    """Deterministic synthetic signal (noise + microseism + earthquakes).

    The signal depends only on absolute time, so several demo instances show
    the same events: useful to test UDP synchronization.
    """

    FS = 100.0
    SENSITIVITY = 1.0e9      # counts per m/s assumed for the synthetic signal

    def __init__(self, stream: StreamId, backfill_sec: float | None):
        super().__init__(stream)
        self.backfill_sec = backfill_sec or 0
        self._sta_seed = sum(map(ord, stream.sta + stream.cha))

    def _minute(self, m: int) -> np.ndarray:
        """Generate one minute of signal (epoch minute m)."""
        n = int(60 * self.FS)
        t = m * 60 + np.arange(n) / self.FS
        rng = np.random.default_rng(m * 7919 + self._sta_seed)
        x = rng.normal(0, 400, n)
        x += 1500 * np.sin(2 * np.pi * 0.17 * t) + 600 * np.sin(2 * np.pi * 0.11 * t + 1)
        ev = np.random.default_rng(m)          # events shared by all stations
        if ev.random() < 0.12:
            onset = ev.uniform(0, 15) + (self._sta_seed % 7) * 0.3
            amp = 10 ** ev.uniform(3.3, 4.8)
            dur = ev.uniform(8, 35)
            f = ev.uniform(3, 12)
            tt = np.arange(n) / self.FS - onset
            mask = tt > 0
            env = np.where(mask, (1 - np.exp(-tt * 8)) * np.exp(-np.clip(tt, 0, None) * 4.5 / dur), 0)
            x += amp * env * np.sin(2 * np.pi * f * tt + rng.uniform(0, 6)) * (1 + 0.4 * rng.normal(size=n))
        return x + 2000.0      # DC offset

    def run(self) -> None:
        now = time.time()
        m_now = int(now // 60)
        if self.backfill_sec:
            self.status = "generating past data…"
            for m in range(int((now - self.backfill_sec) // 60), m_now):
                if self._stop_evt.is_set():
                    return
                self.queue.put((m * 60.0, self.FS, self._minute(m)))
        cur_m, cur = m_now, self._minute(m_now)
        sent = 0 if self.backfill_sec else int((now - m_now * 60) * self.FS)
        self.status = "demo (synthetic data)"
        while not self._stop_evt.is_set():
            now = time.time()
            m = int(now // 60)
            while cur_m < m:  # complete the previous minute
                self.queue.put((cur_m * 60 + sent / self.FS, self.FS, cur[sent:]))
                cur_m += 1
                cur, sent = self._minute(cur_m), 0
            upto = int((now - cur_m * 60) * self.FS)
            if upto > sent:
                self.queue.put((cur_m * 60 + sent / self.FS, self.FS, cur[sent:upto]))
                sent = upto
            self._stop_evt.wait(1.0)
