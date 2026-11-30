"""Station information: stream list of a SeedLink server, coordinates and sensitivity.

The SeedLink protocol lists the streams of a server (INFO STREAMS) but, except
for a few implementations, does not carry station coordinates or instrument
response. pyDrum therefore:

  1. reads the station attributes returned by INFO STATIONS, and uses
     latitude/longitude if the server provides them;
  2. otherwise asks the ArcLink server of the same host (SeisComP, port 18001),
     which also gives the gain;
  3. then the FDSN station service of the data centre that runs the SeedLink
     server (e.g. geofon.gfz.de -> GFZ), the EIDA federator and EarthScope,
     until one of them knows the channel.

The FDSN answer also gives the instrument sensitivity (counts per m/s), which
is needed to draw the drum with a physical scale (µm/s per cm).
"""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from obspy import UTCDateTime

log = logging.getLogger(__name__)

# FDSN service (ObsPy name) of the data centre running a known SeedLink server
ARCLINK_PORT = 18001          # SeisComP ArcLink, tried on the host of the SeedLink server

FDSN_BY_HOST = {
    "geofon.gfz.de": "GFZ",
    "geofon.gfz-potsdam.de": "GFZ",
    "eida.orfeus-eu.org": "ODC",
    "rtserve.resif.fr": "RESIF",
    "eida.bgr.de": "BGR",
    "rtserve.earthscope.org": "EARTHSCOPE",
    "rtserve.iris.washington.edu": "EARTHSCOPE",
    "eida.ethz.ch": "ETH",
    "eida.koeri.boun.edu.tr": "KOERI",
    "eida.gein.noa.gr": "NOA",
}
# FDSN service by network code, for networks hosted outside EIDA/EarthScope
FDSN_BY_NETWORK = {"AM": "RASPISHAKE"}
FALLBACK_FDSN = ("EIDA", "EARTHSCOPE")


@dataclass
class StationMeta:
    lat: float | None = None
    lon: float | None = None
    elevation: float | None = None
    sensitivity: float | None = None     # counts per input unit (m/s for velocity)
    units: str = ""                      # input units, e.g. "M/S", "M/S**2"
    site: str = ""
    source: str = ""                     # where the information came from


# ------------------------------------------------------------------- SeedLink
def _seedlink_info(server: str, level: str, timeout: float = 30.0) -> str:
    from obspy.clients.seedlink.easyseedlink import EasySeedLinkClient
    client = EasySeedLinkClient(server, autoconnect=False)
    client.conn.timeout = timeout           # ObsPy 1.5 fails with the default None
    client.connect()
    try:
        return client.get_info(level)
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def _sl_time(text):
    if not text:
        return None
    try:
        return UTCDateTime(text.strip().replace("/", "-"))
    except Exception:  # noqa: BLE001
        return None


def seedlink_streams(server: str, timeout: float = 30.0):
    """Return (streams, stations) offered by a SeedLink server.

    streams:  {(net, sta, loc, cha): time of the last sample or None}
    stations: {(net, sta): dict of the XML attributes of the station}
    Servers that refuse INFO STREAMS give only the station list (streams empty).
    """
    streams, stations = {}, {}
    try:
        root = ET.fromstring(_seedlink_info(server, "STREAMS", timeout))
        for st in root.iter("station"):
            net, sta = st.get("network", "").strip(), st.get("name", "").strip()
            stations[(net, sta)] = dict(st.attrib)
            for s in st.iter("stream"):
                if s.get("type", "D") != "D":
                    continue
                key = (net, sta, s.get("location", "").strip(), s.get("seedname", "").strip())
                streams[key] = _sl_time(s.get("end_time"))
    except Exception as exc:  # noqa: BLE001
        log.info("INFO STREAMS not available on %s (%s): using INFO STATIONS", server, exc)
        root = ET.fromstring(_seedlink_info(server, "STATIONS", timeout))
        for st in root.iter("station"):
            stations[(st.get("network", "").strip(), st.get("name", "").strip())] = dict(st.attrib)
    return streams, stations


