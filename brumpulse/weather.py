"""Hourly Birmingham weather from Open-Meteo (free for non-commercial use, CC BY 4.0)."""
from datetime import datetime, timedelta, timezone

import requests

BASE_URL = "https://api.open-meteo.com"
LATITUDE, LONGITUDE = 52.48, -1.90
MAX_DAYS_BACK = 90
# Our column order, by Open-Meteo's names.
FIELDS = ("temperature_2m", "precipitation", "snowfall", "wind_speed_10m", "wind_gusts_10m")


class WeatherError(Exception):
    pass


def _fetch(start, end, base_url):
    try:
        response = requests.get(base_url + "/v1/forecast", timeout=(10, 30), params={
            "latitude": LATITUDE, "longitude": LONGITUDE, "hourly": ",".join(FIELDS),
            "start_date": start.isoformat(), "end_date": end.isoformat(),
            "timeformat": "unixtime", "timezone": "GMT"})
    except requests.RequestException as error:
        raise WeatherError(f"could not reach Open-Meteo ({type(error).__name__})") from None
    try:
        body = response.json()
        if response.status_code != 200:
            raise WeatherError(f"Open-Meteo refused the request: {body['reason']}")
        hourly = body["hourly"]
        return list(zip(hourly["time"], *(hourly[name] for name in FIELDS), strict=True))
    except (ValueError, KeyError, TypeError):
        raise WeatherError("Open-Meteo sent an unexpected reply "
                           f"(HTTP {response.status_code})") from None


def update(db, route, now, base_url=BASE_URL):
    """Save weather from the first day collected until now. Returns hours saved."""
    first = db.execute("SELECT MIN(ts) FROM polls WHERE route = ?", (route,)).fetchone()[0]
    if first is None:
        raise WeatherError("there is no bus data yet, so there are no dates to fetch")
    today = datetime.fromtimestamp(now, timezone.utc).date()
    start = max(datetime.fromtimestamp(first, timezone.utc).date(),
                today - timedelta(days=MAX_DAYS_BACK))
    # Hours still to come are forecasts, not weather, so they are left out.
    rows = [row for row in _fetch(start, today, base_url)
            if row[0] <= now and row[2] is not None]
    with db:
        db.executemany("INSERT OR REPLACE INTO weather VALUES (?,?,?,?,?,?)", rows)
    return len(rows)
