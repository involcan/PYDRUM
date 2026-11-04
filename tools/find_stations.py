#!/usr/bin/env python
"""Find the stations served by a SeedLink server within a given radius of a point.

A SeedLink server lists its streams (INFO STREAMS) but not their coordinates, so
the coordinates are taken from an FDSN station web service, network by network,
for the networks present on the server. By default the EIDA routing service is
used, which covers all EIDA nodes (GEOFON, INGV, ODC, RESIF...). Distances are
computed locally and the result is sorted by distance.

Examples
--------
    # 100 km around Mt. Etna, streams on GEOFON
    python tools/find_stations.py --lat 37.75 --lon 15.0 --radius 100

    # 50 km around Tenerife, any channel, also show channels not on the server
    python tools/find_stations.py --lat 28.27 --lon -16.64 --radius 50 \\
        --channel "*" --all

    # EarthScope server with EarthScope metadata, CSV output
    python tools/find_stations.py --server rtserve.earthscope.org:18000 \\
        --fdsn EARTHSCOPE --lat 34.95 --lon -106.46 --radius 300 --csv anmo.csv

    # print ready-to-use pydrum commands
    python tools/find_stations.py --lat 52.5 --lon 13.4 --radius 150 --pydrum
"""

from __future__ import annotations

import argparse
import csv
import fnmatch
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from obspy import UTCDateTime
from obspy.geodetics import gps2dist_azimuth


@dataclass
class Row:
    seed_id: str
    lat: float | None
    lon: float | None
    elev: float | None
    dist_km: float | None
    azimuth: float | None
    fs: float | None
    site: str
    last_data: UTCDateTime | None
    on_server: bool


# ------------------------------------------------------------------ SeedLink
def _sl_time(text: str | None) -> UTCDateTime | None:
    if not text:
        return None
    try:
        return UTCDateTime(text.strip().replace("/", "-"))
    except Exception:  # noqa: BLE001
        return None


def seedlink_streams(server: str, timeout: float = 30.0):
    """Return ({(net, sta, loc, cha): last_data_time}, {(net, sta)}) from INFO requests.

    Some servers refuse INFO STREAMS to anonymous clients: in that case only the
    station list (INFO STATIONS) is returned and the stream dict is empty.
    """
    from obspy.clients.seedlink.easyseedlink import EasySeedLinkClient

    def info(level: str) -> str:
        client = EasySeedLinkClient(server, autoconnect=False)
        client.conn.timeout = timeout       # ObsPy 1.5 fails with the default None
        client.connect()
        try:
            return client.get_info(level)
        finally:
            client.close()

    streams, stations = {}, set()
    try:
        root = ET.fromstring(info("STREAMS"))
        for st in root.iter("station"):
            net, sta = st.get("network", "").strip(), st.get("name", "").strip()
            stations.add((net, sta))
            for s in st.iter("stream"):
                if s.get("type", "D") != "D":
                    continue
                key = (net, sta, s.get("location", "").strip(), s.get("seedname", "").strip())
                streams[key] = _sl_time(s.get("end_time"))
    except Exception as exc:  # noqa: BLE001
        print(f"INFO STREAMS not available ({exc}); falling back to INFO STATIONS",
              file=sys.stderr)
        root = ET.fromstring(info("STATIONS"))
        for st in root.iter("station"):
            stations.add((st.get("network", "").strip(), st.get("name", "").strip()))
    return streams, stations


# --------------------------------------------------------------------- FDSN
def _client(service: str):
    from obspy.clients.fdsn import Client, RoutingClient
    if service.lower() in ("eida-routing", "iris-federator"):
        return RoutingClient(service.lower())
    return Client(service, timeout=120)


def fdsn_channels(service: str, networks, channel: str, verbose: bool = True):
    """Metadata of the channels currently operating in the given networks.

    No geographic or time filter is sent to the service (the EIDA routing service
    does not handle radial searches reliably and may answer 204 "no data"): the
    distance and the operating epoch are checked locally. The request is made one
    network at a time, so a network unknown to the service does not spoil the rest.
    """
    from obspy.clients.fdsn.header import FDSNNoDataException

    client = _client(service)
    now = UTCDateTime()
    out = {}
    nets = sorted(networks)
    for i, code in enumerate(nets, 1):
        if verbose:
            print(f"\r  network {code:<3} ({i}/{len(nets)})", end="", file=sys.stderr)
        try:
            inv = client.get_stations(network=code, station="*", channel=channel,
                                      level="channel")
        except FDSNNoDataException:
            continue
        except Exception as exc:  # noqa: BLE001
            print(f"\n  network {code}: request failed ({exc})", file=sys.stderr)
            continue
        for net in inv:
            for sta in net:
                site = sta.site.name or ""
                for ch in sta:
                    if ch.end_date is not None and ch.end_date < now:
                        continue                        # closed epoch
                    if ch.start_date is not None and ch.start_date > now:
                        continue
                    key = (net.code, sta.code, ch.location_code.strip(), ch.code)
                    out[key] = (
                        ch.latitude if ch.latitude is not None else sta.latitude,
                        ch.longitude if ch.longitude is not None else sta.longitude,
                        ch.elevation if ch.elevation is not None else sta.elevation,
                        ch.sample_rate, site)
    if verbose:
        print(file=sys.stderr)
    return out


