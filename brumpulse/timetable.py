"""Read one route out of the network-wide GTFS timetable."""
import csv
import io
import zipfile
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")


class TimetableError(Exception):
    pass


@contextmanager
def _rows(archive, name):
    with archive.open(name) as raw:
        yield csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))


def parse_time(text):
    """'25:10:00' -> seconds. GTFS hours pass 24 for trips after midnight."""
    text = (text or "").strip()
    if not text:
        return None
    hours, minutes, seconds = text.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + int(seconds)


def _number(text):
    text = (text or "").strip()
    return float(text) if text else None


@lru_cache(maxsize=64)
def _day_start(service_date):
    # GTFS measures from noon minus 12 hours, which stays right when clocks change.
    noon = datetime(service_date.year, service_date.month, service_date.day, 12, tzinfo=LONDON)
    return int(noon.timestamp()) - 12 * 3600


def to_timestamp(service_date, seconds):
    return _day_start(service_date) + seconds


def nearest_service_date(seconds, observed_ts):
    """The service date that puts this timetabled time closest to the observed one."""
    day = datetime.fromtimestamp(observed_ts, LONDON).date()
    candidates = (day + timedelta(days=offset) for offset in (-2, -1, 0, 1))
    return min(candidates, key=lambda d: abs(to_timestamp(d, seconds) - observed_ts))


def find_routes(path, number):
    """Every route entry with this number, with its operator's name."""
    with zipfile.ZipFile(path) as archive:
        with _rows(archive, "agency.txt") as rows:
            agencies = {r.get("agency_id", ""): r["agency_name"] for r in rows}
        with _rows(archive, "routes.txt") as rows:
            return [
                {
                    "route_id": r["route_id"],
                    "agency_id": r.get("agency_id", ""),
                    "agency": agencies.get(r.get("agency_id", ""), "unknown"),
                    "name": r.get("route_long_name", ""),
                }
                for r in rows
                if r.get("route_short_name", "").strip().upper() == number.upper()
            ]


def load_route(path, number, agency_id=""):
    """Return the route's IDs, trips, stop times, stops and running days."""
    routes = [r for r in find_routes(path, number)
              if not agency_id or r["agency_id"] == agency_id]
    if not routes:
        wanted = f"route {number}" + (f" for agency {agency_id}" if agency_id else "")
        raise TimetableError(f"{wanted} is not in the TfWM timetable")
    route_ids = {r["route_id"] for r in routes}

    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        with _rows(archive, "trips.txt") as rows:
            trips = {
                r["trip_id"]: (r["route_id"], r["service_id"], r.get("trip_headsign", ""))
                for r in rows if r["route_id"] in route_ids
            }
        times = defaultdict(list)
        with _rows(archive, "stop_times.txt") as rows:
            for r in rows:
                if r["trip_id"] not in trips:
                    continue
                arrive = parse_time(r["arrival_time"])
                depart = parse_time(r["departure_time"])
                if arrive is None and depart is None:
                    continue
                times[r["trip_id"]].append((
                    int(r["stop_sequence"]), r["stop_id"],
                    depart if arrive is None else arrive,
                    arrive if depart is None else depart,
                ))
        for trip_stops in times.values():
            trip_stops.sort()
        used = {stop[1] for trip_stops in times.values() for stop in trip_stops}
        with _rows(archive, "stops.txt") as rows:
            stops = {r["stop_id"]: (r.get("stop_name", ""), _number(r.get("stop_lat")),
                                    _number(r.get("stop_lon")))
                     for r in rows if r["stop_id"] in used}

        services = {trip[1] for trip in trips.values()}
        calendar, exceptions = {}, {}
        if "calendar.txt" in names:
            with _rows(archive, "calendar.txt") as rows:
                calendar = {r["service_id"]: r for r in rows if r["service_id"] in services}
        if "calendar_dates.txt" in names:
            with _rows(archive, "calendar_dates.txt") as rows:
                exceptions = {(r["service_id"], r["date"]): r["exception_type"] == "1"
                              for r in rows if r["service_id"] in services}
    return {"route_ids": route_ids, "trips": trips, "times": dict(times),
            "stops": stops, "calendar": calendar, "exceptions": exceptions}


WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def runs_on(route, service_id, day: date):
    text = day.strftime("%Y%m%d")
    if (service_id, text) in route["exceptions"]:
        return route["exceptions"][(service_id, text)]
    row = route["calendar"].get(service_id)
    return bool(row and row["start_date"] <= text <= row["end_date"]
                and row[WEEKDAYS[day.weekday()]] == "1")
