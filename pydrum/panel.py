"""Control panel of the interactive mode.

Server and channel selection (NET / STA / LOC / CHA filled from the server's
stream list), filter band, amplitude scale, seismogram/spectrogram, clipping
and STA/LTA alarm. The widgets are arranged in a flow layout, so the panel
wraps onto more lines in narrow windows.
"""

from __future__ import annotations

import re
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QDoubleValidator
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout,
                               QLabel, QLayout, QLineEdit, QPushButton, QSizePolicy, QSpinBox,
                               QVBoxLayout, QWidget)

from .config import StreamId
from .widgets import ElidedLabel

DEMO_SERVER = "demo"
USER_SERVERS_FILE = Path.home() / ".config" / "pydrum" / "servers.txt"   # servers added by hand
SERVER_RE = re.compile(r"^[A-Za-z0-9.\-]+:\d{1,5}$")
FREQ_PRESETS = ["-1", "0.05", "0.1", "0.2", "0.5", "1", "2", "3", "5", "10", "15", "20",
                "25", "30", "40", "50"]
COMMON_CHANNELS = ["HHZ", "EHZ", "BHZ", "SHZ", "HNZ", "HHN", "HHE", "EHN", "EHE"]


def read_servers(path: str) -> list[str]:
    servers = []
    try:
        for line in Path(path).read_text().splitlines():
            line = line.split("#")[0].strip()
            if line:
                servers.append(line if ":" in line else f"{line}:18000")
    except OSError:
        pass
    return servers


def normalize_server(text: str) -> str | None:
    """'host' or 'host:port' -> 'host:port' (port 18000 by default); None if invalid."""
    text = text.strip()
    if not text:
        return None
    if ":" not in text:
        text += ":18000"
    return text if SERVER_RE.match(text) else None


def save_user_server(server: str) -> None:
    servers = read_servers(str(USER_SERVERS_FILE))
    if server not in servers:
        USER_SERVERS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(USER_SERVERS_FILE, "a") as fh:
            fh.write(server + "\n")


def filter_spec(fmin: float, fmax: float) -> str:
    """-1 means 'not set': both -1 = no filter, fmin -1 = low-pass, fmax -1 = high-pass."""
    lo, hi = fmin > 0, fmax > 0
    if lo and hi:
        return f"bp:{fmin:g}:{fmax:g}"
    if hi:
        return f"lp:{fmax:g}"
    if lo:
        return f"hp:{fmin:g}"
    return ""


def spec_to_band(spec: str) -> tuple[float, float]:
    p = (spec or "").strip().lower().split(":")
    try:
        if p[0] == "bp":
            return float(p[1]), float(p[2])
        if p[0] == "hp":
            return float(p[1]), -1.0
        if p[0] == "lp":
            return -1.0, float(p[1])
    except (IndexError, ValueError):
        pass
    return -1.0, -1.0


