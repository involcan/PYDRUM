"""Circular drum buffer and streaming filter."""

from __future__ import annotations

import logging
import math

import numpy as np
from scipy import signal

log = logging.getLogger(__name__)


class DrumBuffer:
    """Holds the samples of the last `rows` x `minutes` minutes.

    Data live in one contiguous array aligned to time `t0` (start of the first
    trace, epoch seconds). Traces are aligned to multiples of their length
    (e.g. 60-minute traces start on the hour). Gaps are NaN.
    """

    def __init__(self, rows: int, minutes: float, now: float):
        self.rows = rows
        self.row_sec = minutes * 60.0
        self.t0 = self._aligned_start(now)
        self.fs: float | None = None
        self.row_n = 0
        self.raw: np.ndarray | None = None    # original (raw) data
        self.data: np.ndarray | None = None   # displayed data (possibly filtered)
        self.latest: float | None = None   # time of the latest sample received
        self.dirty: set[int] = set(range(rows))
        self.shifted = False                # True if t0 changed since the last redraw

    # ------------------------------------------------------------------ time
    def _aligned_start(self, t: float) -> float:
        last_row_start = math.floor(t / self.row_sec) * self.row_sec
        return last_row_start - (self.rows - 1) * self.row_sec

    @property
    def t_end(self) -> float:
        return self.t0 + self.rows * self.row_sec

    def row_start(self, row: int) -> float:
        return self.t0 + row * self.row_sec

    def time_to_row_x(self, t: float) -> tuple[int, float]:
        """Time -> (trace index, minutes from the start of the trace)."""
        rel = t - self.t0
        row = int(math.floor(rel / self.row_sec))
        return row, (rel - row * self.row_sec) / 60.0

    def advance_to(self, t: float) -> None:
        """Scroll the drum so that `t` falls in the last trace."""
        if t < self.t_end:
            return
        k = int(math.floor((t - self.t0) / self.row_sec)) - self.rows + 1
        if k <= 0:
            return
        if self.data is not None:
            shift = k * self.row_n
            for arr in (self.raw, self.data):
                if k >= self.rows:
                    arr[:] = np.nan
                else:
                    arr[:-shift] = arr[shift:]
                    arr[-shift:] = np.nan
        self.t0 += k * self.row_sec
        self.dirty = set(range(self.rows))
        self.shifted = True

    # ------------------------------------------------------------------ data
    def _allocate(self, fs: float) -> None:
        self.fs = fs
        self.row_n = int(round(self.row_sec * fs))
        self.raw = np.full(self.rows * self.row_n, np.nan, dtype=np.float32)
        self.data = self.raw.copy()
        log.info("Buffer allocated: fs=%.3f Hz, %d samples per trace", fs, self.row_n)

    def insert(self, start: float, fs: float, samples: np.ndarray, now: float,
               filtered: np.ndarray | None = None) -> None:
        """Insert a packet: raw `samples` and the `filtered` samples to display."""
        if filtered is None:
            filtered = samples
        if len(samples) == 0:
            return
        if self.data is None:
            self._allocate(fs)
        elif abs(fs - self.fs) / self.fs > 0.01:
            log.warning("Sampling rate %.3f differs from %.3f: packet ignored",
                        fs, self.fs)
            return
        end = start + (len(samples) - 1) / self.fs
        if end > now + 120:
            log.warning("Packet time is in the future (%.0f s): ignored", end - now)
            return
        self.advance_to(end)
        i0 = int(round((start - self.t0) * self.fs))
        i1 = i0 + len(samples)
        n = len(self.data)
        if i1 <= 0 or i0 >= n:
            return
        s0, s1 = max(i0, 0), min(i1, n)
        self.raw[s0:s1] = samples[s0 - i0:s1 - i0]
        self.data[s0:s1] = filtered[s0 - i0:s1 - i0]
        for r in range(s0 // self.row_n, (s1 - 1) // self.row_n + 1):
            self.dirty.add(r)
        self.latest = end if self.latest is None else max(self.latest, end)

    def refilter(self, flt: "StreamFilter") -> None:
        """Recompute the displayed data by applying `flt` to the whole raw buffer.

        Each continuous segment (between gaps) is filtered causally, as in
        streaming; the final filter state is handed to `flt` so that the
        following packets continue without discontinuities.
        """
        flt.reset()
        if self.raw is None:
            return
        self.dirty = set(range(self.rows))
        if not flt.active:
            self.data[:] = self.raw
            return
        flt.design(self.fs)
        finite = np.isfinite(self.raw)
        edges = np.diff(np.concatenate(([0], finite.astype(np.int8), [0])))
        starts, ends = np.where(edges == 1)[0], np.where(edges == -1)[0]
        out = np.full(len(self.raw), np.nan, dtype=np.float32)
        zi = None
        for a, b in zip(starts, ends):
            x = self.raw[a:b].astype(np.float64)
            y, zi = signal.sosfilt(flt.sos, x, zi=signal.sosfilt_zi(flt.sos) * x[0])
            out[a:b] = y
        self.data = out
        if zi is not None:
            flt.zi = zi
            flt.next_t = self.t0 + ends[-1] / self.fs

    def row_data(self, row: int) -> np.ndarray:
        return self.data[row * self.row_n:(row + 1) * self.row_n]

    def slice(self, t1: float, t2: float) -> tuple[float, np.ndarray] | None:
        """Return (time of first sample, samples) between t1 and t2."""
        if self.data is None:
            return None
        i0 = max(int(math.floor((t1 - self.t0) * self.fs)), 0)
        i1 = min(int(math.ceil((t2 - self.t0) * self.fs)) + 1, len(self.data))
        if i1 - i0 < 2:
            return None
        return self.t0 + i0 / self.fs, self.data[i0:i1].astype(np.float64)


def envelope(y: np.ndarray, nbins: int) -> tuple[np.ndarray, np.ndarray]:
    """Min/max graphical decimation (as in WinDrum): returns (indices, values)."""
    n = len(y)
    if n <= 2 * nbins:
        return np.arange(n, dtype=np.float64), y.astype(np.float64)
    k = n // nbins
    m = k * nbins
    r = y[:m].reshape(nbins, k)
    mn = np.fmin.reduce(r, axis=1)
    mx = np.fmax.reduce(r, axis=1)
    vals = np.empty(2 * nbins)
    vals[0::2] = mn
    vals[1::2] = mx
    idx = np.empty(2 * nbins)
    base = np.arange(nbins) * k
    idx[0::2] = base
    idx[1::2] = base + k / 2.0
    return idx, vals


class StreamFilter:
    """Butterworth filter applied in streaming, keeping state across contiguous packets."""

    def __init__(self, spec: str, order: int = 4):
        self.spec = spec.strip().lower()
        self.order = order
        self.sos = None
        self.fs = None
        self.zi = None
        self.next_t = None

    @property
    def active(self) -> bool:
        return bool(self.spec)

    def reset(self) -> None:
        self.sos, self.fs, self.zi, self.next_t = None, None, None, None

    def set_spec(self, spec: str) -> None:
        self.spec = spec.strip().lower()
        self.reset()

    @staticmethod
    def validate(spec: str, fs: float | None) -> str | None:
        """Return an error message, or None if the specification is valid."""
        spec = spec.strip().lower()
        if not spec:
            return None
        parts = spec.split(":")
        try:
            f = [float(x) for x in parts[1:]]
        except ValueError:
            return f"invalid frequencies in '{spec}'"
        need = {"bp": 2, "hp": 1, "lp": 1}.get(parts[0])
        if need is None or len(f) != need:
            return f"invalid filter '{spec}' (use bp:f1:f2, hp:f, lp:f)"
        if any(x <= 0 for x in f):
            return "frequencies must be positive"
        if need == 2 and f[0] >= f[1]:
            return "for a band-pass, f1 must be lower than f2"
        if fs is not None and max(f) >= fs / 2:
            return f"frequencies must be below Nyquist ({fs / 2:g} Hz)"
        return None

    def describe(self) -> str:
        if not self.active:
            return "no filter"
        p = self.spec.split(":")
        return {"bp": f"band-pass {p[1]}–{p[2]} Hz" if len(p) > 2 else self.spec,
                "hp": f"high-pass {p[1]} Hz" if len(p) > 1 else self.spec,
                "lp": f"low-pass {p[1]} Hz" if len(p) > 1 else self.spec}.get(p[0], self.spec)

    def design(self, fs: float) -> None:
        if self.sos is not None and self.fs == fs:
            return
        parts = self.spec.split(":")
        kind = parts[0]
        f = [float(x) for x in parts[1:]]
        nyq = fs / 2.0
        if kind == "bp":
            sos = signal.butter(self.order, [f[0] / nyq, min(f[1] / nyq, 0.99)], "bandpass", output="sos")
        elif kind == "hp":
            sos = signal.butter(self.order, f[0] / nyq, "highpass", output="sos")
        elif kind == "lp":
            sos = signal.butter(self.order, min(f[0] / nyq, 0.99), "lowpass", output="sos")
        else:
            raise ValueError(f"unknown filter: {self.spec}")
        self.sos, self.fs = sos, fs

    def process(self, start: float, fs: float, x: np.ndarray) -> np.ndarray:
        if not self.active or len(x) == 0:
            return x
        if self.sos is None or fs != self.fs:
            self.design(fs)
            self.zi = None
        x = x.astype(np.float64)
        contiguous = (self.zi is not None and self.next_t is not None
                      and abs(start - self.next_t) < 0.5 / fs)
        if contiguous:
            y, self.zi = signal.sosfilt(self.sos, x, zi=self.zi)
            self.next_t = start + len(x) / fs
        elif self.next_t is not None and start < self.next_t:
            # late packet (out-of-order backfill): filtered on its own
            zi = signal.sosfilt_zi(self.sos) * x[0]
            y, _ = signal.sosfilt(self.sos, x, zi=zi)
        else:
            zi = signal.sosfilt_zi(self.sos) * x[0]
            y, self.zi = signal.sosfilt(self.sos, x, zi=zi)
            self.next_t = start + len(x) / fs
        return y
