# BrumPulse

BrumPulse tracks a Birmingham bus route live and measures how late it runs. This is
stage 1: record one route for a week, then chart its delays by hour of day.

It asks Transport for West Midlands (TfWM) for live predictions every 30 seconds,
matches each bus to the timetable, and keeps the latest estimate for every stop.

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
| `.venv\Scripts\python -m brumpulse chart` | Saves the chart to `data/delays.png` |

If `routes` shows more than one operator, put the right `AGENCY_ID` in `.env`.
`status` and `chart` work while `collect` is running in another window.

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

## Limitations

- Not yet run against the real TfWM feed. The tests use a stand-in server.
- Buses that TfWM does not track are missing, which may flatter or worsen the results.
- One route at a time.

## Tests

```
.venv\Scripts\python -m pytest
```