def _coords_from_attrs(attrs: dict) -> tuple[float, float] | None:
    for la, lo in (("latitude", "longitude"), ("lat", "lon")):
        if la in attrs and lo in attrs:
            try:
                return float(attrs[la]), float(attrs[lo])
            except ValueError:
                pass
    return None


# ----------------------------------------------------------------------- FDSN
def fdsn_candidates(server: str | None, net: str, user_fdsn: str = "") -> list[str]:
    """Metadata services to try, in order: the one given by the user, ArcLink on the
    SeedLink host, then FDSN services (network, host's data centre, federators)."""
    out = []
    if user_fdsn:
        out.append(user_fdsn)
    host = (server or "").split(":")[0].lower()
    if host:
        out.append(f"arclink:{host}:{ARCLINK_PORT}")
    if net in FDSN_BY_NETWORK:
        out.append(FDSN_BY_NETWORK[net])
    if host in FDSN_BY_HOST:
        out.append(FDSN_BY_HOST[host])
    out += [s for s in FALLBACK_FDSN]
    seen, uniq = set(), []
    for s in out:
        if s not in seen:
            seen.add(s)
            uniq.append(s)
    return uniq


ARCLINK_USER = "pydrum@localhost"


def arclink_channel_meta(hostport: str, sid, timeout: float = 20.0) -> StationMeta | None:
    """Coordinates and gain from a SeisComP ArcLink server (REQUEST INVENTORY)."""
    import socket
    import time

    host, port = hostport.rsplit(":", 1)
    sock = socket.create_connection((host, int(port)), timeout=5.0)   # fail fast if closed
    sock.settimeout(timeout)
    fd = sock.makefile("rb")

    def w(line):
        sock.sendall((line + "\r\n").encode("ascii"))

    def r():
        line = fd.readline(1_000_000)
        if not line:
            raise OSError("ArcLink closed the connection")
        return line.strip()

    data = b""
    try:
        w("HELLO"); r(); r()
        w(f"USER {ARCLINK_USER}"); r()
        w("REQUEST INVENTORY")
        now = UTCDateTime()
        fmt = lambda t: f"{t.year},{t.month},{t.day},{t.hour},{t.minute},{t.second}"  # noqa: E731
        w(f"{fmt(UTCDateTime(2000, 1, 1))} {fmt(now)} {sid.net} {sid.sta} * * .")
        w("END")
        r()                                             # OK
        while True:
            line = r()
            if line.isdigit():
                rid = int(line)
                break
            if b"ERROR" in line:
                return None
        status = b""
        for _ in range(60):
            w(f"STATUS {rid}")
            parts = []
            while True:
                line = r()
                if line == b"END" or (line.endswith(b"END") and line[:-3].rstrip().endswith(b">")):
                    parts.append(line[:-3])
                    break
                parts.append(line)
            status = b"".join(parts)
            if b'ready="true"' in status:
                break
            time.sleep(0.5)
        if b'status="NODATA"' in status or b'ready="true"' not in status:
            return None
        w(f"DOWNLOAD {rid}")
        n = int(r())
        data = fd.read(n)
        r()
        w(f"PURGE {rid}"); r()
    finally:
        try:
            w("BYE")
        except OSError:
            pass
        sock.close()
    if data.startswith(b"BZh"):
        import bz2
        data = bz2.decompress(data)
    root = ET.fromstring(data)
    tag = lambda el: el.tag.rsplit("}", 1)[-1]  # noqa: E731
    best, best_start = None, ""
    for sta in root.iter():
        if tag(sta) != "station" or sta.get("code") != sid.sta:
            continue
        m = StationMeta(lat=float(sta.get("latitude")), lon=float(sta.get("longitude")),
                        elevation=float(sta.get("elevation") or 0),
                        site=sta.get("description", ""), source=f"arclink:{hostport}")
        for loc in sta.iter():
            if tag(loc) == "sensorLocation" and loc.get("code", "") == sid.loc:
                for st in loc:
                    if tag(st) == "stream" and st.get("code") == sid.cha and st.get("gain"):
                        m.sensitivity = float(st.get("gain"))
                        m.units = (st.get("gainUnit") or "M/S").upper()
        start = sta.get("start", "")
        if best is None or start >= best_start:
            best, best_start = m, start
    return best


