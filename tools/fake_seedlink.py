"""Minimal SeedLink server to test pyDrum without a real network.

Serves a single synthetic channel in real time (512-byte miniSEED records).
Supports HELLO, STATION, SELECT, DATA/TIME, INFO, END, BYE.

    python tools/fake_seedlink.py --port 18000 --stream XX.FAKE..HHZ
    python -m pydrum -s localhost:18000 -S XX.FAKE..HHZ
"""

import argparse
import io
import socket
import threading
import time

import numpy as np
from obspy import Stream, Trace, UTCDateTime

FS = 100.0


def make_records(net, sta, loc, cha, t0, data):
    tr = Trace(np.asarray(data, dtype=np.int32),
               header=dict(network=net, station=sta, location=loc, channel=cha,
                           sampling_rate=FS, starttime=UTCDateTime(t0)))
    buf = io.BytesIO()
    Stream([tr]).write(buf, format="MSEED", reclen=512, encoding="STEIM2")
    raw = buf.getvalue()
    return [raw[i:i + 512] for i in range(0, len(raw), 512)]


def synth(t0, n):
    t = t0 + np.arange(n) / FS
    x = 300 * np.random.default_rng(int(t0 * 10)).normal(size=n) + 800 * np.sin(2 * np.pi * 0.2 * t)
    ph = t % 300.0                                    # one "event" every 5 minutes
    x += np.where(ph > 0, 20000 * np.exp(-ph / 6) * np.sin(2 * np.pi * 6 * ph), 0) * (ph < 40)
    return x


def info_packets(args):
    """INFO STATIONS/STREAMS answer: XML split into 512-byte ASCII miniSEED records."""
    net, sta, loc, cha = args.stream.split(".")
    now = UTCDateTime()
    fmt = "%Y/%m/%d %H:%M:%S.0000"
    xml = (f'<?xml version="1.0"?><seedlink software="fake pyDrum test server">'
           f'<station name="{sta}" network="{net}" description="fake station">'
           f'<stream location="{loc}" seedname="{cha}" type="D" '
           f'begin_time="{(now - args.max_backfill).strftime(fmt)}" '
           f'end_time="{now.strftime(fmt)}"/></station></seedlink>').encode()
    chunks = [xml[i:i + 400] for i in range(0, len(xml), 400)]
    out = []
    for k, c in enumerate(chunks):
        tr = Trace(np.frombuffer(c, dtype="S1").copy(),
                   header=dict(network=net, station=sta, location="", channel="LOG",
                               starttime=now))
        buf = io.BytesIO()
        Stream([tr]).write(buf, format="MSEED", reclen=512, encoding="ASCII")
        rec = buf.getvalue()[:512]
        out.append(b"SLINFO" + (b" *" if k < len(chunks) - 1 else b"  ") + rec)
    return out


def serve(conn, args):
    net, sta, loc, cha = args.stream.split(".")
    begin = None
    seq = 0
    buf = b""
    while True:
        # SeedLink commands end with \r (sometimes \r\n)
        while not any(c in buf for c in (b"\r", b"\n")):
            chunk = conn.recv(1024)
            if not chunk:
                return
            buf += chunk
        i = min(buf.find(c) for c in (b"\r", b"\n") if c in buf)
        line, buf = buf[:i], buf[i + 1:].lstrip(b"\r\n")
        cmd = line.decode(errors="ignore").strip()
        if not cmd:
            continue
        print("<<", cmd)
        up = cmd.upper()
        if up == "HELLO":
            conn.sendall(b"SeedLink v3.1 (2026.0 fake) :: SLPROTO:3.1 CAP\r\nfake pyDrum test server\r\n")
        elif up.startswith(("STATION", "SELECT", "DATA", "FETCH")):
            conn.sendall(b"OK\r\n")
        elif up.startswith("TIME"):
            p = cmd.split()[1].split(",")
            begin = UTCDateTime(*[int(float(v)) for v in p]).timestamp
            conn.sendall(b"OK\r\n")
        elif up.startswith("INFO"):
            for pkt in info_packets(args):
                conn.sendall(pkt)
        elif up == "END":
            break
        elif up == "BYE":
            return
        else:
            conn.sendall(b"ERROR\r\n")
    now = time.time()
    t = begin if begin is not None else now - 10
    t = max(t, now - args.max_backfill)
    t = float(np.floor(t))
    chunk = 10.0
    while True:
        now = time.time()
        if t + chunk > now:
            time.sleep(0.5)
            continue
        n = int(chunk * FS)
        for rec in make_records(net, sta, loc, cha, t, synth(t, n)):
            conn.sendall(b"SL" + f"{seq % 0xFFFFFF:06X}".encode() + rec)
            seq += 1
        t += chunk


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18000)
    ap.add_argument("--stream", default="XX.FAKE..HHZ")
    ap.add_argument("--max-backfill", type=float, default=6 * 3600)
    args = ap.parse_args()
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", args.port))
    srv.listen()
    print(f"fake SeedLink on :{args.port}, stream {args.stream}")
    while True:
        conn, addr = srv.accept()
        print("connection from", addr)
        threading.Thread(target=lambda: _safe(serve, conn, args), daemon=True).start()


def _safe(fn, conn, args):
    try:
        fn(conn, args)
    except (BrokenPipeError, ConnectionResetError):
        pass
    finally:
        conn.close()


if __name__ == "__main__":
    main()
