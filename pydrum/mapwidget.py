"""Small tile map (OpenStreetMap) showing the station position.

Tiles are downloaded in background threads and cached on disk
(~/.cache/pydrum/tiles). The download uses Python (requests) and not Qt: the Qt
binaries need OpenSSL 3, which may be missing on older Linux systems. Without network access the map shows only the
coordinates. The mouse wheel changes the zoom level.
"""

from __future__ import annotations

import hashlib
import logging
import math
import queue
import threading
from pathlib import Path

import requests
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QWidget

log = logging.getLogger(__name__)

TILE = 256
MIN_ZOOM, MAX_ZOOM = 0, 18      # 0 = the whole world in one 256-pixel tile
USER_AGENT = "pyDrum/0.1 (seismic helicorder; +https://github.com/involcan/PYDRUM)"
TIMEOUT = 15                    # s, for each tile request
DOWNLOAD_THREADS = 2            # the OpenStreetMap policy asks for few connections


def lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[float, float]:
    n = 2 ** z
    lat = max(min(lat, 85.0511), -85.0511)
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    return x, y


class StationMap(QWidget):
    # key, image bytes (None on failure), error text: emitted by the download threads
    _downloaded = Signal(object, object, str)

    def __init__(self, tile_url: str, zoom: int = 8, label: str = "", parent=None):
        super().__init__(parent)
        self.tile_url = tile_url
        self.zoom = max(MIN_ZOOM, min(zoom, MAX_ZOOM))
        self._wheel = 0
        self.label = label
        self.lat: float | None = None
        self.lon: float | None = None
        self._tiles: dict[tuple[int, int, int], QPixmap] = {}
        self._pending: set[tuple[int, int, int]] = set()
        self._failed: set[tuple[int, int, int]] = set()
        self._cache = Path.home() / ".cache" / "pydrum" / "tiles" / \
            hashlib.md5(tile_url.encode()).hexdigest()[:10]
        self._queue: queue.Queue = queue.Queue()
        self._workers_started = False
        self._error_logged = False
        self._downloaded.connect(self._done)       # queued: runs in the GUI thread
        self.setMinimumSize(60, 40)
        self.setToolTip("Station position (mouse wheel: zoom)")

    def set_position(self, lat: float, lon: float) -> None:
        self.lat, self.lon = lat, lon
        self.update()

    # ----------------------------------------------------------------- tile
    def _tile(self, z: int, x: int, y: int) -> QPixmap | None:
        key = (z, x, y)
        if key in self._tiles:
            return self._tiles[key]
        path = self._cache / str(z) / str(x) / f"{y}.png"
        if path.exists():
            pm = QPixmap(str(path))
            if not pm.isNull():
                self._tiles[key] = pm
                return pm
        if key not in self._pending and key not in self._failed:
            self._pending.add(key)
            self._start_workers()
            self._queue.put((key, self.tile_url.format(z=z, x=x, y=y)))
        return None

    def _start_workers(self) -> None:
        if self._workers_started:
            return
        self._workers_started = True
        for _ in range(DOWNLOAD_THREADS):
            # daemon: a slow download never delays the exit of pyDrum
            threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self) -> None:
        """Download thread: no Qt drawing objects are touched here."""
        while True:
            key, url = self._queue.get()
            data, error = None, ""
            try:
                r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
                r.raise_for_status()
                data = r.content
            except (requests.RequestException, ValueError) as e:
                error = str(e)
            try:
                self._downloaded.emit(key, data, error)
            except RuntimeError:                   # the window has been closed
                return

    def _done(self, key, data, error: str) -> None:
        self._pending.discard(key)
        pm = QPixmap()
        if data is not None and pm.loadFromData(data):
            self._tiles[key] = pm
            z, x, y = key
            path = self._cache / str(z) / str(x) / f"{y}.png"
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            except OSError:
                pass
        else:
            self._failed.add(key)
            if not self._error_logged:             # once, not for every tile
                self._error_logged = True
                log.warning("Map: cannot download the tiles: %s",
                            error or "the server did not return an image")
        self.update()

    # -------------------------------------------------------------- drawing
    def wheelEvent(self, ev) -> None:
        # one zoom level per wheel notch (120 units); trackpads send many small steps
        self._wheel += ev.angleDelta().y()
        steps = int(self._wheel / 120)
        if steps:
            self._wheel -= steps * 120
            self.zoom = max(MIN_ZOOM, min(self.zoom + steps, MAX_ZOOM))
            if self.zoom in (MIN_ZOOM, MAX_ZOOM):
                self._wheel = 0                    # do not store scrolling past the limit
            self.update()
        ev.accept()

    def paintEvent(self, ev) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor("#dfe6ec"))
        if self.lat is None:
            p.setPen(QColor("#555"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "coordinates\nnot available")
            p.end()
            return
        z = self.zoom
        cx, cy = lonlat_to_tile(self.lon, self.lat, z)
        ox, oy = w / 2 - cx * TILE, h / 2 - cy * TILE   # pixel offset of tile (0,0)
        n = 2 ** z
        missing = False
        for ty in range(int(math.floor(cy - h / 2 / TILE)), int(math.floor(cy + h / 2 / TILE)) + 1):
            if ty < 0 or ty >= n:
                continue
            for tx in range(int(math.floor(cx - w / 2 / TILE)), int(math.floor(cx + w / 2 / TILE)) + 1):
                pm = self._tile(z, tx % n, ty)
                if pm is not None:
                    p.drawPixmap(QPointF(ox + tx * TILE, oy + ty * TILE), pm)
                else:
                    missing = True
        if missing and self._failed and not self._tiles:
            p.setPen(QColor("#777"))
            fo = QFont()
            fo.setPointSize(7 if w < 160 else 9)
            p.setFont(fo)
            p.drawText(QRectF(4, 2, w - 8, 14), Qt.AlignmentFlag.AlignLeft, "map offline")
        # station: red triangle
        s = 9
        tri = QPolygonF([QPointF(w / 2, h / 2 - s), QPointF(w / 2 - s * 0.9, h / 2 + s * 0.6),
                         QPointF(w / 2 + s * 0.9, h / 2 + s * 0.6)])
        p.setPen(QPen(QColor("black"), 1.2))
        p.setBrush(QColor("#e53935"))
        p.drawPolygon(tri)
        f = QFont()
        f.setBold(True)
        f.setPointSize(9)
        p.setFont(f)
        txt = self.label
        tr = QRectF(w / 2 + 10, h / 2 - 9, 120, 18)
        p.setPen(QColor("white"))
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            p.drawText(tr.translated(dx, dy), Qt.AlignmentFlag.AlignLeft, txt)
        p.setPen(QColor("black"))
        p.drawText(tr, Qt.AlignmentFlag.AlignLeft, txt)
        # coordinates + attribution
        f.setBold(False)
        f.setPointSize(7)
        p.setFont(f)
        p.fillRect(QRectF(0, h - 13, w, 13), QColor(255, 255, 255, 190))
        p.setPen(QColor("#333"))
        bar = QRectF(3, h - 13, w - 6, 13)
        osm = "openstreetmap" in self.tile_url
        if w >= 200 or not osm:          # small map: attribution only, no coordinates
            p.drawText(bar, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       f"{self.lat:.4f}, {self.lon:.4f}")
        if osm:
            p.drawText(bar, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight,
                       "© OpenStreetMap" if w >= 120 else "© OSM")
        p.setPen(QPen(QColor("#888"), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.end()
