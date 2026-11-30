"""Startup parameters: command line + optional TOML configuration file.

Every command-line option may appear in the TOML file under the same name
(dashes replaced by underscores). The command line takes precedence.
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_SERVERS_FILE = Path(__file__).with_name("servers.txt")


def on_off(value) -> bool:
    """Parse on/off switches (also true/false, yes/no, 1/0; TOML booleans)."""
    if isinstance(value, bool):
        return value
    v = str(value).strip().lower()
    if v in ("on", "true", "yes", "1"):
        return True
    if v in ("off", "false", "no", "0", ""):
        return False
    raise argparse.ArgumentTypeError(f"expected on or off, got '{value}'")


@dataclass
class StreamId:
    net: str
    sta: str
    loc: str
    cha: str

    @classmethod
    def parse(cls, text: str) -> "StreamId":
        parts = text.strip().split(".")
        if len(parts) != 4:
            raise ValueError(
                f"Invalid stream '{text}': use NET.STA.LOC.CHA (e.g. IU.ANMO.00.BHZ or IV.TDG..HHZ)")
        net, sta, loc, cha = parts
        if loc == "--":
            loc = ""
        return cls(net, sta, loc, cha)

    @property
    def seed_id(self) -> str:
        return f"{self.net}.{self.sta}.{self.loc}.{self.cha}"

    @property
    def seedlink_selector(self) -> str:
        # SeedLink selector: LLCCC (location + channel)
        return f"{self.loc}{self.cha}"

    def matches(self, net, sta, loc, cha) -> bool:
        loc = "" if loc in ("--", None) else loc
        return (net, sta, loc, cha) == (self.net, self.sta, self.loc, self.cha)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pydrum",
        description="pyDrum - interactive seismic helicorder fed by a SeedLink server. "
                    "Without --stream (or with --interactive) it starts in interactive mode, "
                    "with a panel to choose server, channel, filter and display options.")
    p.add_argument("--config", "-c", help="TOML configuration file")
    p.add_argument("--interactive", "-i", action="store_true",
                   help="interactive mode (default when no stream is given)")
    p.add_argument("--servers", default=str(DEFAULT_SERVERS_FILE),
                   help="file with the SeedLink servers offered in interactive mode, "
                        "one host:port per line (default: the list shipped with pyDrum)")

    g = p.add_argument_group("data source")
    g.add_argument("--server", "-s", help="SeedLink server host[:port] (default port 18000)")
    g.add_argument("--stream", "-S", help="channel to display, NET.STA.LOC.CHA (LOC may be empty)")
    g.add_argument("--no-backfill", action="store_true",
                   help="do not request past data from the server at startup (SeedLink TIME command)")
    g.add_argument("--demo", action="store_true",
                   help="use a synthetic signal generator instead of a SeedLink server")

    g = p.add_argument_group("helicorder")
    g.add_argument("--rows", "-X", type=float, default=24,
                   help="number of traces (default 24; rounded to an integer)")
    g.add_argument("--minutes", "-Y", type=float, default=60,
                   help="length of each trace in minutes (default 60; rounded to an integer)")
    g.add_argument("--scale", type=float, default=20.0,
                   help="amplitude scale in µm/s of ground velocity per cm on the screen "
                        "(default 20); uses the instrument sensitivity from the station metadata")
    g.add_argument("--sensitivity", type=float,
                   help="instrument sensitivity in counts per m/s, if the metadata cannot be "
                        "found (default: looked up from FDSN)")
    g.add_argument("--clip", type=on_off, default=False, metavar="on|off",
                   help="clip the seismograms so they do not invade the adjacent rows (default off)")
    g.add_argument("--filter", default="bp:5:20",
                   help="Butterworth filter: 'bp:5:20' (default), 'hp:0.5', 'lp:5', "
                        "or 'none' for no filter")
    g.add_argument("--spectrogram", type=on_off, default=False, metavar="on|off",
                   help="draw a spectrogram in each row instead of the seismogram (default off)")
    g.add_argument("--spec-wlen", type=float, default=5.0,
                   help="window length in s for the spectrogram rows (default 5)")
    g.add_argument("--colors", default="#000000,#c62828,#1565c0,#2e7d32",
                   help="alternating trace colors, comma separated")
    g.add_argument("--grid-minutes", type=float, default=0,
                   help="spacing of the vertical grid lines in minutes (0 = automatic)")

    g = p.add_argument_group("STA/LTA alarm")
    g.add_argument("--alarm", type=on_off, default=False, metavar="on|off",
                   help="real-time STA/LTA with a chirp sound when it exceeds the threshold "
                        "(default off)")
    g.add_argument("--sta-len", type=float, default=1.0, help="STA window in s (default 1)")
    g.add_argument("--lta-len", type=float, default=30.0, help="LTA window in s (default 30)")
    g.add_argument("--sta-lta", type=float, default=3.0,
                   help="STA/LTA threshold for the alarm (default 3)")

    g = p.add_argument_group("header and map")
    g.add_argument("--area", default="", help="area name shown in the window title (e.g. 'Tenerife')")
    g.add_argument("--lat", type=float,
                   help="station latitude (default: obtained from the server / FDSN metadata)")
    g.add_argument("--lon", type=float, help="station longitude")
    g.add_argument("--fdsn", "--metadata", dest="fdsn", default="",
                   help="metadata service to query first for coordinates and sensitivity: an "
                        "FDSN service (name or URL) or a SeisComP ArcLink server "
                        "(arclink:host:port). Default: the data centre of the SeedLink server, "
                        "then EIDA and EarthScope")
    g.add_argument("--map-zoom", type=int, default=8, help="initial map zoom level, 0 (whole world) to 18 (default 8); the mouse wheel changes it")
    g.add_argument("--tile-url", default="https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                   help="map tile URL")
    g.add_argument("--no-map", action="store_true", help="hide the map")

    g = p.add_argument_group("UDP synchronization")
    g.add_argument("--sync", type=on_off, default=False, metavar="on|off",
                   help="send and receive the zoom commands of the other pyDrum instances "
                        "(default off)")
    g.add_argument("--udp-port", type=int, default=18555, help="UDP broadcast port (default 18555)")
    g.add_argument("--broadcast", default="auto",
                   help="comma-separated broadcast addresses (e.g. 192.168.1.255); 'auto' "
                        "(default) = broadcast address of every active network interface; "
                        "'none' = neither send nor receive synchronization messages")
    g.add_argument("--group", default="pydrum",
                   help="synchronization group: only pyDrum instances in the same group exchange messages")
    g.add_argument("--sync-interval", type=float, default=2.0,
                   help="seconds between state retransmissions while a zoom window "
                        "is open (default 2)")
    g.add_argument("--close-repeat", type=float, default=10.0,
                   help="how many seconds to keep retransmitting the close message (default 10)")
    g.add_argument("--no-sync", action="store_true",
                   help="disable UDP synchronization (the default; same as --sync off)")
    g.add_argument("--verbose", "-v", action="store_true", help="verbose logging (including UDP)")
    return p


def parse_args(argv=None) -> argparse.Namespace:
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    pre, _ = parser.parse_known_args(argv)
    if pre.config:
        with open(pre.config, "rb") as fh:
            cfg = tomllib.load(fh)
        known = {a.dest for a in parser._actions}
        defaults = {}
        for k, v in cfg.items():
            key = k.replace("-", "_")
            if key not in known:
                parser.error(f"unknown parameter in configuration file: {k}")
            defaults[key] = v
        parser.set_defaults(**defaults)
    args = parser.parse_args(argv)

    if not args.stream:
        args.interactive = True             # nothing to show: let the user choose
    args.stream_id = None
    if args.stream:
        try:
            args.stream_id = StreamId.parse(args.stream)
        except ValueError as exc:
            parser.error(str(exc))
    if not args.interactive and not args.demo and not args.server:
        parser.error("please specify --server host:port, --demo or --interactive")
    if args.server and args.server != "demo" and ":" not in args.server:
        args.server = f"{args.server}:18000"
    if args.server == "demo":
        args.demo = True
    for name in ("clip", "spectrogram", "alarm", "sync"):     # TOML may give strings or booleans
        try:
            setattr(args, name, on_off(getattr(args, name)))
        except argparse.ArgumentTypeError as exc:
            parser.error(f"--{name}: {exc}")
    if args.scale <= 0 or args.spec_wlen <= 0:
        parser.error("--scale and --spec-wlen must be positive")
    if args.sta_len <= 0 or args.lta_len <= args.sta_len or args.sta_lta <= 0:
        parser.error("STA/LTA: need 0 < --sta-len < --lta-len and --sta-lta > 0")
    args.rows, args.minutes = int(round(args.rows)), int(round(args.minutes))   # integers only
    if args.rows < 1 or args.minutes < 1:
        parser.error("--rows and --minutes must be at least 1")
    if not args.sync or str(args.broadcast).strip().lower() in ("none", "off", "no", ""):
        args.no_sync = True
    from .buffer import StreamFilter
    if (args.filter or "").strip().lower() in ("none", "no", "off", "0"):
        args.filter = ""
    err = StreamFilter.validate(args.filter or "", None)
    if err:
        parser.error(f"--filter: {err}")
    args.color_list = [c.strip() for c in args.colors.split(",") if c.strip()] or ["#000000"]
    return args
