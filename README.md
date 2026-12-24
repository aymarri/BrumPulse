# BrumPulse

[![Tests](https://github.com/aymarri/BrumPulse/actions/workflows/tests.yml/badge.svg)](https://github.com/aymarri/BrumPulse/actions/workflows/tests.yml)

**How late do Birmingham's buses really run, and can you trust the "due in 10 minutes" sign?**

BrumPulse follows one bus route live, records how late each bus is at every stop, and checks
how accurate the official predictions turn out to be. It starts with route 50, from the city
centre through Moseley and Kings Heath.

![The BrumPulse dashboard: a live map of route 50, a list of buses with minutes late, and charts of delay by hour](docs/dashboard-example.jpg)

*Example with simulated data. Real results will replace it once there are findings.*

## Why

Transport for West Midlands (TfWM) publishes a live feed, but each download only shows the
network at that moment. To ask "which hours are worst?" or "how good were the predictions?",
someone has to keep recording it. BrumPulse does that, and keeps the answers comparable with
the official definition of "on time".

## What it does

- **Records** where every bus on the route is every 30 seconds, and TfWM's predictions every
  minute. It logs its own gaps and failures.
- **Times** each bus as it leaves each stop, from its locations.
- **Maps** where the buses are and how late each one is.
- **Charts** the typical delay and share on time for each hour of the day.
- **Tests TfWM's predictions** made 10, 20 and 30 minutes ahead against what happened.
- **Adds the weather**, to compare rainy and dry hours.

## How it works

```mermaid
flowchart LR
    locations[TfWM bus locations] -->|every 30 seconds| collect
    predictions[TfWM predictions] -->|every 60 seconds| collect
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
| `status` | Shows progress, failures and gaps for each feed, how the delays were measured, and which hours still need recording |
| `autostart on` | Starts recording each time you log in to Windows. `autostart off` stops that |
| `weather` | Fetches the weather for the days collected, up to 90 days back |
| `accuracy` | Compares TfWM's predictions with when each bus left |
| `chart` | Saves the hourly chart to `data/delays.png` |

Leave `collect` running and use the others in a second window. The dashboard is only visible on
your own computer.

### Recording on a laptop

It does not have to run day and night. Record whenever the laptop is on, for a week or two.

- `status` ends with a table of how many days each hour has been recorded on. Aim for three
  weekdays, a Saturday and a Sunday, so that one odd day does not decide the result. A day counts
  for an hour once it has 30 delays.
- Stopping is safe. Run `collect` again and it carries on; the time off is logged as a gap. A
  second `collect` is refused while one is running.
- `autostart on` saves you remembering. It opens a window at each login; close it to stop.
- `collect` keeps Windows from going to sleep by itself, so plug the laptop in. Closing the lid or
  a restart for updates still stops the recording.
- Both feeds cover the whole region. In the daytime a predictions download is about 2.5 MB and a
  locations download about 0.14 MB: about 165 MB an hour, or 28 GB a week day and night. Record an hour
  and check "GB received" in `status` first. If it is too much, raise `POLL_SECONDS` in `.env`, but
  not above 90, so that one failed download never loses a prediction.
- If you made `.env` before locations were added, it may still say `POLL_SECONDS=30`. Change it
  to 60, or it will download about twice as much.

## How delays are measured

| Term | Meaning here |
|---|---|
| **Delay** | When the bus left the stop, minus the timetabled time. |
| **Left the stop** | Worked out from the bus's locations either side of the stop, if they are at most 2 minutes apart. A bus within 30 metres is still at the stop. |
| **Backup** | If there are no such locations, TfWM's last estimate for the stop. It counts only if the bus was followed to within 3 minutes of reaching the stop, or of the end of its timetable. `status` shows how many delays used it, and how many were left out. |
| **Prediction error** | TfWM's prediction, minus when the bus left. Backup times are not used, except for recordings with too few locations, and then `accuracy` says so. |
| **On time** | 1 minute early to 5 minutes 59 seconds late, the [official limits](https://assets.publishing.service.gov.uk/media/5f983abc8fa8f543f3e91424/bus-punctuality-questionnaire-guidance-notes.pdf). |
| **Typical** | The median: half of buses did better, half did worse. |
| **Timetable alone** | How far out you would be by assuming every bus is on time. A useful prediction has to beat it. |
| **Rain** | At least 0.2 mm in the hour. |

## Limitations

- **There are no findings yet.** The program works on the live feed, but not enough days have
  been recorded.
- **Departure times are not exact.** Locations come every 20 to 30 seconds. A bus that stood at a
  stop is timed from where it was last seen standing, so it may be up to half a minute early.
- **The route is drawn as straight lines between stops.** A bus over 150 metres from them, on a
  diversion for example, is not timed.
- **The map is a little behind.** Locations were about 45 seconds old when they reached us in a
  short check. A bus with none in the last 3 minutes is placed by TfWM's predictions, and faded.
- **Backup delays are less exact for late buses.** TfWM stops updating a stop at its timetabled
  time, so a bus 7 minutes late is judged on an estimate made 7 minutes before it came.
- **Location recording is new.** It has been tested with simulated buses and a one-minute check of
  the live feed, not yet with a full day.
- **A bus waiting just past its first stop can look as if it left early.** `status` warns if many
  seem to.
- **Hours that were not recorded are missing.** Recording on a laptop leaves out most of the night.
- **Public holidays are treated as ordinary days**, although fewer buses run and roads are quieter.
- **It checks every stop except the last.** Official figures use selected timing points, so the
  two are not directly comparable.
- **Buses that TfWM does not track are missing**, which could make results look better or worse.
- **The rain comparison ignores time of day**, so a difference could really be rush hour.
- **It follows one route at a time.**
- **TfWM says this API and its keys will be replaced in 2027**, so the collector will need updating.

## Roadmap

- [x] **1. First version:** record one route, chart its delays, live dashboard
- [ ] **First findings**, published here once each hour has been recorded on enough days
- [ ] **2. More routes:** follow several at once, with a database that suits them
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
| `tracking.py` | Works out when a bus left each stop from its locations |
| `timetable.py`, `api.py`, `weather.py` | Read the outside data |
| `store.py` | Database tables and writes |
| `analysis.py` | Delays, accuracy, weather comparison and status |
| `autostart.py`, `lock.py`, `awake.py` | Starting with Windows, one recording at a time, staying awake |
| `live.py`, `dashboard.py`, `web/` | Where the buses are now, and the web page |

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
