# BrumPulse

BrumPulse tracks a Birmingham bus route live and measures how late it runs. This is
stage 1: record one route for a week, then chart its delays by hour of day.

It asks Transport for West Midlands (TfWM) for live predictions every 30 seconds,
matches each bus to the timetable, and keeps the latest estimate for every stop. It also
saves what TfWM was predicting 10, 20 and 30 minutes ahead, ready for stage 4.

## Setup (Windows)

You need Python 3.11 or newer.

1. Register at the [TfWM developer portal](https://api-portal.tfwm.org.uk/) for an app ID and key.
2. In this folder, run:

   ```
   py -m venv .venv
   .venv\Scripts\python -m pip install -r requirements.txt
   copy .env.example .env
   ```

3. Open `.env` and fill in `TFWM_APP_ID` and `TFWM_APP_KEY`. TfWM's API uses plain HTTP,
   so the key travels unencrypted. Do not reuse it as a password anywhere.

On Mac or Linux, use `python3` in place of `py`, `cp` in place of `copy`, and
`.venv/bin/python` in place of `.venv\Scripts\python`.

## Use

| Command | What it does |
|---|---|
| `.venv\Scripts\python -m brumpulse routes 50` | Checks the key and lists who runs route 50 |
| `.venv\Scripts\python -m brumpulse collect` | Records until you press Ctrl+C |
| `.venv\Scripts\python -m brumpulse status` | Shows progress, failures and gaps |
| `.venv\Scripts\python -m brumpulse dashboard` | Opens the live map and charts in your browser |
| `.venv\Scripts\python -m brumpulse weather` | Fetches the weather for the days collected |
| `.venv\Scripts\python -m brumpulse accuracy` | Compares TfWM's predictions with what happened |
| `.venv\Scripts\python -m brumpulse chart` | Saves the chart to `data/delays.png` |

If `routes` shows more than one operator, put the right `AGENCY_ID` in `.env`.
Everything else works while `collect` is running in another window. The dashboard needs
`collect` running to show live buses, and only your own computer can open it.

Run `weather` whenever you want it up to date, and at least every 90 days, which is as
far back as it goes.

For the week-long run, set the computer never to sleep. Stopping is safe: run `collect`
again and it carries on with the same data. Time spent off shows up as a gap.

The live feed covers the whole network, so each request may be a few megabytes. Run
`collect` for an hour and check "GB received" in `status` before leaving it for a week.
Raise `POLL_SECONDS` if it is too much for your connection.

## How delays are measured

- **Delay** is TfWM's last estimate for a stop minus the timetabled time. It is a
  prediction, not a measured departure.
- An estimate counts only if it was still being updated within 3 minutes of the bus's
  time. `status` shows how many were left out.
- **On time** means 1 minute early to 5 minutes 59 seconds late, the official limits.
  The official figures check selected timing points; this checks every stop except the
  last, so the two are not directly comparable.

- **Bus positions** on the map are estimates. TfWM's feed gives times at stops, not
  locations, so each bus is placed on a straight line between its last stop and its next.
- **Prediction accuracy** compares TfWM's earlier predictions with its own last estimate.
  "Timetable alone" shows how far out you would be by assuming every bus is on time.
- **Rain** means at least 0.2 mm in the hour. The comparison is not adjusted for time of
  day, so a difference could be rush hour rather than rain.

## Limitations

- Only briefly run against the real TfWM feed so far. The tests use a stand-in server.
- Buses that TfWM does not track are missing, which may flatter or worsen the results.
- One route at a time.

## Tests

```
.venv\Scripts\python -m pytest
```

## Credits

Bus data from Transport for West Midlands. Weather from [Open-Meteo](https://open-meteo.com/)
(CC BY 4.0, free for non-commercial use). Map from
[OpenStreetMap](https://www.openstreetmap.org/copyright) contributors, drawn with
[Leaflet](https://leafletjs.com/) (its licence is in `brumpulse/web/vendor`).
