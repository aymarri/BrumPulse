# BrumPulse

[![Tests](https://github.com/aymarri/BrumPulse/actions/workflows/tests.yml/badge.svg)](https://github.com/aymarri/BrumPulse/actions/workflows/tests.yml)

**How late do Birmingham's buses really run, and can you trust the "due in 10 minutes" sign?**

BrumPulse follows one bus route live, records how late each bus is at every stop, and checks
how accurate the official predictions turn out to be. It starts with route 50, from the city
centre through Moseley and Kings Heath.

![The BrumPulse dashboard: a live map of route 50, a list of buses with minutes late, and charts of delay by hour](docs/dashboard-example.jpg)

*Example with simulated data. Real results will replace it after the first full week.*

## Why

Transport for West Midlands (TfWM) publishes a live feed, but each download only shows the
network at that moment. To ask "which hours are worst?" or "how good were the predictions?",
someone has to keep recording it. BrumPulse does that, and keeps the answers comparable with
the official definition of "on time".

## What it does

- **Records** every bus on the route every 30 seconds, and logs its own gaps and failures.
- **Maps** where the buses are now and how late each one is.
- **Charts** the typical delay and share on time for each hour of the day.
- **Tests TfWM's predictions** made 10, 20 and 30 minutes ahead against what happened.
- **Adds the weather**, to compare rainy and dry hours.

## How it works

```mermaid
flowchart LR
    live[TfWM live feed] -->|every 30 seconds| collect
    timetable[TfWM timetable] -->|daily| collect
    collect[collect: match buses<br>to the timetable] --> db[(SQLite)]
    meteo[Open-Meteo] -->|weather| db
    db --> dashboard[dashboard: map and charts]
    db --> reports[status, accuracy, chart]
```

## Get started

You need Python 3.11 or newer, [Git](https://git-scm.com/downloads), and a free app ID and key
from the [TfWM developer portal](https://api-portal.tfwm.org.uk/). These are the Windows commands:

```
git clone https://github.com/aymarri/BrumPulse
cd BrumPulse
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env
notepad .env
```

Fill in `TFWM_APP_ID` and `TFWM_APP_KEY`, then save. Git ignores `.env`, so your key stays on
your computer. TfWM's API uses plain HTTP, so the key travels unencrypted: do not reuse it as a
password.

Check the key, and see who runs the route:

```
.venv\Scripts\python -m brumpulse routes 50
```

If more than one operator is listed, put the one you want in `.env` as `AGENCY_ID`. Then start
recording:

```
.venv\Scripts\python -m brumpulse collect
```

On Mac or Linux, use `python3` for `py`, `cp` for `copy`, any text editor for `notepad`, and
`.venv/bin/python` for `.venv\Scripts\python`.

## Commands

Run each one as `.venv\Scripts\python -m brumpulse <command>`.

| Command | What it does |
|---|---|
| `routes 50` | Checks the key and lists who runs route 50 |
| `collect` | Records until you press Ctrl+C |
| `dashboard` | Opens the live map and charts in your browser |
| `status` | Shows progress, failures and gaps |
| `weather` | Fetches the weather for the days collected, up to 90 days back |
| `accuracy` | Compares TfWM's predictions with what happened |
| `chart` | Saves the hourly chart to `data/delays.png` |

Leave `collect` running and use the others in a second window. The dashboard is only visible on
your own computer.

### Recording for a week

- `collect` keeps Windows from going to sleep by itself, but closing a laptop's lid or a restart
  for updates still stops it. Plug it in and pause updates.
- Stopping is safe. Run `collect` again and it carries on; the time off is logged as a gap.
- The feed covers the whole region, so each download may be a few megabytes. Record for an
  hour in the daytime and check "GB received" in `status` first. Raise `POLL_SECONDS` in `.env`
  if it is too much.

## How delays are measured

| Term | Meaning here |
|---|---|
| **Delay** | TfWM's last estimate for a stop, minus the timetabled time. It is not a measured departure. |
| **Counted** | Only if the bus was followed to within 3 minutes of reaching the stop, or of the end of its timetable. `status` shows how many were left out. |
| **On time** | 1 minute early to 5 minutes 59 seconds late, the [official limits](https://assets.publishing.service.gov.uk/media/5f983abc8fa8f543f3e91424/bus-punctuality-questionnaire-guidance-notes.pdf). |
| **Typical** | The median: half of buses did better, half did worse. |
| **Timetable alone** | How far out you would be by assuming every bus is on time. A useful prediction has to beat it. |
| **Rain** | At least 0.2 mm in the hour. |

## Limitations

- **There are no findings yet.** The program works on the live feed, but a full week has not
  been recorded.
- **Bus positions are estimates.** This feed gives times at stops, not locations, so each bus is
  placed on a straight line between its last stop and its next.
- **Delays of late buses are less exact.** TfWM stops updating a stop at its timetabled time, so
  a bus 7 minutes late is judged on an estimate made 7 minutes before it came.
- **Predictions are judged against TfWM's own last estimate**, not an independent record. This
  makes them look better than they were, most of all for late buses.
- **It checks every stop except the last.** Official figures use selected timing points, so the
  two are not directly comparable.
- **Buses that TfWM does not track are missing**, which could make results look better or worse.
- **The rain comparison ignores time of day**, so a difference could really be rush hour.
- **It follows one route at a time.**
- **TfWM says this API and its keys will be replaced in 2027**, so the collector will need updating.

## Roadmap

- [x] **1. First version:** record one route, chart its delays, live dashboard
- [ ] **First full week of data**, with findings published here
- [ ] **2. Unattended pipeline:** run on a server, with a database that suits more routes
- [ ] **3. Analysis:** what drives delays, including weather, and whether some areas are served worse
- [ ] **4. Prediction:** forecast delays 10 to 30 minutes ahead, and try to beat TfWM's own
- [ ] **5. Public site:** open to anyone, not just the person running it

## Development

```
.venv\Scripts\python -m pytest
```

The tests use a stand-in for TfWM, so they need no key. They run on Windows and Linux for every
push.

| File | Job |
|---|---|
| `collector.py` | Matches live buses to the timetable and keeps recording through failures |
| `timetable.py`, `api.py`, `weather.py` | Read the outside data |
| `store.py` | Database tables and writes |
| `analysis.py` | Delays, accuracy, weather comparison and status |
| `live.py`, `dashboard.py`, `web/` | Bus positions and the web page |

## Licence

The code is under the [Apache License 2.0](LICENSE). You can use, change and share it, as long as
you keep the licence and [NOTICE](NOTICE), and say what you changed. Leaflet, and the bus, weather
and map data, have their own terms.

## Credits

Bus data from Transport for West Midlands. Weather from [Open-Meteo](https://open-meteo.com/)
(CC BY 4.0, free for non-commercial use). Map from
[OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, drawn with
[Leaflet](https://leafletjs.com/) (licence in `brumpulse/web/vendor`).

BrumPulse is a personal project and is not connected to TfWM or any bus operator.