# --------------------------------------------------------------------- main
def build_rows(meta, streams, stations, lat0, lon0, radius_km, channel, show_all):
    patterns = [p.strip() for p in channel.split(",") if p.strip()] or ["*"]
    rows = []
    for key, (lat, lon, elev, fs, site) in meta.items():
        net, sta, loc, cha = key
        if not any(fnmatch.fnmatch(cha, p) for p in patterns):
            continue
        if streams:
            on_server = key in streams
            last = streams.get(key)
        else:                                  # station-level information only
            on_server = (net, sta) in stations
            last = None
        if not on_server and not show_all:
            continue
        dist_m, az, _ = gps2dist_azimuth(lat0, lon0, lat, lon)
        if dist_m / 1000.0 > radius_km:
            continue
        rows.append(Row(f"{net}.{sta}.{loc}.{cha}", lat, lon, elev, dist_m / 1000.0, az,
                        fs, site, last, on_server))
    rows.sort(key=lambda r: (r.dist_km, r.seed_id))
    return rows


def print_table(rows, now, max_age_min):
    hdr = f"{'stream':<20} {'dist km':>8} {'az':>5} {'lat':>9} {'lon':>10} {'elev m':>7} " \
          f"{'fs Hz':>6}  {'last data (UTC)':<20} {'status':<10} site"
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        if not r.on_server:
            status = "not served"
        elif r.last_data is None:
            status = "served"
        elif now - r.last_data <= max_age_min * 60:
            status = "live"
        else:
            status = "stale"
        last = r.last_data.strftime("%Y-%m-%d %H:%M:%S") if r.last_data else "-"
        print(f"{r.seed_id:<20} {r.dist_km:8.1f} {r.azimuth:5.0f} {r.lat:9.4f} {r.lon:10.4f} "
              f"{(r.elev or 0):7.0f} {(r.fs or 0):6g}  {last:<20} {status:<10} {r.site}")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="List the stations served by a SeedLink server within a radius of a point.",
        formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__.split("Examples")[1])
    ap.add_argument("--server", "-s", default="geofon.gfz.de:18000",
                    help="SeedLink server host[:port] (default geofon.gfz.de:18000)")
    ap.add_argument("--lat", type=float, required=True, help="latitude of the centre (deg)")
    ap.add_argument("--lon", type=float, required=True, help="longitude of the centre (deg)")
    ap.add_argument("--radius", "-r", type=float, required=True, help="search radius (km)")
    ap.add_argument("--channel", "-C", default="?HZ",
                    help="channel pattern(s), comma separated, wildcards * and ? "
                         "(default '?HZ' = all vertical components)")
    ap.add_argument("--fdsn", default="eida-routing",
                    help="FDSN station service for coordinates: 'eida-routing' (default), "
                         "'iris-federator', an ObsPy name (GFZ, INGV, RESIF, ODC, EARTHSCOPE...) "
                         "or a base URL")
    ap.add_argument("--max-age", type=float, default=60.0,
                    help="minutes since the last sample for a stream to count as 'live' (default 60)")
    ap.add_argument("--live-only", action="store_true", help="show only live streams")
    ap.add_argument("--all", action="store_true",
                    help="also show channels in the area that the server does not provide "
                         "(only for the networks present on the server)")
    ap.add_argument("--csv", help="also write the result to this CSV file")
    ap.add_argument("--pydrum", action="store_true", help="print a pydrum command for each stream")
    ap.add_argument("--timeout", type=float, default=30.0, help="SeedLink timeout in s (default 30)")
    a = ap.parse_args(argv)

    server = a.server if ":" in a.server else f"{a.server}:18000"
    print(f"Querying SeedLink server {server} ...", file=sys.stderr)
    streams, stations = seedlink_streams(server, a.timeout)
    print(f"  {len(streams)} streams, {len(stations)} stations on the server", file=sys.stderr)

    networks = {net for net, _ in stations} | {k[0] for k in streams}
    print(f"Querying FDSN '{a.fdsn}' for the metadata of {len(networks)} networks ...",
          file=sys.stderr)
    meta = fdsn_channels(a.fdsn, networks, a.channel)
    if not meta:
        print("No metadata returned by the FDSN service: try another --fdsn "
              "(e.g. GFZ, INGV, EARTHSCOPE).", file=sys.stderr)
        return 1
    print(f"  metadata for {len(meta)} operating channels", file=sys.stderr)

    now = UTCDateTime()
    rows = build_rows(meta, streams, stations, a.lat, a.lon, a.radius, a.channel, a.all)
    if a.live_only:
        rows = [r for r in rows if r.on_server and r.last_data is not None
                and now - r.last_data <= a.max_age * 60]
    if not rows:
        print("No matching streams found.", file=sys.stderr)
        return 2

    print_table(rows, now, a.max_age)

    if a.csv:
        with open(a.csv, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["stream", "dist_km", "azimuth", "lat", "lon", "elev_m", "fs_hz",
                        "last_data_utc", "on_server", "site"])
            for r in rows:
                w.writerow([r.seed_id, f"{r.dist_km:.2f}", f"{r.azimuth:.1f}", r.lat, r.lon,
                            r.elev, r.fs, r.last_data.isoformat() if r.last_data else "",
                            r.on_server, r.site])
        print(f"\nWritten {len(rows)} rows to {a.csv}", file=sys.stderr)

    if a.pydrum:
        print()
        for r in rows:
            if r.on_server:
                print(f'pydrum -s {server} -S {r.seed_id} --lat {r.lat:.4f} --lon {r.lon:.4f} '
                      f'--area "{r.site}"')
    return 0


if __name__ == "__main__":
    sys.exit(main())
