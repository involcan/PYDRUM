"""State-based synchronization between pyDrum instances over UDP broadcast.

Every message carries the COMPLETE STATE of the zoom window, not a command:

    {"app": "pydrum", "v": 2, "group": "...", "sender": "<uuid>", "host": "...",
     "ver": <int>,                       # state version (ms, monotonic)
     "open": true|false,
     "stack": [[t1, t2], ...],           # zoom stack (epoch s); empty when closed
     "mode": "trace"|"spectrogram"}

Reliability without acknowledgements:
  * whoever performs an action becomes the "owner" of the state and sends it
    immediately plus a short burst of repetitions (BURST_MS);
  * while the window stays open, the owner repeats the state every
    `interval` seconds (heartbeat): anyone who missed the burst, or was
    started later, catches up at the next heartbeat;
  * the "closed" state is repeated for `close_repeat` seconds, then silence:
    nothing is sent while no zoom window is open;
  * receivers apply a state only if its version is newer than the one they
    know, so duplicates and out-of-order messages are ignored. On receiving a
    newer state, a previous owner stops transmitting.

The version is a hybrid clock: max(now in ms, last seen version + 1), with
the sender id as tie-breaker. It stays valid when a pyDrum is restarted
(workstation clocks should be kept in sync with NTP).

With `--broadcast auto` (default) the message is sent to the broadcast
address of every active network interface, so it also works on machines with
several network cards; duplicates are discarded by version.
All pyDrum instances bind to the same port in shared mode (SO_REUSEADDR, plus
SO_REUSEPORT where needed), so several copies on the same machine all receive
the messages.
"""

from __future__ import annotations

import json
import logging
import socket
import time
import uuid
from dataclasses import dataclass, field

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtNetwork import QAbstractSocket, QHostAddress, QNetworkInterface, QUdpSocket

log = logging.getLogger(__name__)

BURST_MS = (150, 400, 1000)     # repetitions after the immediate send


@dataclass
class ZoomState:
    open: bool = False
    stack: list = field(default_factory=list)
    mode: str = "trace"


def broadcast_targets(spec: str) -> list[QHostAddress]:
    """Destination addresses: 'auto', one address, or several comma-separated addresses."""
    if spec.strip().lower() != "auto":
        return [QHostAddress(a.strip()) for a in spec.split(",") if a.strip()]
    out, seen = [], set()
    flags = QNetworkInterface.InterfaceFlag
    for iface in QNetworkInterface.allInterfaces():
        f = iface.flags()
        if not (f & flags.IsUp and f & flags.IsRunning and f & flags.CanBroadcast) or f & flags.IsLoopBack:
            continue
        for entry in iface.addressEntries():
            ip = entry.ip()
            if ip.protocol() != QAbstractSocket.NetworkLayerProtocol.IPv4Protocol:
                continue
            bc = entry.broadcast()
            if not bc.isNull() and bc.toString() not in seen:
                seen.add(bc.toString())
                out.append(bc)
    if not out:
        out = [QHostAddress("255.255.255.255")]
    return out


