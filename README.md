# pyDrum

**pyDrum** is an interactive, real-time seismic helicorder ("drum") written in Python.
It reads one channel from a **SeedLink** server and draws it as a stack of horizontal
traces, like a paper drum recorder. Click two points on the drum to open a zoom window,
switch it to a spectrogram, and zoom further. Every pyDrum on the local network follows
the same zoom window, so all monitors in a monitoring room show the same time interval,
each on its own channel. Run without arguments, it opens in interactive mode: choose the
server and the channel from a panel.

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
- [Interactive mode](#interactive-mode)
- [Using the interface](#using-the-interface)
- [Configuration](#configuration)
- [Command-line reference](#command-line-reference)
- [Synchronization between instances](#synchronization-between-instances)
- [Amplitude scale and filtering](#amplitude-scale-and-filtering)
- [Spectrogram drum](#spectrogram-drum)
- [STA/LTA alarm](#stalta-alarm)
- [Station metadata and map](#station-metadata-and-map)
- [Testing without a seismic network](#testing-without-a-seismic-network)
- [Finding stations](#finding-stations)
- [Troubleshooting](#troubleshooting)
- [Project structure](#project-structure)

---

## Features

- **Real-time SeedLink acquisition** (ObsPy). At startup pyDrum recovers the past hours
  with the SeedLink `TIME` command, so the drum starts full. If the connection drops,
  it reconnects automatically and requests only the missing data.
- **Interactive mode.** Started without a stream (or with `--interactive`): choose the
  SeedLink server from a list, then the channel with four selectors (NET, STA, LOC, CHA)
  filled from the server, and change filter, scale, display mode, clipping and alarm
  while the drum runs.
- **X traces × Y minutes** (both set at startup). Traces are aligned to round times
  (60-minute traces start on the hour). Amplitudes use a **physical scale**, µm/s of
  ground velocity per centimetre of screen, from the instrument sensitivity. Colors
  alternate between traces; optional clipping keeps each trace inside its row.
- **Spectrogram drum.** Optionally each row shows a spectrogram instead of the trace.
- **STA/LTA alarm.** Optional real-time STA/LTA with an audible chirp above a threshold.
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
  startup (`--filter`) or from the interactive panel, applied to the incoming data in
  streaming.
- **Network synchronization** over UDP broadcast. Opening, nested zoom and back, mode
  changes and closing are replicated on every pyDrum in the same group (off by default:
  enable it with `--sync on` or the **Sync** switch). The protocol is
  state-based and keeps working when packets are lost (see
  [Synchronization](#synchronization-between-instances)).
- **Compact header.** Only the channel name, in a font that scales with the window, with
  the connection status and data latency right below it. An OpenStreetMap **mini-map**
  with the station is shown on the left; the coordinates are found automatically.
- **Resizable windows.** Content adapts to the window size, down to very small windows:
  the map shrinks with the window and is hidden when there is not enough room.

Zoom window, seismogram and spectrogram:

![Zoom](docs/zoom.png)
![Spectrogram](docs/spectrogram.png)

Spectrogram drum:

![Spectrogram drum](docs/drum_spectrogram.png)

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
# Interactive mode: choose server and channel from the panel
pydrum

# A public station: GEOFON (GFZ Potsdam, EIDA); coordinates and sensitivity are found
# automatically
pydrum -s geofon.gfz.de:18000 -S GE.RUE..HHZ -X 48 -Y 30 --scale 20 \
       --area "GEOFON – Ruedersdorf"

# The same as spectrograms, with the STA/LTA alarm
pydrum -s geofon.gfz.de:18000 -S GE.RUE..HHZ --spectrogram on --alarm on

# The same, from the example configuration file
pydrum -c pydrum.example.toml

# A public station: EarthScope (formerly IRIS)
pydrum -s rtserve.earthscope.org:18000 -S IU.ANMO.00.BHZ --filter bp:0.5:5 \
       --area "EarthScope – Albuquerque"

# Synthetic data, no server needed
pydrum --demo -S XX.DEMO..HHZ --area Demo
```

The stream is given as `NET.STA.LOC.CHA`. An empty location code is written with two
consecutive dots (`IV.TDG..HHZ`) or as `--` (`IV.TDG.--.HHZ`).

**Monitoring room.** Run one pyDrum per channel with `--sync on` (or `sync = "on"` in the
configuration file). Instances on the same machine and on other machines of the local
network then follow each other's zoom windows:

```bash
pydrum -c room.toml --sync on -S IV.TDG..HHZ &
pydrum -c room.toml --sync on -S IV.OVO..HHZ &
pydrum -c room.toml --sync on -S IV.CPV..EHZ &
```

---

## Interactive mode

pyDrum starts in interactive mode when no stream is given (for example `pydrum` with no
arguments) or with `--interactive`. Options given on the command line or in the
configuration file are used as initial values of the panel.

![Interactive mode](docs/interactive.png)

The panel has three rows (in narrow windows each row wraps onto more lines):

**1. Server and channel**

| Control | Effect |
|---|---|
| **Server** | SeedLink server, from `servers.txt` (or `--servers FILE`, one `host:port` per line). An address can also be typed in the box (this session only). `demo` gives synthetic data. Choosing a server loads its stream list |
| **↻** | reload the stream list of the server |
| **+** | add a server by hand (`host:port`, port 18000 by default); it is remembered in `~/.config/pydrum/servers.txt` and offered in the next sessions |
| **NET / STA / LOC / CHA** | the channel, from the streams offered by the server (each list depends on the previous one; values can also be typed) |
| **Connect** | start the drum on the selected channel; another channel can be chosen at any time (the STA/LTA marks of the previous station are cleared) |

**2. Display**

| Control | Effect |
|---|---|
| **Filter Hz** | lower and upper corner frequency; `-1` = not set. Both `-1`: no filter; lower `-1`: low-pass; upper `-1`: high-pass; both set: band-pass |
| **Scale** | µm/s per cm (default 20) |
| **Spectrogram** | spectrogram rows instead of seismograms |
| **Clip** | keep each seismogram inside its row |

**3. Drum size, synchronization and alarm**

| Control | Effect |
|---|---|
| **Rows × min** | number of rows and minutes per row (integers). The data already received are kept; a longer drum asks the server again for the older data |
| **Sync** | send and receive the zoom commands of the other pyDrum instances (UDP broadcast). Off by default: this instance works on its own |
| **Alarm**, **STA s**, **LTA s**, **STA/LTA** | STA/LTA alarm on/off, window lengths and threshold (pre-filled with the defaults 1 s, 30 s, 3); `now` shows the current STA/LTA value |

All changes apply immediately. The ⚙ button at the top right hides the panel.

The server list shipped with pyDrum is `pydrum/servers.txt`; the servers added with **+**
are in `~/.config/pydrum/servers.txt` (delete a line there to forget a server). In both
files lines starting with `#` are ignored, and a missing port means 18000.

---

## Using the interface

### Main window (drum)

| Action | Effect |
|---|---|
| Left click, then left click | open the zoom window on the selected interval (the two points can be on different rows) |
| Right click / `Esc` | cancel the first click |
| Mouse wheel on the map | change the map zoom (from the whole world to street level) |

The line below the channel name shows the connection state and the **latency** of the
latest sample (green < 30 s, orange < 5 min, red otherwise), `sensitivity unknown` when
the instrument response was not found, and `ALARM hh:mm:ss` for one minute after an
STA/LTA alarm. The area name (`--area`) is shown in the window title. The
synchronization state is written to the log (`-v`).

While the STA/LTA alarm is enabled, a **bell** at the top right shows its state: grey when
armed, red and blinking while STA/LTA is above the threshold (a chirp sounds every second
meanwhile).

### Zoom window

| Action | Effect |
|---|---|
| Left click, then left click | zoom further into the selected interval |
| **◀ Back** / `Backspace` | return to the previous zoom level |
| **Spectrogram / Seismogram** / `S` | switch view |
| Right click | cancel the first click |
| **Close** / `Esc` | close the window |

The time axis shows absolute UTC time (HH:MM:SS, with tenths or hundredths of a
second in short windows, and the day when it changes); the date is written below it.
The header shows the interval (UTC), its length and the zoom level. The second row shows
the peak amplitude, the sampling rate and the active filter. The seismogram is
normalized to its peak. If the interval reaches the present, the window keeps updating
until the data are complete.

A new zoom window has the width of the main window and a height of about one fifth of
it (aspect ratio about 1:5). It is placed over the top of the drum, so the channel name
stays visible. Zooming while the drum shows spectrograms opens the zoom directly as a
spectrogram; it can still be switched to the seismogram.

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
scale   = 20                     # µm/s of ground velocity per cm on the screen
clip    = "off"                  # "on": seismograms never invade the adjacent rows
filter  = "bp:5:20"              # bp:f1:f2, hp:f, lp:f, or "none"
spectrogram = "off"              # "on": a spectrogram in each row instead of the trace
spec_wlen   = 5                  # s, window length of the row spectrograms
colors  = "#000000,#c62828,#1565c0,#2e7d32"
# sensitivity = 5.88e8           # counts per m/s, only if the metadata cannot be found

# --- STA/LTA alarm --------------------------------------------------------------
alarm   = "off"                  # "on": chirp when STA/LTA exceeds the threshold
sta_len = 1                      # s
lta_len = 30                     # s
sta_lta = 3                      # threshold

# --- Map ------------------------------------------------------------------------
# Coordinates (and the instrument sensitivity) are looked up automatically from
# the data centre of the SeedLink server; set them here only to override.
# lat = 52.4759
# lon = 13.7800
# fdsn = "GFZ"                   # FDSN service to query first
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
| `-i`, `--interactive` | off | interactive mode (also when no stream is given) |
| `--servers FILE` | `pydrum/servers.txt` | SeedLink servers offered in interactive mode |
| `-s`, `--server HOST[:PORT]` | | SeedLink server (port 18000 if omitted) |
| `-S`, `--stream NET.STA.LOC.CHA` | | channel to display (without it: interactive mode) |
| `--no-backfill` | off | do not request past data at startup |
| `--demo` | off | use the synthetic generator instead of SeedLink |

### Helicorder

| Option | Default | Description |
|---|---|---|
| `-X`, `--rows N` | 24 | number of traces (rounded to an integer) |
| `-Y`, `--minutes M` | 60 | length of each trace in minutes (rounded to an integer) |
| `--scale S` | 20 | µm/s of ground velocity per cm on the screen |
| `--sensitivity C` | from metadata | instrument sensitivity, counts per m/s |
| `--clip on\|off` | off | keep each seismogram inside its row |
| `--filter SPEC` | `bp:5:20` | filter: `bp:f1:f2`, `hp:f`, `lp:f`, `none` |
| `--spectrogram on\|off` | off | a spectrogram in each row instead of the seismogram |
| `--spec-wlen S` | 5 | window length of the row spectrograms, s |
| `--colors LIST` | black, red, blue, green | alternating trace colors |
| `--grid-minutes M` | auto | spacing of the vertical grid lines |

### STA/LTA alarm

| Option | Default | Description |
|---|---|---|
| `--alarm on\|off` | off | real-time STA/LTA with a chirp above the threshold |
| `--sta-len S` | 1 | STA window, s |
| `--lta-len S` | 30 | LTA window, s |
| `--sta-lta R` | 3 | STA/LTA threshold |

### Header and map

| Option | Default | Description |
|---|---|---|
| `--area TEXT` | | area name shown in the window title |
| `--lat`, `--lon` | found automatically | station coordinates for the map |
| `--fdsn SERVICE`, `--metadata` | server's data centre | metadata service to query first: FDSN name or URL, or `arclink:host:port` |
| `--map-zoom Z` | 8 | initial map zoom level, 0 (whole world) to 18 |
| `--tile-url URL` | OpenStreetMap | tile server template `…/{z}/{x}/{y}.png` |
| `--no-map` | off | hide the map |

### UDP synchronization

| Option | Default | Description |
|---|---|---|
| `--sync on\|off` | off | send and receive the zoom commands of the other instances |
| `--udp-port P` | 18555 | UDP port shared by all instances |
| `--broadcast ADDR` | `auto` | `auto`, comma-separated broadcast addresses, or `none` |
| `--group NAME` | `pydrum` | only instances in the same group synchronize |
| `--sync-interval S` | 2 | state retransmission period while a zoom window is open |
| `--close-repeat S` | 10 | how long the close message is retransmitted |
| `--no-sync` | | disable synchronization (same as `--sync off`, the default) |
| `-v`, `--verbose` | off | verbose logging, including every UDP message |

---

## Synchronization between instances

Synchronization is **off by default**: each pyDrum works on its own. Enable it with
`--sync on`, `sync = "on"` in the configuration file, or the **Sync** switch of the
interactive panel.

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

The scale is physical: `--scale` (or the **Scale** field) is the ground velocity, in µm/s,
that moves a trace by **one centimetre on the screen**. The default is 20 µm/s per cm.
pyDrum converts counts to velocity with the instrument sensitivity (counts per m/s) of
the station metadata (see [Station metadata and map](#station-metadata-and-map)), and
centimetres to pixels with the physical size of the screen reported by the system:

```
displacement [cm] = (x − median(x_row)) / sensitivity · 10⁶ / scale
```

The median of each trace is removed (DC removal). If the screen does not report its size,
96 dpi is assumed. If the sensitivity cannot be found, pyDrum assumes 10⁹ counts per m/s
and shows `sensitivity unknown` in the status line; give the right value with
`--sensitivity`. For accelerometers the metadata are in m/s², and the scale is then in
µm/s² per cm (a warning is logged).

With `--clip on` (or the **Clip** switch) each trace is cut at half the row spacing, so
large events never cover the adjacent rows. By default there is no clipping.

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

In interactive mode the filter is changed from the panel, and the whole drum is
re-filtered at once. A filter that cannot be applied to the channel (e.g. a band above
its Nyquist frequency) is rejected or disabled, and the reason is shown or logged.

---

## Spectrogram drum

With `--spectrogram on` (or the **Spectrogram** switch) each row shows the spectrogram
of its data instead of the seismogram: time along the row, frequency increasing upwards
within the row, power in dB with the *viridis* colour map. The colour scale is common to
all rows, so rows can be compared.

- The window length is `--spec-wlen` (default 5 s), with 50 % overlap and a Hann taper.
- The frequency range of the rows is the filter band: from the lower corner (or 0 Hz)
  to the upper corner (or the Nyquist frequency). The hint line at the bottom shows it.
- The spectrogram is computed from the unfiltered data; the current row is updated
  every 2 s.
- Gaps are left blank.

Zooming from the spectrogram drum opens the zoom window as a spectrogram.

---

## STA/LTA alarm

With `--alarm on` (or the **Alarm** switch) pyDrum runs a recursive STA/LTA on the
incoming data and plays a short chirp **every second while the ratio is above the
threshold**; it stops as soon as the ratio falls below it. The
defaults are STA 1 s, LTA 30 s and threshold 3 (`--sta-len`, `--lta-len`, `--sta-lta`, or
the boxes of the panel).

- The STA/LTA uses the drum filter. Without a filter, or with a low-pass, a 0.5 Hz
  high-pass is added, because the STA/LTA needs a zero-mean signal.
- While the alarm is enabled, a **bell** is shown at the top right: grey when armed, red
  and blinking while STA/LTA is above the threshold. Its tooltip shows the STA/LTA
  parameters and the time of the last alarm.
- An alarm marks the drum with a red triangle at the trigger time (the marks are cleared
  when another station is selected), and the status line
  shows `ALARM hh:mm:ss` for one minute. Two trigger marks are at least 5 s apart.
- Past data received at startup are only used to warm up the LTA: they never sound an
  alarm. After a gap or a change of parameters the LTA is warmed up again.
- The chirp is played with the system audio player (`afplay` on macOS; `pw-play`,
  `paplay` or `aplay` on Linux; the built-in player on Windows). Without one, the system
  beep is used.

---

## Station metadata and map

The coordinates for the map and the instrument sensitivity for the amplitude scale are
found automatically when they are not given:

1. pyDrum reads the station list of the SeedLink server (`INFO STATIONS`) and uses its
   coordinates if the server provides them. Most SeedLink servers do not, because the
   protocol does not carry them.
2. If not, it asks the **ArcLink** server of the same host (SeisComP, port 18001), which
   also gives the gain of the channel.
3. Then it queries the FDSN station service of the data centre that runs the SeedLink
   server (GEOFON → GFZ, ORFEUS → ODC, RESIF, BGR, EarthScope, …; Raspberry Shake for the
   `AM` network), then the EIDA federator and EarthScope, until one of them knows the
   channel.

`--fdsn SERVICE` (or `--metadata`) is queried before steps 2–3; it accepts an FDSN name
or URL, or `arclink:host:port`. The ArcLink port and the table of known data centres are
`ARCLINK_PORT` and `FDSN_BY_HOST` in `pydrum/stationinfo.py`.

`--lat/--lon` override the coordinates, and `--sensitivity` the sensitivity. The
lookup runs in the background; the log shows where the metadata came from.

The map in the top-left corner shows the station on OpenStreetMap tiles. It appears as
soon as the coordinates are known; `--no-map` hides it. Tiles are cached in
`~/.cache/pydrum/tiles`, so the map keeps working offline once the area has been viewed.
Without network access and without cached tiles, the map shows only the station marker
and its coordinates.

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
| traces flat or out of scale | adjust `--scale`; check the active filter; if the status shows `sensitivity unknown`, give `--sensitivity` or `--fdsn` |
| no map | the coordinates were not found: give `--lat/--lon` or `--fdsn`; check the log. For ArcLink, the port (e.g. 18001) must be reachable from your computer |
| no sound on alarm | install an audio player (`pw-play`, `paplay` or `aplay` on Linux) |
| interactive mode: empty NET/STA lists | the server refuses `INFO` requests: type the channel by hand |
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
    ├── panel.py           control panel of the interactive mode
    ├── helicorder.py      drum widget (pyqtgraph): physical scale, clipping,
    │                      spectrogram rows, time axes, two-click selection
    ├── zoom.py            zoom window: seismogram / spectrogram, nested zoom
    ├── buffer.py          time-aligned circular buffer, min/max envelope, streaming filter
    ├── sources.py         SeedLink client thread and demo source
    ├── stationinfo.py     server stream list, coordinates and sensitivity (SeedLink + FDSN)
    ├── alarm.py           streaming STA/LTA and chirp sound
    ├── servers.txt        SeedLink servers offered in interactive mode
    ├── sync.py            state-based UDP broadcast synchronization
    ├── mapwidget.py       tile mini-map
    ├── widgets.py         shrinkable label with text elision, alarm bell
    └── config.py          command-line options and TOML file
```

Data flow: the source thread puts packets on a queue. Twice a second the GUI takes them
from the queue, filters them, feeds the STA/LTA and inserts them into the circular
buffer, then redraws only the traces that changed. Zoom windows read directly from the
buffer. Stream lists and station metadata are fetched in background threads.