def channel_meta(service: str, sid) -> StationMeta | None:
    """Metadata from an FDSN service (name or URL) or an ArcLink server (arclink:host:port)."""
    if service.lower().startswith("arclink:"):
        return arclink_channel_meta(service[8:], sid)
    return fdsn_channel_meta(service, sid)


def fdsn_channel_meta(service: str, sid, timeout: float = 30.0) -> StationMeta | None:
    """Coordinates and sensitivity of the channel's current epoch from one FDSN service."""
    from obspy.clients.fdsn import Client
    from obspy.clients.fdsn.header import FDSNNoDataException

    try:
        inv = Client(service, timeout=timeout).get_stations(
            network=sid.net, station=sid.sta, location=sid.loc or "--", channel=sid.cha,
            level="channel")
    except FDSNNoDataException:
        return None
    now = UTCDateTime()
    best = None
    for net in inv:
        for sta in net:
            for ch in sta:
                if ch.end_date is not None and ch.end_date < now:
                    continue
                best = (sta, ch)
    if best is None:                     # only closed epochs: take the latest one
        chans = [(sta, ch) for net in inv for sta in net for ch in sta]
        if not chans:
            return None
        best = max(chans, key=lambda p: p[1].start_date or UTCDateTime(0))
    sta, ch = best
    meta = StationMeta(
        lat=ch.latitude if ch.latitude is not None else sta.latitude,
        lon=ch.longitude if ch.longitude is not None else sta.longitude,
        elevation=ch.elevation if ch.elevation is not None else sta.elevation,
        site=sta.site.name or "", source=service)
    try:
        sens = ch.response.instrument_sensitivity
        if sens is not None and sens.value:
            meta.sensitivity = float(sens.value)
            meta.units = (sens.input_units or "").upper()
    except Exception:  # noqa: BLE001
        pass
    return meta


def lookup_station(server: str | None, sid, user_fdsn: str = "",
                   want_coords: bool = True) -> StationMeta:
    """Collect coordinates and sensitivity for a stream (blocking: run in a thread)."""
    meta = StationMeta()
    if server and want_coords:
        try:
            root = ET.fromstring(_seedlink_info(server, "STATIONS", timeout=20))
            attrs = next((st.attrib for st in root.iter("station")
                          if st.get("network", "").strip() == sid.net
                          and st.get("name", "").strip() == sid.sta), {})
            c = _coords_from_attrs(attrs)
            if c:
                meta.lat, meta.lon = c
                meta.source = "seedlink"
                log.info("Coordinates from the SeedLink server: %.4f %.4f", *c)
            else:
                log.info("The SeedLink server gives no coordinates for %s.%s: trying ArcLink/FDSN",
                         sid.net, sid.sta)
        except Exception as exc:  # noqa: BLE001
            log.debug("SeedLink INFO failed: %s", exc)
    for service in fdsn_candidates(server, sid.net, user_fdsn):
        try:
            m = channel_meta(service, sid)
        except Exception as exc:  # noqa: BLE001
            log.info("Metadata service %s: %s", service, str(exc).splitlines()[0] if str(exc) else exc)
            continue
        if m is None:
            continue
        if meta.lat is None:
            meta.lat, meta.lon, meta.elevation = m.lat, m.lon, m.elevation
        meta.sensitivity, meta.units, meta.site = m.sensitivity, m.units, m.site
        meta.source = meta.source or service
        log.info("Metadata for %s from %s: lat %s lon %s, sensitivity %s %s",
                 sid.seed_id, service, m.lat, m.lon, m.sensitivity, m.units)
        return meta
    log.warning("No metadata found for %s (coordinates and sensitivity unknown)", sid.seed_id)
    return meta