class UdpSync(QObject):
    state_received = Signal(object)      # ZoomState applied from another pyDrum

    def __init__(self, port: int, broadcast: str, group: str, interval: float = 2.0,
                 close_repeat: float = 10.0, parent=None):
        super().__init__(parent)
        self.port = port
        self.group = group
        self.interval = max(0.2, interval)
        self.close_repeat = max(0.0, close_repeat)
        self.sender_id = uuid.uuid4().hex
        self.host = socket.gethostname()
        self.targets = broadcast_targets(broadcast)

        self.state = ZoomState()
        self.ver = (0, "")                # (version, sender) of the current state
        self.owner = False                # True if this pyDrum must retransmit
        self._close_until = 0.0
        self.stats = {"sent": 0, "applied": 0, "dup": 0, "old": 0}
        self.last_rx: float | None = None
        self.last_rx_host = ""

        self.sock = QUdpSocket(self)
        ok = self.sock.bind(
            QHostAddress(QHostAddress.SpecialAddress.AnyIPv4), port,
            QAbstractSocket.BindFlag.ShareAddress | QAbstractSocket.BindFlag.ReuseAddressHint)
        self.ok = bool(ok)
        if not ok:
            log.error("UDP: cannot open port %d: %s", port, self.sock.errorString())
        else:
            log.info("UDP sync: port %d, destinations %s, group '%s', heartbeat %.1f s, "
                     "close repeated for %.0f s", port,
                     ", ".join(a.toString() for a in self.targets), group,
                     self.interval, self.close_repeat)
        self.sock.readyRead.connect(self._read)

        self._hb = QTimer(self)
        self._hb.timeout.connect(self._heartbeat)

    # --------------------------------------------------------------- version
    def close(self) -> None:
        """Stop sending and receiving (the socket is released)."""
        self._hb.stop()
        self.owner = False
        try:
            self.sock.readyRead.disconnect(self._read)
        except (RuntimeError, TypeError):
            pass
        self.sock.close()

    def _next_version(self) -> int:
        return max(int(time.time() * 1000), self.ver[0] + 1)

    # ------------------------------------------------------------------ send
    def publish(self, open_: bool, stack, mode: str) -> None:
        """New state decided locally: broadcast it and become its owner."""
        self.state = ZoomState(open_, [list(map(float, x)) for x in stack] if open_ else [], mode)
        self.ver = (self._next_version(), self.sender_id)
        self.owner = True
        if not open_:
            self._close_until = time.time() + self.close_repeat
        self._send()
        v = self.ver
        for ms in BURST_MS:
            QTimer.singleShot(ms, lambda v=v: self._send() if self.owner and self.ver == v else None)
        self._hb.start(int(self.interval * 1000))

    def _heartbeat(self) -> None:
        if not self.owner:
            self._hb.stop()
            return
        if not self.state.open and time.time() >= self._close_until:
            self._hb.stop()            # close broadcast long enough: go silent
            self.owner = False
            log.debug("UDP: stopped retransmitting close")
            return
        self._send()

    def _send(self) -> None:
        msg = {"app": "pydrum", "v": 2, "group": self.group, "sender": self.sender_id,
               "host": self.host, "ver": self.ver[0], "open": self.state.open,
               "stack": self.state.stack, "mode": self.state.mode}
        data = json.dumps(msg, separators=(",", ":")).encode()
        for addr in self.targets:
            if self.sock.writeDatagram(data, addr, self.port) < 0:
                log.warning("UDP: send to %s failed: %s", addr.toString(), self.sock.errorString())
        self.stats["sent"] += 1

    # --------------------------------------------------------------- receive
    def _read(self) -> None:
        while self.sock.hasPendingDatagrams():
            dg = self.sock.receiveDatagram()
            try:
                msg = json.loads(bytes(dg.data()).decode())
            except (ValueError, UnicodeDecodeError):
                continue
            if (not isinstance(msg, dict) or msg.get("app") != "pydrum" or msg.get("v") != 2
                    or msg.get("group") != self.group or msg.get("sender") == self.sender_id):
                continue
            try:
                ver = (int(msg["ver"]), str(msg["sender"]))
                st = ZoomState(bool(msg["open"]),
                               [[float(a), float(b)] for a, b in msg.get("stack", [])],
                               str(msg.get("mode", "trace")))
            except (KeyError, TypeError, ValueError):
                log.warning("UDP: malformed message from %s", dg.senderAddress().toString())
                continue
            self.last_rx, self.last_rx_host = time.time(), str(msg.get("host", ""))
            if ver == self.ver:
                self.stats["dup"] += 1
                continue
            if ver < self.ver:
                self.stats["old"] += 1
                log.debug("UDP: older state ignored (%s < %s)", ver, self.ver)
                continue
            if st.open and not st.stack:
                continue
            self.ver = ver
            self.state = st
            if self.owner:
                log.info("UDP: newer state from %s, stopping retransmission", msg.get("host"))
            self.owner = False
            self._hb.stop()
            self.stats["applied"] += 1
            log.info("UDP: applying state from %s: %s", msg.get("host"),
                     f"open, level {len(st.stack)}, {st.mode}" if st.open else "closed")
            self.state_received.emit(st)

    def status_text(self) -> str:
        if self.owner:
            return "sync: transmitting" if self.state.open else "sync: broadcasting close"
        if self.last_rx is not None and time.time() - self.last_rx < 3 * self.interval + 1:
            return f"sync: receiving from {self.last_rx_host}"
        return "sync: listening"