class FlowLayout(QLayout):
    """Lays out widgets left to right, wrapping onto new lines when needed."""

    def __init__(self, parent=None, spacing: int = 6):
        super().__init__(parent)
        self._items = []
        self.setSpacing(spacing)

    def addItem(self, item):  # noqa: N802
        self._items.append(item)

    def count(self):
        return len(self._items)

    def itemAt(self, i):  # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):  # noqa: N802
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self):  # noqa: N802
        return True

    def heightForWidth(self, width):  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect):  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, False)

    def sizeHint(self):  # noqa: N802
        return self.minimumSize()

    def minimumSize(self):  # noqa: N802
        size = QSize()
        for it in self._items:
            size = size.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect, test_only):
        """Place the items in lines, each item vertically centred in its line."""
        m = self.contentsMargins()
        r = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        sp = self.spacing()
        lines, line, x = [], [], r.x()
        for it in self._items:
            w = it.sizeHint().width()
            if line and x + w > r.right() + 1:
                lines.append(line)
                line, x = [], r.x()
            line.append(it)
            x += w + sp
        if line:
            lines.append(line)
        y = r.y()
        for i, line in enumerate(lines):
            line_h = max(it.sizeHint().height() for it in line)
            x = r.x()
            for it in line:
                hint = it.sizeHint()
                if not test_only:
                    it.setGeometry(QRect(QPoint(x, y + (line_h - hint.height()) // 2), hint))
                x += hint.width() + sp
            y += line_h + (sp if i < len(lines) - 1 else 0)
        return y - rect.y() + m.bottom()


def _group(label: str, *widgets, tip: str = "") -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(3)
    if label:
        lbl = QLabel(label)
        lbl.setStyleSheet("color:#444")
        lay.addWidget(lbl)
    for x in widgets:
        lay.addWidget(x)
    if tip:
        w.setToolTip(tip)
    return w


def _combo(width: int, editable: bool = True) -> QComboBox:
    c = QComboBox()
    c.setEditable(editable)
    c.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    c.setMinimumWidth(width)
    c.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
    return c


class ControlPanel(QFrame):
    server_selected = Signal(str)                  # ask the app to load the stream list
    connect_requested = Signal(str, object)        # server, StreamId
    filter_changed = Signal(str)                   # filter spec ('' = none)
    scale_changed = Signal(float)
    spectrogram_toggled = Signal(bool)
    clip_toggled = Signal(bool)
    alarm_changed = Signal(bool, float, float, float)   # on, sta, lta, threshold
    sync_toggled = Signal(bool)
    geometry_changed = Signal(int, int)            # rows, minutes per row

    def __init__(self, args, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet("ControlPanel { background:#f4f6f8; }")
        self._streams: dict = {}
        self._stations: dict = {}

        # ---- server and channel
        self.cmb_server = _combo(200)
        servers = read_servers(args.servers)
        servers += [x for x in read_servers(str(USER_SERVERS_FILE)) if x not in servers]
        if args.server and args.server not in servers and args.server != DEMO_SERVER:
            servers.insert(0, args.server)
        self.cmb_server.addItems(servers + [DEMO_SERVER])
        self.cmb_server.setCurrentIndex(-1)
        self.cmb_server.lineEdit().setPlaceholderText("choose a SeedLink server")
        self.cmb_server.activated.connect(lambda _i: self._server_chosen())
        self.cmb_server.lineEdit().returnPressed.connect(self._server_chosen)
        self.btn_reload = QPushButton("↻")
        self.btn_reload.setToolTip("reload the stream list of the server")
        self.btn_reload.setFixedWidth(30)
        self.btn_reload.clicked.connect(self._server_chosen)
        self.btn_add = QPushButton("+")
        self.btn_add.setToolTip("add a SeedLink server by hand (host:port); it is remembered in "
                                f"{USER_SERVERS_FILE}")
        self.btn_add.setFixedWidth(30)
        self.btn_add.clicked.connect(self._add_server)

        self.cmb_net, self.cmb_sta = _combo(60), _combo(80)
        self.cmb_loc, self.cmb_cha = _combo(50), _combo(60)
        self.cmb_net.currentTextChanged.connect(self._net_changed)
        self.cmb_sta.currentTextChanged.connect(self._sta_changed)
        self.cmb_loc.currentTextChanged.connect(self._loc_changed)
        self.btn_connect = QPushButton("Connect")
        self.btn_connect.setDefault(True)
        self.btn_connect.clicked.connect(self._connect)
        self.lbl_info = ElidedLabel("")
        self.lbl_info.setStyleSheet("color:#666")
        self.lbl_info.setMaximumWidth(300)

        # ---- filter and scale
        fmin, fmax = spec_to_band(args.filter)
        self.cmb_fmin, self.cmb_fmax = _combo(60), _combo(60)
        for c, v in ((self.cmb_fmin, fmin), (self.cmb_fmax, fmax)):
            c.addItems(FREQ_PRESETS)
            c.setValidator(QDoubleValidator(-1.0, 10000.0, 4))
            c.setCurrentText(f"{v:g}")
            c.activated.connect(lambda _i: self._filter_edited())
            c.lineEdit().editingFinished.connect(self._filter_edited)
        self.spn_scale = QDoubleSpinBox()
        self.spn_scale.setDecimals(3)
        self.spn_scale.setRange(0.001, 1.0e7)
        self.spn_scale.setValue(args.scale)
        self.spn_scale.setKeyboardTracking(False)
        self.spn_scale.setMinimumWidth(80)
        self.spn_scale.valueChanged.connect(self.scale_changed)

        # ---- drum geometry (integers only)
        self.spn_rows, self.spn_minutes = QSpinBox(), QSpinBox()
        for sp, lo, hi, v in ((self.spn_rows, 1, 500, args.rows),
                              (self.spn_minutes, 1, 1440, args.minutes)):
            sp.setRange(lo, hi)
            sp.setValue(int(round(v)))
            sp.setKeyboardTracking(False)          # apply on Enter / focus out, not per digit
            sp.setMinimumWidth(60)
            sp.valueChanged.connect(self._geometry_edited)

        self.chk_spec = QCheckBox("Spectrogram")
        self.chk_spec.setChecked(args.spectrogram)
        self.chk_spec.toggled.connect(self.spectrogram_toggled)
        self.chk_clip = QCheckBox("Clip")
        self.chk_clip.setChecked(args.clip)
        self.chk_clip.toggled.connect(self.clip_toggled)
        self.chk_sync = QCheckBox("Sync")
        self.chk_sync.setToolTip("send and receive the zoom commands of the other pyDrum "
                                 "instances (UDP broadcast)")
        self.chk_sync.setChecked(not args.no_sync)
        self.chk_sync.toggled.connect(self.sync_toggled)

        # ---- alarm
        self.chk_alarm = QCheckBox("Alarm")
        self.chk_alarm.setChecked(args.alarm)
        self.ed_sta, self.ed_lta, self.ed_thr = QLineEdit(), QLineEdit(), QLineEdit()
        for ed, v in ((self.ed_sta, args.sta_len), (self.ed_lta, args.lta_len),
                      (self.ed_thr, args.sta_lta)):
            ed.setText(f"{v:g}")
            ed.setValidator(QDoubleValidator(0.01, 100000.0, 3))
            ed.setFixedWidth(46)
            ed.editingFinished.connect(self._alarm_edited)
        self.chk_alarm.toggled.connect(lambda _on: self._alarm_edited())
        self.lbl_ratio = QLabel("")
        self.lbl_ratio.setStyleSheet("color:#666")
        self.lbl_ratio.setMinimumWidth(70)

        # three rows (each one wraps on its own in narrow windows):
        #   1. server and channel   2. display: filter, scale, spectrogram, clip
        #   3. drum size, synchronization, alarm
        row1 = FlowLayout(spacing=12)
        row1.addWidget(_group("Server", self.cmb_server, self.btn_reload, self.btn_add))
        row1.addWidget(_group("NET", self.cmb_net))
        row1.addWidget(_group("STA", self.cmb_sta))
        row1.addWidget(_group("LOC", self.cmb_loc))
        row1.addWidget(_group("CHA", self.cmb_cha))
        row1.addWidget(_group("", self.btn_connect, self.lbl_info))

        row2 = FlowLayout(spacing=12)
        row2.addWidget(_group("Filter Hz", self.cmb_fmin, QLabel("–"), self.cmb_fmax,
                              tip="lower and upper corner; -1 = not set "
                                  "(both -1: no filter, lower -1: low-pass, upper -1: high-pass)"))
        row2.addWidget(_group("Scale", self.spn_scale, QLabel("µm/s per cm")))
        row2.addWidget(_group("", self.chk_spec))
        row2.addWidget(_group("", self.chk_clip))

        row3 = FlowLayout(spacing=12)
        row3.addWidget(_group("Rows", self.spn_rows, QLabel("×"), self.spn_minutes,
                              QLabel("min"), tip="number of rows and minutes per row"))
        row3.addWidget(_group("", self.chk_sync))
        row3.addWidget(_group("", self.chk_alarm, QLabel("STA s"), self.ed_sta,
                              QLabel("LTA s"), self.ed_lta))
        row3.addWidget(_group("STA/LTA", self.ed_thr, self.lbl_ratio,
                              tip="alarm threshold; 'now' is the current STA/LTA value"))

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 6)
        lay.setSpacing(6)
        for i, row in enumerate((row1, row2, row3)):
            if i:
                sep = QFrame()
                sep.setFrameShape(QFrame.Shape.HLine)
                sep.setStyleSheet("color:#d0d4d8")
                lay.addWidget(sep)
            lay.addLayout(row)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)

        # pre-select what was given on the command line
        if args.server or args.demo:
            self.cmb_server.setCurrentText(DEMO_SERVER if args.demo else args.server)
        sid = args.stream_id
        if sid is not None:
            for c, v in ((self.cmb_net, sid.net), (self.cmb_sta, sid.sta),
                         (self.cmb_loc, sid.loc or "--"), (self.cmb_cha, sid.cha)):
                c.setCurrentText(v)

    # ------------------------------------------------------------- servers
    @property
    def server(self) -> str:
        s = self.cmb_server.currentText().strip()
        if s and s != DEMO_SERVER and ":" not in s:
            s += ":18000"
        return s

    def _add_server(self) -> None:
        from PySide6.QtWidgets import QInputDialog
        text, ok = QInputDialog.getText(self, "Add SeedLink server",
                                        "Server address (host:port, default port 18000):")
        if not ok:
            return
        server = normalize_server(text)
        if server is None:
            self.lbl_info.setText(f"invalid server address: {text.strip()!r}")
            return
        self.add_server(server, remember=True)
        self._server_chosen()

    def add_server(self, server: str, remember: bool = False) -> None:
        """Add a server to the list (before 'demo') and select it."""
        items = [self.cmb_server.itemText(i) for i in range(self.cmb_server.count())]
        if server not in items:
            self.cmb_server.insertItem(max(len(items) - 1, 0), server)
        self.cmb_server.setCurrentText(server)
        if remember:
            try:
                save_user_server(server)
            except OSError as exc:
                self.lbl_info.setText(f"cannot save the server list: {exc}")

    def _server_chosen(self) -> None:
        typed = self.cmb_server.currentText().strip()
        if typed and typed != DEMO_SERVER:            # an address typed in the box
            server = normalize_server(typed)
            if server is None:
                self.lbl_info.setText(f"invalid server address: {typed!r}")
                return
            self.add_server(server)
        if self.server:
            self.lbl_info.setText("loading stream list…")
            self.server_selected.emit(self.server)

    def set_streams(self, streams: dict, stations: dict) -> None:
        """Fill NET/STA/LOC/CHA from the server's stream list."""
        self._streams, self._stations = streams, stations
        keep = (self.cmb_net.currentText(), self.cmb_sta.currentText(),
                self.cmb_loc.currentText(), self.cmb_cha.currentText())
        nets = sorted({k[0] for k in streams} | {k[0] for k in stations})
        self._fill(self.cmb_net, nets, keep[0])
        self._net_changed(self.cmb_net.currentText(), prefer=keep)
        n = len(streams) or len(stations)
        what = "streams" if streams else "stations"
        self.lbl_info.setText(f"{n} {what}")

    def set_info(self, text: str) -> None:
        self.lbl_info.setText(text)

    @staticmethod
    def _fill(combo: QComboBox, items, prefer: str = "") -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(items)
        if prefer and prefer in items:
            combo.setCurrentText(prefer)
        elif items:
            combo.setCurrentIndex(0)
        combo.blockSignals(False)

    def _net_changed(self, net: str, prefer=None) -> None:
        stas = sorted({k[1] for k in self._streams if k[0] == net}
                      | {k[1] for k in self._stations if k[0] == net})
        self._fill(self.cmb_sta, stas, prefer[1] if prefer else "")
        self._sta_changed(self.cmb_sta.currentText(), prefer)

    def _sta_changed(self, sta: str, prefer=None) -> None:
        net = self.cmb_net.currentText()
        locs = sorted({k[2] or "--" for k in self._streams if k[:2] == (net, sta)})
        if not self._streams:
            locs = ["--", "00", "10"]
        self._fill(self.cmb_loc, locs, prefer[2] if prefer else "")
        self._loc_changed(self.cmb_loc.currentText(), prefer)

    def _loc_changed(self, loc: str, prefer=None) -> None:
        net, sta = self.cmb_net.currentText(), self.cmb_sta.currentText()
        loc = "" if loc == "--" else loc
        chas = sorted({k[3] for k in self._streams if k[:3] == (net, sta, loc)})
        if not self._streams:
            chas = list(COMMON_CHANNELS)
        best = prefer[3] if prefer and prefer[3] in chas else next(
            (c for c in ("HHZ", "EHZ", "BHZ", "SHZ") if c in chas),
            next((c for c in chas if c.endswith("Z")), ""))
        self._fill(self.cmb_cha, chas, best)

    def _connect(self) -> None:
        loc = self.cmb_loc.currentText().strip()
        text = ".".join([self.cmb_net.currentText().strip(), self.cmb_sta.currentText().strip(),
                         "" if loc == "--" else loc, self.cmb_cha.currentText().strip()])
        try:
            sid = StreamId.parse(text)
        except ValueError as exc:
            self.lbl_info.setText(str(exc))
            return
        if not (sid.net and sid.sta and sid.cha and self.server):
            self.lbl_info.setText("choose server, NET, STA and CHA")
            return
        self.connect_requested.emit(self.server, sid)

    # ------------------------------------------------------------- options
    def _filter_edited(self) -> None:
        try:
            fmin = float(self.cmb_fmin.currentText())
            fmax = float(self.cmb_fmax.currentText())
        except ValueError:
            return
        self.filter_changed.emit(filter_spec(fmin, fmax))

    def set_filter_band(self, spec: str) -> None:
        fmin, fmax = spec_to_band(spec)
        self.cmb_fmin.setCurrentText(f"{fmin:g}")
        self.cmb_fmax.setCurrentText(f"{fmax:g}")

    def _alarm_edited(self) -> None:
        try:
            sta, lta, thr = (float(e.text()) for e in (self.ed_sta, self.ed_lta, self.ed_thr))
        except ValueError:
            return
        if not (0 < sta < lta and thr > 0):
            self.lbl_ratio.setText("need STA < LTA")
            return
        self.alarm_changed.emit(self.chk_alarm.isChecked(), sta, lta, thr)

    def _geometry_edited(self, _value=None) -> None:
        self.geometry_changed.emit(self.spn_rows.value(), self.spn_minutes.value())

    def set_sync_checked(self, on: bool) -> None:
        self.chk_sync.blockSignals(True)
        self.chk_sync.setChecked(on)
        self.chk_sync.blockSignals(False)

    def set_ratio(self, ratio: float | None, alarm: bool = False) -> None:
        if ratio is None or not self.chk_alarm.isChecked():
            self.lbl_ratio.setText("")
            return
        self.lbl_ratio.setText(f"now {ratio:.1f}")
        self.lbl_ratio.setStyleSheet("color:#c62828; font-weight:bold" if alarm else "color:#666")
