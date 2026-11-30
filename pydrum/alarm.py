"""Real-time STA/LTA trigger with an audible "chirp" alarm.

The recursive STA/LTA is computed on the incoming packets (filtered with the
drum filter, or with a 0.5 Hz high-pass when the drum is unfiltered), keeping
its state between contiguous packets. Data older than the start of the alarm
are only used to warm up the long-term average, so the backfill received at
startup never sounds an alarm.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np
from scipy import signal

from .buffer import StreamFilter

log = logging.getLogger(__name__)


class StaLta:
    """Streaming recursive STA/LTA with rising-edge triggers."""

    MIN_INTERVAL = 5.0          # s between two alarms

    def __init__(self, sta_len: float = 1.0, lta_len: float = 30.0, threshold: float = 3.0,
                 drum_filter: str = ""):
        self.sta_len, self.lta_len, self.threshold = sta_len, lta_len, threshold
        self.filter = StreamFilter(self._filter_for(drum_filter))
        self.ratio = 0.0                    # latest STA/LTA value
        self.armed_since = time.time()
        self.last_alarm = -1e30
        self._reset_state()

    @staticmethod
    def _filter_for(spec: str) -> str:
        """STA/LTA needs a zero-mean signal: add a high-pass to low-pass/no filters."""
        spec = (spec or "").strip().lower()
        if spec.startswith(("bp", "hp")):
            return spec
        if spec.startswith("lp"):
            f = float(spec.split(":")[1])
            return f"bp:0.5:{f:g}" if f > 1.0 else "hp:0.5"
        return "hp:0.5"

    def _reset_state(self) -> None:
        self.sta = self.lta = None
        self.n_seen = 0
        self.next_t = None
        self.above = False

    def configure(self, sta_len: float, lta_len: float, threshold: float,
                  drum_filter: str | None = None) -> None:
        self.sta_len, self.lta_len, self.threshold = sta_len, lta_len, threshold
        if drum_filter is not None:
            self.filter.set_spec(self._filter_for(drum_filter))
        self._reset_state()
        self.armed_since = time.time()

    def active(self, now: float, max_delay: float = 30.0) -> bool:
        """True while the latest STA/LTA is above the threshold (with recent, armed data)."""
        return (self.above and self.next_t is not None and self.next_t >= self.armed_since
                and now - self.next_t < max_delay)

    def process(self, t0: float, fs: float, x: np.ndarray) -> list[float]:
        """Feed one packet (raw samples); return the times of new triggers."""
        n = len(x)
        if n == 0:
            return []
        end = t0 + (n - 1) / fs
        if end < self.armed_since - self.lta_len - 10:
            return []                                   # old backfill: ignore
        if self.next_t is not None and t0 < self.next_t - 0.5 / fs:
            return []                                   # late/overlapping packet
        if self.next_t is not None and abs(t0 - self.next_t) > 1.0:
            self._reset_state()                         # gap: start again
        try:
            y = self.filter.process(t0, fs, np.asarray(x, dtype=np.float64))
        except ValueError:                              # band above Nyquist
            self.filter.set_spec("hp:0.5")
            y = self.filter.process(t0, fs, np.asarray(x, dtype=np.float64))
        x2 = y * y
        cs = 1.0 / max(self.sta_len * fs, 1.0)
        cl = 1.0 / max(self.lta_len * fs, 1.0)
        if self.sta is None:
            self.sta = self.lta = float(np.mean(x2)) or 1e-20
        sta, _ = signal.lfilter([cs], [1.0, cs - 1.0], x2, zi=[(1.0 - cs) * self.sta])
        lta, _ = signal.lfilter([cl], [1.0, cl - 1.0], x2, zi=[(1.0 - cl) * self.lta])
        self.sta, self.lta = float(sta[-1]), float(lta[-1])
        self.next_t = t0 + n / fs
        warm = int(self.lta_len * fs) - self.n_seen      # samples still in warm-up
        self.n_seen += n
        ratio = sta / np.maximum(lta, 1e-20)
        self.ratio = float(ratio[-1])
        above = ratio > self.threshold
        if warm > 0:
            above[:min(warm, n)] = False
        prev = np.concatenate(([self.above], above[:-1]))
        self.above = bool(above[-1])
        out = []
        for i in np.flatnonzero(above & ~prev):
            t = t0 + i / fs
            if t >= self.armed_since and t - self.last_alarm >= self.MIN_INTERVAL:
                self.last_alarm = t
                out.append(t)
        return out


# ------------------------------------------------------------------- sound
def _chirp_wav(path: Path, rate: int = 44100) -> None:
    """Three short rising whistles, like a bird chirp."""
    parts = []
    for k in range(3):
        d = 0.07
        t = np.arange(int(d * rate)) / rate
        f0, f1 = 2800 + 300 * k, 5200 + 300 * k
        phase = 2 * np.pi * (f0 * t + (f1 - f0) * t ** 2 / (2 * d))
        parts.append(np.sin(phase) * np.hanning(len(t)))
        parts.append(np.zeros(int(0.05 * rate)))
    y = np.concatenate(parts)
    data = (0.6 * 32767 * y).astype("<i2").tobytes()
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(data)


class Chirp:
    """Plays the chirp with the system audio player, without blocking the GUI.

    macOS: afplay; Linux: pw-play, paplay or aplay; Windows: winsound.
    QtMultimedia is not used: it can crash on machines without an audio device.
    Without a player, the system beep is used.
    """

    LINUX_PLAYERS = (["pw-play"], ["paplay"], ["aplay", "-q"])

    def __init__(self):
        self.path = Path(tempfile.gettempdir()) / "pydrum_chirp.wav"
        self.cmd = None
        try:
            if not self.path.exists():
                _chirp_wav(self.path)
        except OSError as exc:
            log.warning("Cannot write the alarm sound (%s): using the system beep", exc)
            return
        if sys.platform == "darwin" and shutil.which("afplay"):
            self.cmd = ["afplay"]
        elif sys.platform.startswith("linux"):
            self.cmd = next((c for c in self.LINUX_PLAYERS if shutil.which(c[0])), None)
        if self.cmd is None and not sys.platform.startswith("win"):
            log.warning("No audio player found (afplay/pw-play/paplay/aplay): "
                        "the alarm uses the system beep")

    def play(self) -> None:
        try:
            if sys.platform.startswith("win"):
                import winsound
                winsound.PlaySound(str(self.path), winsound.SND_FILENAME | winsound.SND_ASYNC)
                return
            if self.cmd is not None:
                subprocess.Popen(self.cmd + [str(self.path)], stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
                return
        except Exception as exc:  # noqa: BLE001
            log.warning("Alarm sound failed: %s", exc)
        from PySide6.QtWidgets import QApplication
        QApplication.beep()
