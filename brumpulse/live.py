"""Say where each bus is, and how late it is running.

A bus is shown where it was last seen. If its location is missing or old, it is placed on
the straight line between the last stop it should have left, by TfWM's predictions, and
the next one, by how much time has passed.
"""
from datetime import datetime, timedelta

from . import analysis, store, tracking
from .timetable import LONDON, to_timestamp

STALE_SECONDS = 300
MISSING_SECONDS = 180  # a bus may be missing from the predictions this long: 3 requests
LOCATION_SECONDS = 180  # an older location is too far from where the bus is now


def _fill(schedule, known):
    """Estimated time at every stop. Gaps borrow the delay of the nearest known stop before,
    or, at the start of the trip, the first known stop after."""
    first_delay = next(known[seq] - due for seq, due, *_ in schedule if seq in known)
    delay, times = first_delay, []
    for seq, due, *_ in schedule:
        if seq in known:
            delay = known[seq] - due
        times.append(max(due + delay, times[-1] if times else 0))
    return times


def _place(schedule, times, now):
    """(index of next stop, lat, lon), or None if the bus is not on the road."""
    if not times[0] <= now < times[-1]:
        return None
    after = next(i for i, t in enumerate(times) if t > now)
    (lat1, lon1), (lat2, lon2) = schedule[after - 1][3:5], schedule[after][3:5]
    if None in (lat1, lon1, lat2, lon2):
        return None
    done = (now - times[after - 1]) / (times[after] - times[after - 1])
    return after, lat1 + (lat2 - lat1) * done, lon1 + (lon2 - lon1) * done


def state(delay):
    return "early" if delay < analysis.EARLY_LIMIT else (
        "on_time" if delay < analysis.LATE_LIMIT else "late")


def _by_location(db, route, day, trip, now):
    """(newest location, progress), each None if not known."""
    stops, points = store.load_journey(db, route, day, trip)
    if not points or points[-1][0] < now - LOCATION_SECONDS:
        return None, None
    return points[-1], tracking.latest(stops, points)


def _by_prediction(db, route, day, trip, now):
    """The bus placed by TfWM's predicted times, or None if it is not on the road."""
    date = datetime.strptime(day, "%Y-%m-%d").date()
    schedule = [
        (seq, to_timestamp(date, depart), name, lat, lon)
        for seq, depart, name, lat, lon in db.execute(
            """SELECT stop_sequence, depart, name, lat, lon FROM sched_stops
               LEFT JOIN stop_points USING (stop_id)
               WHERE trip_id = ? ORDER BY stop_sequence""", (trip,))]
    known = dict(db.execute(
        "SELECT stop_sequence, estimated_ts FROM estimates "
        "WHERE route = ? AND service_date = ? AND trip_id = ?", (route, day, trip)))
    if not any(row[0] in known for row in schedule):
        return None  # the timetable changed under this trip
    times = _fill(schedule, known)
    place = _place(schedule, times, now)
    if not place:
        return None
    after, lat, lon = place
    return {"lat": lat, "lon": lon, "next_stop": schedule[after][2], "next_ts": times[after],
            "delay": times[after] - schedule[after][1]}


def _find_bus(db, route, day, trip, now):
    seen, progress = _by_location(db, route, day, trip, now)
    if progress:
        if not progress.running:
            return None
        stop = progress.next_stop
        name = db.execute(
            """SELECT name FROM trip_stops LEFT JOIN stop_points USING (stop_id)
               WHERE route = ? AND service_date = ? AND trip_id = ? AND stop_sequence = ?""",
            (route, day, trip, stop.sequence)).fetchone()[0]
        bus = {"next_stop": name, "next_ts": max(stop.arrive + progress.delay, int(now)),
               "delay": progress.delay}
    else:
        # No recent location, or it is off the route, where only TfWM can say how late it is.
        bus = _by_prediction(db, route, day, trip, now)
    if bus and seen:
        bus["lat"], bus["lon"] = seen[1:]
    return bus and {**bus, "seen_ts": seen[0] if seen else None}


def buses(db, route, now):
    predicted_ts = analysis.latest_feed(db, route)
    feed_ts = max(predicted_ts, analysis.latest_feed(db, route, "location_polls"))
    result = {"now": int(now), "feed_ts": feed_ts or None,
              "stale": now - feed_ts > STALE_SECONDS, "buses": [], "next": None}
    if result["stale"]:
        return result  # positions worked out from old times would be fiction
    since = (datetime.fromtimestamp(now, LONDON).date() - timedelta(days=2)).isoformat()
    trips = db.execute(
        """SELECT bus.service_date, bus.trip_id, COALESCE(NULLIF(headsign, ''), (
                      SELECT name FROM sched_stops JOIN stop_points USING (stop_id)
                      WHERE trip_id = bus.trip_id ORDER BY stop_sequence DESC LIMIT 1), '')
           FROM (
               SELECT service_date, trip_id FROM estimates
               WHERE route = :route AND service_date >= :since AND last_seen_ts >= :predicted
               UNION
               SELECT service_date, trip_id FROM locations
               WHERE route = :route AND service_date >= :since AND ts >= :located) bus
           LEFT JOIN timetabled t ON t.route = :route AND t.service_date = bus.service_date
                                  AND t.trip_id = bus.trip_id""",
        {"route": route, "since": since, "located": now - LOCATION_SECONDS,
         # Predictions may have stopped while locations carry on: then none are used.
         "predicted": (predicted_ts - MISSING_SECONDS
                       if now - predicted_ts <= STALE_SECONDS else now + 1)}).fetchall()
    for day, trip, towards in trips:
        bus = _find_bus(db, route, day, trip, now)
        if bus:
            result["buses"].append({
                **bus, "id": f"{day} {trip}", "lat": round(bus["lat"], 5),
                "lon": round(bus["lon"], 5), "towards": towards,
                "next_stop": bus["next_stop"] or "", "state": state(bus["delay"])})
    result["buses"].sort(key=lambda bus: -bus["delay"])
    if not result["buses"]:
        coming = db.execute("SELECT start_ts, headsign FROM timetabled WHERE route = ? "
                            "AND start_ts > ? ORDER BY start_ts LIMIT 1", (route, now)).fetchone()
        if coming:
            result["next"] = {"ts": coming[0], "towards": coming[1]}
    return result


def route_map(db):
    """Stops, and each stretch between neighbouring stops once."""
    stops = db.execute("SELECT stop_id, name, lat, lon FROM stop_points "
                       "WHERE lat IS NOT NULL AND lon IS NOT NULL").fetchall()
    where = {stop: [lat, lon] for stop, _, lat, lon in stops}
    pairs = db.execute(
        """SELECT DISTINCT stop_id, following FROM (
               SELECT stop_id, LEAD(stop_id) OVER (
                   PARTITION BY trip_id ORDER BY stop_sequence) AS following
               FROM sched_stops) WHERE following IS NOT NULL""").fetchall()
    return {"stops": [{"name": name, "lat": lat, "lon": lon} for _, name, lat, lon in stops],
            "lines": [[where[a], where[b]] for a, b in pairs if a in where and b in where]}
