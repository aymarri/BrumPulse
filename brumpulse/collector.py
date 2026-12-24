"""Match the live feed to the timetable, and keep doing it until told to stop."""
import sqlite3
import time
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime

from google.transit import gtfs_realtime_pb2

from . import store, timetable
from .api import ApiError, AuthError

TRIP = gtfs_realtime_pb2.TripDescriptor
STOP = gtfs_realtime_pb2.TripUpdate.StopTimeUpdate
DAY = 24 * 3600
AUTH_RETRY_SECONDS = 300
TIMETABLE_RETRY_SECONDS = 3600


@dataclass
class Matched:
    feed_ts: int
    rows: list = field(default_factory=list)
    cancelled: list = field(default_factory=list)
    trips: int = 0
    unmatched: int = 0  # live trips on our route that the timetable does not know


def _estimate(update, arrive, depart):
    """(timetabled seconds, 'time' or 'delay', value), departure first, or None.

    Official punctuality is about when a bus leaves a stop, hence departure first.
    """
    for name, scheduled in (("departure", depart), ("arrival", arrive)):
        if update.HasField(name):
            event = getattr(update, name)
            if event.time:
                return scheduled, "time", event.time
            if event.HasField("delay"):
                return scheduled, "delay", event.delay
    return None


def _is_sane(estimate, feed_ts):
    _, kind, value = estimate
    return abs(value - feed_ts) < 2 * DAY if kind == "time" else abs(value) < DAY / 2


def _find_stop(update, stops):
    if update.HasField("stop_sequence"):
        for stop in stops:
            if stop[0] == update.stop_sequence:
                # A different stop at this position means the timetables disagree.
                if not update.stop_id or update.stop_id == stop[1]:
                    return stop
    same = [s for s in stops if update.stop_id and s[1] == update.stop_id]
    # A stop served twice in one trip is ambiguous without a sequence number.
    return same[0] if len(same) == 1 else None


def match_feed(feed, route_ids, schedule, now):
    # The feed's own clock is used, so a frozen feed does not look fresh.
    feed_ts = min(int(feed.header.timestamp) or int(now), int(now))
    result = Matched(feed_ts)
    for entity in feed.entity:
        if not entity.HasField("trip_update"):
            continue
        update = entity.trip_update
        trip_id = update.trip.trip_id
        stops = schedule.get(trip_id)
        if stops is None:
            if update.trip.route_id in route_ids:
                result.unmatched += 1
            continue

        if update.trip.schedule_relationship == TRIP.CANCELED:
            try:
                day = datetime.strptime(update.trip.start_date, "%Y%m%d").date()
            except ValueError:
                day = timetable.nearest_service_date(stops[0][3], feed_ts)
            result.cancelled.append((day.isoformat(), trip_id))
            continue

        found = []
        for stop_update in update.stop_time_update:
            if stop_update.schedule_relationship in (STOP.SKIPPED, STOP.NO_DATA):
                continue
            stop = _find_stop(stop_update, stops)
            estimate = stop and _estimate(stop_update, stop[2], stop[3])
            if estimate and _is_sane(estimate, feed_ts):
                found.append((stop, estimate))
        if not found:
            continue
        result.trips += 1
        day = _service_date(found, feed_ts)
        for (sequence, stop_id, _, _, is_last), (seconds, kind, value) in found:
            scheduled = timetable.to_timestamp(day, seconds)
            estimated = value if kind == "time" else scheduled + value
            result.rows.append((day.isoformat(), trip_id, sequence, stop_id, is_last,
                                scheduled, int(estimated)))
    return result


def _service_date(found, feed_ts) -> date:
    for _, (seconds, kind, value) in found:
        if kind == "time":
            return timetable.nearest_service_date(seconds, value)
    return timetable.nearest_service_date(found[0][1][0], feed_ts)


def timetable_is_current(db, config):
    return (store.get_meta(db, "route") == config.route
            and store.get_meta(db, "agency_id") == config.agency_id)


def timetable_due(db, now):
    """Refresh daily, in the small hours when few buses run, or at 36 hours at worst."""
    age = now - int(store.get_meta(db, "timetable_ts") or 0)
    hour = datetime.fromtimestamp(now, timetable.LONDON).hour
    return age > 1.5 * DAY or (age > 12 * 3600 and 2 <= hour < 4)


def refresh_timetable(db, client, config):
    client.download_timetable(config.gtfs_path)
    try:
        route = timetable.load_route(config.gtfs_path, config.route, config.agency_id)
    except (zipfile.BadZipFile, KeyError, ValueError) as error:
        raise timetable.TimetableError(
            f"the timetable file is damaged or has changed format ({error!r})") from error
    if not route["times"]:
        raise timetable.TimetableError(f"route {config.route} has no timetabled trips")
    store.save_timetable(db, config.route, config.agency_id, route)


def poll_once(db, client, config, route_ids, schedule):
    now = time.time()
    try:
        feed, size = client.trip_updates()
    except ApiError as error:
        store.save_poll(db, config.route, now, error=str(error))
        raise
    result = match_feed(feed, route_ids, schedule, time.time())
    store.save_poll(db, config.route, now, result, size)
    return result


def run(db, client, config, log=print, max_polls=None, sleep=time.sleep):
    if (not timetable_is_current(db, config) or timetable_due(db, time.time())
            or not store.has_stop_points(db)):
        log("Downloading the timetable. This can take a few minutes.")
        try:
            refresh_timetable(db, client, config)
        except (ApiError, timetable.TimetableError) as error:
            if not timetable_is_current(db, config):
                raise  # nothing to compare against, so there is no point starting
            log(f"Timetable not refreshed: {error}. Carrying on with the saved one.")
    route_ids, schedule = store.load_schedule(db)
    log(f"Collecting route {config.route} every {config.poll_seconds}s "
        f"({len(schedule)} timetabled trips). Press Ctrl+C to stop.")

    timetable_retry_at = 0
    failing = False
    polls = 0
    while max_polls is None or polls < max_polls:
        started = time.monotonic()
        wait = config.poll_seconds
        try:
            result = poll_once(db, client, config, route_ids, schedule)
        except (ApiError, sqlite3.OperationalError) as error:
            # A locked or full database costs one poll, not the whole run.
            if isinstance(error, AuthError):
                if polls == 0:
                    raise  # a wrong key at the start needs fixing, not retrying
                wait = max(wait, AUTH_RETRY_SECONDS)
            if not failing:
                log(f"{_clock()} Request failed: {error}. Will keep trying.")
            failing = True
        else:
            if failing:
                log(f"{_clock()} Back to normal.")
            failing = False
            # One line per request: silence looks the same as a freeze.
            log(f"{_clock()} {result.trips} trips, {len(result.rows)} stop estimates"
                + (f", {result.unmatched} trips not in timetable"
                   if result.unmatched else ""))
        polls += 1

        now = time.time()
        if timetable_due(db, now) and now >= timetable_retry_at:
            try:
                refresh_timetable(db, client, config)
                route_ids, schedule = store.load_schedule(db)
                log(f"{_clock()} Timetable refreshed.")
            except (ApiError, timetable.TimetableError, sqlite3.OperationalError) as error:
                timetable_retry_at = now + TIMETABLE_RETRY_SECONDS
                log(f"{_clock()} Timetable not refreshed: {error}. Trying again in an hour.")
        if max_polls is None or polls < max_polls:
            sleep(max(0, wait - (time.monotonic() - started)))


def _clock():
    return datetime.now().strftime("%d %b %H:%M:%S")
