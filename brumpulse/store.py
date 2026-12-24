"""SQLite storage. Every write is committed at once, so a crash loses one poll at most."""
import sqlite3
import time
from datetime import timedelta

from . import timetable, tracking

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS sched_routes (route_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS sched_stops (
    trip_id TEXT, stop_sequence INTEGER, stop_id TEXT,
    arrive INTEGER, depart INTEGER, is_last INTEGER,
    PRIMARY KEY (trip_id, stop_sequence)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS stop_points (
    stop_id TEXT PRIMARY KEY, name TEXT, lat REAL, lon REAL
);
CREATE TABLE IF NOT EXISTS timetabled (
    route TEXT, service_date TEXT, trip_id TEXT, start_ts INTEGER, headsign TEXT,
    PRIMARY KEY (route, service_date, trip_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS estimates (
    route TEXT, service_date TEXT, trip_id TEXT, stop_sequence INTEGER,
    stop_id TEXT, is_last INTEGER,
    scheduled_ts INTEGER, estimated_ts INTEGER,
    first_seen_ts INTEGER, last_seen_ts INTEGER,
    PRIMARY KEY (route, service_date, trip_id, stop_sequence)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS forecasts (
    route TEXT, service_date TEXT, trip_id TEXT, stop_sequence INTEGER,
    horizon INTEGER,  -- minutes ahead: 10, 20 or 30
    made_ts INTEGER, estimated_ts INTEGER,
    PRIMARY KEY (route, service_date, trip_id, stop_sequence, horizon)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS weather (
    ts INTEGER PRIMARY KEY,  -- end of the hour that rain and snow figures cover
    temp_c REAL, rain_mm REAL, snow_cm REAL, wind_kmh REAL, gust_kmh REAL
);
CREATE TABLE IF NOT EXISTS cancelled (
    route TEXT, service_date TEXT, trip_id TEXT, seen_ts INTEGER,
    PRIMARY KEY (route, service_date, trip_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS polls (
    id INTEGER PRIMARY KEY, ts INTEGER, route TEXT, ok INTEGER, error TEXT,
    feed_ts INTEGER, bytes INTEGER, trips INTEGER, unmatched INTEGER
);
-- Raw locations, and the timetable they were recorded under, are kept so that departures
-- can be worked out again if the method improves.
CREATE TABLE IF NOT EXISTS locations (
    route TEXT, service_date TEXT, trip_id TEXT, vehicle TEXT,
    ts INTEGER,  -- when the bus was there, not when we asked
    lat REAL, lon REAL, bearing REAL,
    stop_sequence INTEGER, status INTEGER,  -- as TfWM gives them, not used yet
    PRIMARY KEY (route, service_date, trip_id, vehicle, ts)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS trip_stops (
    route TEXT, service_date TEXT, trip_id TEXT, stop_sequence INTEGER,
    stop_id TEXT, arrive_ts INTEGER, depart_ts INTEGER, lat REAL, lon REAL,
    PRIMARY KEY (route, service_date, trip_id, stop_sequence)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS departures (  -- worked out from locations
    route TEXT, service_date TEXT, trip_id TEXT, stop_sequence INTEGER,
    scheduled_ts INTEGER, left_ts INTEGER,
    PRIMARY KEY (route, service_date, trip_id, stop_sequence)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS location_polls (
    id INTEGER PRIMARY KEY, ts INTEGER, route TEXT, ok INTEGER, error TEXT,
    feed_ts INTEGER, bytes INTEGER, trips INTEGER, unmatched INTEGER
);
"""

HORIZONS = (10, 20, 30)
# How far past a horizon a forecast may be and still count as made at it. After a longer
# gap the forecast is left out, because it would look better informed than it was.
HORIZON_SLACK = 180


def connect(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    # WAL lets "status" and "chart" read while the collector writes.
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    return db


def get_meta(db, key):
    row = db.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row[0] if row else None


def has_stop_points(db):
    """False for a database made before stop locations were stored."""
    return db.execute("SELECT 1 FROM stop_points LIMIT 1").fetchone() is not None


def save_timetable(db, number, agency_id, route, now=None):
    """Swap in a new timetable. Past days in `timetabled` are left alone."""
    now = time.time() if now is None else now
    today = timetable.datetime.fromtimestamp(now, timetable.LONDON).date()
    with db:
        for table in ("sched_routes", "sched_stops", "stop_points"):
            db.execute(f"DELETE FROM {table}")
        db.executemany("INSERT INTO sched_routes VALUES (?)",
                       [(r,) for r in route["route_ids"]])
        db.executemany(
            "INSERT OR REPLACE INTO sched_stops VALUES (?,?,?,?,?,?)",
            ((trip, seq, stop, arrive, depart, int(seq == stops[-1][0]))
             for trip, stops in route["times"].items()
             for seq, stop, arrive, depart in stops))
        db.executemany("INSERT INTO stop_points VALUES (?,?,?,?)",
                       [(stop, *details) for stop, details in route["stops"].items()])
        # Only days that have not begun are replaced, so counts already made stand.
        db.execute("DELETE FROM timetabled WHERE route = ? AND service_date > ?",
                   (number, today.isoformat()))
        have_today = db.execute(
            "SELECT 1 FROM timetabled WHERE route = ? AND service_date = ? LIMIT 1",
            (number, today.isoformat())).fetchone()
        # Yesterday too: its last buses run after midnight.
        for offset in range(-1, 9):
            day = today + timedelta(days=offset)
            if offset == 0 and have_today:
                continue
            db.executemany(
                "INSERT OR IGNORE INTO timetabled VALUES (?,?,?,?,?)",
                [(number, day.isoformat(), trip,
                  timetable.to_timestamp(day, route["times"][trip][0][3]), headsign)
                 for trip, (_, service, headsign) in route["trips"].items()
                 if trip in route["times"] and timetable.runs_on(route, service, day)])
        db.executemany("INSERT OR REPLACE INTO meta VALUES (?,?)", [
            ("route", number), ("agency_id", agency_id), ("timetable_ts", str(int(now)))])


def load_schedule(db):
    """(route IDs, {trip_id: [(sequence, stop_id, arrive, depart, is_last), ...]})"""
    trips = {}
    for trip, *stop in db.execute(
            "SELECT * FROM sched_stops ORDER BY trip_id, stop_sequence"):
        trips.setdefault(trip, []).append(tuple(stop))
    return {r[0] for r in db.execute("SELECT route_id FROM sched_routes")}, trips


def _at_horizons(route, result):
    for day, trip, sequence, _, _, _, estimated in result.rows:
        ahead = estimated - result.feed_ts
        for minutes in HORIZONS:
            if minutes * 60 - HORIZON_SLACK < ahead <= minutes * 60:
                yield route, day, trip, sequence, minutes, result.feed_ts, estimated


def save_poll(db, route, ts, result=None, size=0, error=None):
    with db:
        if result:
            db.executemany(
                """INSERT INTO estimates VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT DO UPDATE SET
                     estimated_ts = excluded.estimated_ts,
                     last_seen_ts = excluded.last_seen_ts
                   WHERE excluded.last_seen_ts >= last_seen_ts""",
                [(route, *row, result.feed_ts, result.feed_ts) for row in result.rows])
            # OR IGNORE keeps the first forecast at each horizon.
            db.executemany("INSERT OR IGNORE INTO forecasts VALUES (?,?,?,?,?,?,?)",
                           _at_horizons(route, result))
            db.executemany("INSERT OR IGNORE INTO cancelled VALUES (?,?,?,?)",
                           [(route, *row, result.feed_ts) for row in result.cancelled])
        _log_request(db, "polls", route, ts, result, size, error)


def _log_request(db, table, route, ts, result, size, error):
    db.execute(
        f"INSERT INTO {table} (ts, route, ok, error, feed_ts, bytes, trips, unmatched) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (int(ts), route, int(error is None), error,
         result.feed_ts if result else None, size,
         result.trips if result else 0, result.unmatched if result else 0))


def save_locations(db, route, ts, result=None, size=0, error=None):
    """Save one request, and work out again when each bus in it left its stops."""
    with db:
        if result:
            db.executemany("INSERT OR IGNORE INTO locations VALUES (?,?,?,?,?,?,?,?,?,?)",
                           [(route, *row) for row in result.rows])
            for day, trip in {row[:2] for row in result.rows}:
                _keep_stops(db, route, day, trip)
                _update_departures(db, route, day, trip)
        _log_request(db, "location_polls", route, ts, result, size, error)


def _keep_stops(db, route, day, trip):
    """Copy the trip's timetable the first time it is seen: the next one replaces it."""
    if db.execute("SELECT 1 FROM trip_stops WHERE route = ? AND service_date = ? "
                  "AND trip_id = ? LIMIT 1", (route, day, trip)).fetchone():
        return
    midnight = timetable.to_timestamp(timetable.date.fromisoformat(day), 0)
    db.execute(
        """INSERT INTO trip_stops
           SELECT ?, ?, trip_id, stop_sequence, stop_id, ? + arrive, ? + depart, lat, lon
           FROM sched_stops LEFT JOIN stop_points USING (stop_id) WHERE trip_id = ?""",
        (route, day, midnight, midnight, trip))


def load_journey(db, route, day, trip):
    """(stops, [(ts, lat, lon)]) for `tracking`. If two buses reported the same trip, only
    the one seen most is used: mixed together they would seem to jump about."""
    key = (route, day, trip)
    stops = [tracking.Stop(*row) for row in db.execute(
        "SELECT stop_sequence, arrive_ts, depart_ts, lat, lon FROM trip_stops "
        "WHERE route = ? AND service_date = ? AND trip_id = ? ORDER BY stop_sequence", key)]
    buses = {}
    for vehicle, *point in db.execute(
            "SELECT vehicle, ts, lat, lon FROM locations "
            "WHERE route = ? AND service_date = ? AND trip_id = ? ORDER BY vehicle, ts", key):
        buses.setdefault(vehicle, []).append(tuple(point))
    return stops, max(buses.values(), key=len, default=[])


def _update_departures(db, route, day, trip):
    stops, points = load_journey(db, route, day, trip)
    left = tracking.left(stops, points)
    db.execute("DELETE FROM departures WHERE route = ? AND service_date = ? AND trip_id = ?",
               (route, day, trip))
    db.executemany("INSERT INTO departures VALUES (?,?,?,?,?,?)",
                   [(route, day, trip, stop.sequence, stop.depart, left[stop.sequence])
                    for stop in stops if stop.sequence in left])
