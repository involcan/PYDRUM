"""Startup parameters: command line + optional TOML configuration file.

Every command-line option may appear in the TOML file under the same name
(dashes replaced by underscores). The command line takes precedence.
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from dataclasses import dataclass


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
        description="pyDrum - interactive seismic helicorder fed by a SeedLink server.")
    p.add_argument("--config", "-c", help="TOML configuration file")

    g = p.add_argument_group("data source")
    g.add_argument("--server", "-s", help="SeedLink server host[:port] (default port 18000)")
    g.add_argument("--stream", "-S", help="channel to display, NET.STA.LOC.CHA (LOC may be empty)")
    g.add_argument("--no-backfill", action="store_true",
                   help="do not request past data from the server at startup (SeedLink TIME command)")
    g.add_argument("--demo", action="store_true",
                   help="use a synthetic signal generator instead of a SeedLink server")

    g = p.add_argument_group("helicorder")
    g.add_argument("--rows", "-X", type=int, default=24, help="number of traces (default 24)")
    g.add_argument("--minutes", "-Y", type=float, default=60.0,
                   help="length of each trace in minutes (default 60)")
    g.add_argument("--scale", type=float, default=1e-4,
                   help="amplitude multiplication factor: signal units -> trace spacing "
                        "(default 1e-4, i.e. 10000 counts = 1 trace spacing)")
    g.add_argument("--clip", type=float, default=1.5,
                   help="amplitude clip in multiples of the trace spacing (0 = no clipping)")
    g.add_argument("--filter", default="bp:5:20",
                   help="Butterworth filter, fixed for the session: 'bp:5:20' (default), "
                        "'hp:0.5', 'lp:5', or 'none' for no filter")
    g.add_argument("--colors", default="#000000,#c62828,#1565c0,#2e7d32",
                   help="alternating trace colors, comma separated")
    g.add_argument("--grid-minutes", type=float, default=0,
                   help="spacing of the vertical grid lines in minutes (0 = automatic)")

    g = p.add_argument_group("header and map")
    g.add_argument("--area", default="", help="area name shown in the window title (e.g. 'Tenerife')")
    g.add_argument("--lat", type=float, help="station latitude (the map is shown only when coordinates are given)")
    g.add_argument("--lon", type=float, help="station longitude")
    g.add_argument("--fdsn", default="",
                   help="URL or name of an FDSN service used to look up the coordinates for the map (e.g. 'INGV', 'IRIS')")
    g.add_argument("--map-zoom", type=int, default=8, help="initial map zoom level")
    g.add_argument("--tile-url", default="https://tile.openstreetmap.org/{z}/{x}/{y}.png",
                   help="map tile URL")
    g.add_argument("--no-map", action="store_true", help="hide the map")

    g = p.add_argument_group("UDP synchronization")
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
    g.add_argument("--no-sync", action="store_true", help="disable UDP synchronization (same as --broadcast none)")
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
        parser.error("please specify --stream NET.STA.LOC.CHA")
    try:
        args.stream_id = StreamId.parse(args.stream)
    except ValueError as exc:
        parser.error(str(exc))
    if not args.demo and not args.server:
        parser.error("please specify --server host:port or --demo")
    if args.server and ":" not in args.server:
        args.server = f"{args.server}:18000"
    if args.rows < 1 or args.minutes <= 0:
        parser.error("--rows and --minutes must be positive")
    if str(args.broadcast).strip().lower() in ("none", "off", "no", ""):
        args.no_sync = True
    from .buffer import StreamFilter
    if (args.filter or "").strip().lower() in ("none", "no", "off", "0"):
        args.filter = ""
    err = StreamFilter.validate(args.filter or "", None)
    if err:
        parser.error(f"--filter: {err}")
    args.color_list = [c.strip() for c in args.colors.split(",") if c.strip()] or ["#000000"]
    return args
