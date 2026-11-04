# pyDrum

**pyDrum** is an interactive, real-time seismic helicorder ("drum") written in Python.
It reads one channel from a **SeedLink** server and draws it as a stack of horizontal
traces, like a paper drum recorder. Click two points on the drum to open a zoom window,
switch it to a spectrogram, and zoom further. Every pyDrum on the local network follows
the same zoom window, so all monitors in a monitoring room show the same time interval,
each on its own channel.

pyDrum is inspired by **WinDrum** (F. Giudicepietro, *WinDrum: a program for the continuous
seismic monitoring*, Osservatorio Vesuviano, Open File Report n. 5, 2000), and it is styled
after the `scheli` module of SeisComP.

![Helicorder window](docs/helicorder.png)

---

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Quick start](#quick-start)
- [Using the interface](#using-the-interface)
- [Configuration](#configuration)
- [Command-line reference](#command-line-reference)
- [Synchronization between instances](#synchronization-between-instances)
- [Amplitude scale and filtering](#amplitude-scale-and-filtering)
- [Station map](#station-map)
- [Testing without a seismic network](#testing-without-a-seismic-network)
- [Finding stations](#finding-stations)
- [Troubleshooting](#troubleshooting)
- [Project structure](#project-structure)

---

## Features

- **Real-time SeedLink acquisition** (ObsPy). At startup pyDrum recovers the past hours
  with the SeedLink `TIME` command, so the drum starts full. If the connection drops,
  it reconnects automatically and requests only the missing data.
- **X traces × Y minutes** (both set at startup). Traces are aligned to round times
  (60-minute traces start on the hour). Amplitudes use a fixed scale factor, colors
  alternate between traces, and clipping is optional.
- **Time axes.** The left axis shows the start time of each trace as `HH:MM`, or
  `DD  HH:MM` when the day changes (UTC). The bottom axis shows minutes from the start
  of the trace. A cursor marks the current time.
- **Two-click zoom.** Click two points, on the same row or on different rows, to open a
  zoom window with normalized amplitudes. The zoomed interval is highlighted on the drum.
- **Spectrogram view.** One button or the `S` key switches the zoom window between
  seismogram and spectrogram.
- **Nested zoom.** Two more clicks inside the zoom window narrow the interval further;
  **◀ Back** returns to the previous level.
- **Real-time filter.** Band-pass, high-pass or low-pass Butterworth filter, set at
  startup (`--filter`) and applied to the incoming data in streaming.
- **Network synchronization** over UDP broadcast. Opening, nested zoom and back, mode
  changes and closing are replicated on every pyDrum in the same group. The protocol is
  state-based and keeps working when packets are lost (see
  [Synchronization](#synchronization-between-instances)).
- **Compact header.** Only the channel name, in a font that scales with the window, with
  the connection status and data latency right below it. An OpenStreetMap **mini-map**
  with the station is shown on the left only when the coordinates are given.
- **Resizable windows.** Content adapts to the window size, down to very small windows:
  the map shrinks with the window and is hidden when there is not enough room.

| Zoom window: seismogram | Zoom window: spectrogram |
|---|---|
| ![Zoom](docs/zoom.png) | ![Spectrogram](docs/spectrogram.png) |

---

## Requirements

- Python **3.11** or newer
- [ObsPy](https://www.obspy.org) ≥ 1.4, NumPy, SciPy
- [PySide6](https://pypi.org/project/PySide6/) ≥ 6.5 (Qt 6) and
  [pyqtgraph](https://www.pyqtgraph.org) ≥ 0.13

pyDrum runs on Linux, macOS and Windows. Linux is the main target.

---

## Installation

From the project folder (the one containing `pyproject.toml`):

```bash
pip install -e .
```

This installs the dependencies and the `pydrum` command. To run pyDrum without
installing it, install the dependencies by hand and use `python -m pydrum` from the
project folder:

```bash
pip install obspy numpy scipy pyqtgraph PySide6
python -m pydrum --help
```

Using a virtual environment (`python -m venv .venv`) or a conda environment is
recommended.

---

## Quick start

```bash
# A public station: GEOFON (GFZ Potsdam, EIDA)
pydrum -s geofon.gfz.de:18000 -S GE.RUE..HHZ -X 48 -Y 30 --scale 1e-3 \
       --area "GEOFON – Ruedersdorf" --lat 52.4759 --lon 13.78

# The same, from the example configuration file
pydrum -c pydrum.example.toml

# A public station: EarthScope (formerly IRIS)
pydrum -s rtserve.earthscope.org:18000 -S IU.ANMO.00.BHZ --filter bp:0.5:5 \
       --area "EarthScope – Albuquerque" --lat 34.9459 --lon -106.4572

# Synthetic data, no server needed
pydrum --demo -S XX.DEMO..HHZ --area Demo
```

The stream is given as `NET.STA.LOC.CHA`. An empty location code is written with two
consecutive dots (`IV.TDG..HHZ`) or as `--` (`IV.TDG.--.HHZ`).

**Monitoring room.** Run one pyDrum per channel. Instances on the same machine and on
other machines of the local network synchronize automatically:

```bash
pydrum -c room.toml -S IV.TDG..HHZ &
pydrum -c room.toml -S IV.OVO..HHZ &
pydrum -c room.toml -S IV.CPV..EHZ &
```

---

## Using the interface

### Main window (drum)

| Action | Effect |
|---|---|
| Left click, then left click | open the zoom window on the selected interval (the two points can be on different rows) |
| Right click / `Esc` | cancel the first click |
| Mouse wheel on the map | change the map zoom |

The line below the channel name shows the connection state and the **latency** of the
latest sample (green < 30 s, orange < 5 min, red otherwise). The area name (`--area`) is
shown in the window title. The synchronization state is written to the log (`-v`).

### Zoom window

| Action | Effect |
|---|---|
| Left click, then left click | zoom further into the selected interval |
| **◀ Back** / `Backspace` | return to the previous zoom level |
| **Spectrogram / Seismogram** / `S` | switch view |
| Right click | cancel the first click |
| **Close** / `Esc` | close the window |

The header shows the interval (UTC), its length and the zoom level. The second row shows
the peak amplitude, the sampling rate and the active filter. The seismogram is
normalized to its peak. If the interval reaches the present, the window keeps updating
until the data are complete.

Only one zoom window per pyDrum is open at a time. Opening a new interval, locally or
from the network, replaces the current window and keeps its position and size.

---

## Configuration

Every command-line option can also be written in a **TOML** file and loaded with
`-c file.toml`. Keys use the option name with dashes replaced by underscores
(`--udp-port` → `udp_port`). Options given on the command line override the file, so a
common file can be shared and only the stream changed per instance.

```toml
# Example pyDrum configuration:  pydrum -c pydrum.example.toml
# Each key matches a command-line option (the command line takes precedence),
# e.g.  pydrum -c pydrum.example.toml -S GE.STU..HHZ

# --- Data source --------------------------------------------------------------
# Public SeedLink server of GEOFON (GFZ Potsdam), an EIDA node.
# Open access, no registration needed: https://geofon.gfz.de/waveform/seedlink.php
server  = "geofon.gfz.de:18000"
stream  = "GE.RUE..HHZ"          # Ruedersdorf (Germany), STS-2, 100 Hz
area    = "GEOFON – Ruedersdorf"

# Alternative: EarthScope (formerly IRIS) public SeedLink server.
# Usage policy: at most 5 concurrent connections per client.
# https://docs.earthscope.org/service/seedlink
# server  = "rtserve.earthscope.org:18000"
# stream  = "IU.ANMO.00.BHZ"     # Albuquerque (USA), 40 Hz
# area    = "EarthScope – Albuquerque"
# filter  = "bp:0.5:5"           # 5–20 Hz is not possible at 40 Hz (Nyquist = 20 Hz)
# lat = 34.9459
# lon = -106.4572

# --- Helicorder -----------------------------------------------------------------
rows    = 48                     # X: number of traces
minutes = 30                     # Y: minutes per trace
scale   = 1e-3                   # signal units -> trace spacing (tune for the station)
clip    = 1.5                    # clip in multiples of the spacing (0 = none)
filter  = "bp:5:20"              # bp:f1:f2, hp:f, lp:f, or "none"
colors  = "#000000,#c62828,#1565c0,#2e7d32"

# --- Map ------------------------------------------------------------------------
lat = 52.4759
lon = 13.7800
# fdsn = "GFZ"                   # alternative to lat/lon: look up the coordinates
map_zoom = 7

# --- UDP synchronization --------------------------------------------------------
udp_port  = 18555
broadcast = "auto"               # or e.g. "192.168.1.255" (several, comma separated),
                                 # or "none" to neither send nor receive sync messages
group     = "seismic-room"
sync_interval = 2                # s between retransmissions while zoom is open
close_repeat  = 10               # s of close-message retransmission
```

Unknown keys in the file are reported as errors.

The example file connects to the public SeedLink server of
[GEOFON](https://geofon.gfz.de/waveform/seedlink.php) (an EIDA node, open access) and
contains a commented alternative for the
[EarthScope](https://docs.earthscope.org/service/seedlink) server. Public servers usually
limit the number of concurrent connections per client (EarthScope: 5). For a monitoring
room with many channels, a local SeedLink server (e.g. SeisComP `seedlink`) is better.

---

## Command-line reference

`pydrum --help` prints the full list.

### Data source

| Option | Default | Description |
|---|---|---|
| `-c`, `--config FILE` | | TOML configuration file |
| `-s`, `--server HOST[:PORT]` | | SeedLink server (port 18000 if omitted) |
| `-S`, `--stream NET.STA.LOC.CHA` | | channel to display (required) |
| `--no-backfill` | off | do not request past data at startup |
| `--demo` | off | use the synthetic generator instead of SeedLink |

### Helicorder

| Option | Default | Description |
|---|---|---|
| `-X`, `--rows N` | 24 | number of traces |
| `-Y`, `--minutes M` | 60 | length of each trace in minutes |
| `--scale F` | 1e-4 | amplitude factor: signal units → trace spacing |
| `--clip C` | 1.5 | clip in multiples of the trace spacing (0 = no clipping) |
| `--filter SPEC` | `bp:5:20` | filter: `bp:f1:f2`, `hp:f`, `lp:f`, `none` |
| `--colors LIST` | black, red, blue, green | alternating trace colors |
| `--grid-minutes M` | auto | spacing of the vertical grid lines |

### Header and map

| Option | Default | Description |
|---|---|---|
| `--area TEXT` | | area name shown in the window title |
| `--lat`, `--lon` | | station coordinates for the map |
| `--fdsn SERVICE` | | FDSN service (name or URL) to look up the coordinates |
| `--map-zoom Z` | 8 | initial map zoom level |
| `--tile-url URL` | OpenStreetMap | tile server template `…/{z}/{x}/{y}.png` |
| `--no-map` | off | hide the map |

### UDP synchronization

| Option | Default | Description |
|---|---|---|
| `--udp-port P` | 18555 | UDP port shared by all instances |
| `--broadcast ADDR` | `auto` | `auto`, comma-separated broadcast addresses, or `none` |
| `--group NAME` | `pydrum` | only instances in the same group synchronize |
| `--sync-interval S` | 2 | state retransmission period while a zoom window is open |
| `--close-repeat S` | 10 | how long the close message is retransmitted |
| `--no-sync` | off | disable synchronization (same as `--broadcast none`) |
| `-v`, `--verbose` | off | verbose logging, including every UDP message |

---

## Synchronization between instances

### Protocol

pyDrum instances do not exchange commands. They exchange the **complete state** of the
zoom window, with a version number:

```json
{"app": "pydrum", "v": 2, "group": "seismic-room", "sender": "<uuid>", "host": "ws-03",
 "ver": 1792400012345, "open": true,
 "stack": [[1792399600.0, 1792399660.0], [1792399610.0, 1792399625.0]],
 "mode": "spectrogram"}
```

`stack` is the list of nested zoom intervals (epoch seconds). The last item is the one
shown. `mode` is `trace` or `spectrogram`.

- The instance where the user acts sends the new state at once, then repeats it after
  0.15, 0.4 and 1 s.
- While the zoom window stays open, that instance repeats the state every
  `--sync-interval` seconds. An instance that lost packets, or was started later, catches
  up at the next repetition.
- When the window is closed, the closed state is repeated for `--close-repeat` seconds,
  then transmission stops. **No messages are sent while no zoom window is open.**
- A receiver applies a state only if its version is newer than the one it already has.
  Duplicates and out-of-order packets therefore have no effect. If two users act at the
  same time, the most recent action wins and only its author keeps transmitting.

The version is based on the system clock in milliseconds. Keep the workstations
synchronized with NTP, as is usual in a monitoring room.

Each instance opens the same time interval **on its own channel**. The filter is local
to each instance and is not synchronized.

### Network setup

- With `--broadcast auto` (default) the state is sent to the broadcast address of every
  active network interface, so machines with several network cards work without extra
  configuration. A list such as `--broadcast 192.168.1.255,10.0.0.255` restricts or
  extends the destinations.
- All instances bind the UDP port in shared mode, so several copies on the same machine
  all receive the messages.
- The firewall must allow **incoming UDP** on the port, for example
  `sudo ufw allow 18555/udp` or
  `sudo firewall-cmd --add-port=18555/udp --permanent && sudo firewall-cmd --reload`.
- Use `--group` to keep different rooms on the same network separate.
- Use `--broadcast none` (or `broadcast = "none"`) for a standalone instance. It neither
  sends nor receives synchronization messages and does not open the UDP port.
- Broadcast packets do not cross routers. Instances must be on the same subnet (or the
  routers must forward directed broadcasts).

---

## Amplitude scale and filtering

The displayed trace is

```
y = row_index − scale · (x − median(x_row))
```

so `--scale` converts signal units (counts, or the units of the stream) into trace
spacings. With `--scale 1e-4`, a signal of 10 000 counts moves the trace by one spacing.
The median of each trace is removed (DC removal). `--clip` limits the excursion of each
trace to that many spacings, so large events do not cover the whole drum.

For drawing speed, each trace is reduced to a min/max envelope of 3000 bins, as in
WinDrum. The zoom window always uses the full-resolution samples.

The filter is a 4th-order **causal Butterworth**, applied in streaming with continuous
state between packets. The default is a **5–20 Hz band-pass**. The available filters are:

| Spec | Filter |
|---|---|
| `bp:f1:f2` | band-pass between f1 and f2 Hz |
| `hp:f` | high-pass above f Hz |
| `lp:f` | low-pass below f Hz |
| `none` | no filter |

The filter is fixed for the whole session. A filter that cannot be applied to the
channel (e.g. a band above its Nyquist frequency) is disabled and the reason is logged.

---

## Station map

The map in the top-left corner shows the station on OpenStreetMap tiles. It appears only
when the coordinates are given, with `--lat/--lon` or by looking them up from an FDSN
station service (`--fdsn INGV`, `--fdsn IRIS`, or a full URL); `--no-map` hides it anyway. Tiles are cached in `~/.cache/pydrum/tiles`, so the map keeps working
offline once the area has been viewed. Without network access and without cached tiles,
the map shows only the station marker and its coordinates.

To use a different tile server, set `--tile-url` (e.g. a local tile server). Please
respect the [OpenStreetMap tile usage policy](https://operations.osmfoundation.org/policies/tiles/)
when many workstations use the public servers.

---

## Testing without a seismic network

**Demo mode** generates a deterministic synthetic signal with noise, microseism and
earthquakes. All demo instances show the same events at the same times, which makes it
easy to test synchronization:

```bash
pydrum --demo -S XX.AAA..HHZ &
pydrum --demo -S XX.BBB..HHZ &
```

**Fake SeedLink server.** `tools/fake_seedlink.py` serves one synthetic channel in real
time (512-byte miniSEED records, one event every 5 minutes) and supports backfill with
`TIME` and the `INFO` requests. It tests the whole acquisition path:

```bash
python tools/fake_seedlink.py --port 18000 --stream XX.FAKE..HHZ
pydrum -s localhost:18000 -S XX.FAKE..HHZ -X 16 -Y 15 --scale 5e-5
```

---

## Finding stations

A SeedLink server lists its streams but not their coordinates.
`tools/find_stations.py` asks the server for its streams (SeedLink `INFO STREAMS`), takes
the coordinates of the server's networks from an FDSN station service, one network at a
time (by default the EIDA routing service, which covers all EIDA nodes), computes the
distances locally and lists the streams within a radius of a point, sorted by distance:

```bash
# vertical channels on GEOFON within 100 km of Mt. Etna
python tools/find_stations.py --lat 37.75 --lon 15.0 --radius 100

# all channels, also those in the area that the server does not provide
python tools/find_stations.py --lat 28.27 --lon -16.64 --radius 50 --channel "*" --all

# another server and metadata service, CSV output and ready-to-use pydrum commands
python tools/find_stations.py -s rtserve.earthscope.org:18000 --fdsn EARTHSCOPE \
    --lat 34.95 --lon -106.46 --radius 300 --csv streams.csv --pydrum
```

For each stream the table shows distance, azimuth, coordinates, elevation, sampling rate,
time of the last sample on the server, and status (`live` if the last sample is more
recent than `--max-age` minutes, default 60). `--fdsn` accepts `eida-routing`,
`iris-federator`, an ObsPy service name (`GFZ`, `INGV`, `IGN`, `RESIF`, `ODC`,
`EARTHSCOPE`, …) or a base URL. If the server does not answer `INFO STREAMS`, the script
falls back to the station list and cannot show the last-data time.

---

## Troubleshooting

| Symptom | What to check |
|---|---|
| `pip install -e .` says "does not appear to be a Python project" | run it in the folder that contains `pyproject.toml` |
| status stays on "connecting…" | server address and port; firewall towards the SeedLink server |
| connected but no traces | the stream exists on the server (`slinktool -Q host:port`); location code (`..` for empty) |
| traces flat or out of scale | adjust `--scale`; check the active filter |
| other pyDrum instances do not follow | same `--group` and `--udp-port`; incoming UDP allowed by the firewall; same subnet; run with `-v` to see the messages received and discarded |
| map shows "map offline" | no access to the tile server and no cached tiles |
| zoom shows "data not available" | the interval is outside the drum, or the data have not arrived yet |

---

## Project structure

```
pydrum/
├── pyproject.toml
├── pydrum.example.toml
├── README.md
├── docs/                  screenshots
├── tools/
│   ├── fake_seedlink.py   minimal SeedLink server for testing
│   └── find_stations.py   list the streams of a server within a radius
└── pydrum/
    ├── __main__.py        entry point (python -m pydrum)
    ├── app.py             main window, compact header, update loop, sync handling
    ├── helicorder.py      drum widget (pyqtgraph), time axes, two-click selection
    ├── zoom.py            zoom window: seismogram / spectrogram, nested zoom
    ├── buffer.py          time-aligned circular buffer, min/max envelope, streaming filter
    ├── sources.py         SeedLink client thread and demo source
    ├── sync.py            state-based UDP broadcast synchronization
    ├── mapwidget.py       tile mini-map
    ├── widgets.py         shrinkable label with text elision
    └── config.py          command-line options and TOML file
```

Data flow: the source thread puts packets on a queue. Twice a second the GUI takes them
from the queue, filters them and inserts them into the circular buffer, then redraws
only the traces that changed. Zoom windows read directly from the buffer.
