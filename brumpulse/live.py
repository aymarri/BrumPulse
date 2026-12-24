"""Work out roughly where each bus is.

TfWM's feed gives times at stops, not positions. A bus is placed on the straight line
between the last stop it should have left and the next one, by how much time has passed.
"""
from datetime import datetime, timedelta

from . import analysis
from .timetable import LONDON, to_timestamp

STALE_SECONDS = 300
MISSED_POLLS = 120  # a bus may drop out of the feed this long before it is hidden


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


def buses(db, route, now):
    feed_ts = analysis._latest_feed(db, route)
    result = {"now": int(now), "feed_ts": feed_ts or None,
              "stale": now - feed_ts > STALE_SECONDS, "buses": [], "next": None}
    if result["stale"]:
        return result  # positions worked out from old times would be fiction
    since = (datetime.fromtimestamp(now, LONDON).date() - timedelta(days=2)).isoformat()
    trips = db.execute(
        """SELECT e.service_date, e.trip_id, t.headsign FROM estimates e
           LEFT JOIN timetabled t USING (route, service_date, trip_id)
           WHERE e.route = ? AND e.service_date >= ?
           GROUP BY e.service_date, e.trip_id HAVING MAX(e.last_seen_ts) >= ?""",
        (route, since, feed_ts - MISSED_POLLS)).fetchall()
    for day, trip, headsign in trips:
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
            continue  # the timetable changed under this trip
        times = _fill(schedule, known)
        place = _place(schedule, times, now)
        if not place:
            continue
        after, lat, lon = place
        delay = times[after] - schedule[after][1]
        result["buses"].append({
            "id": f"{day} {trip}", "lat": round(lat, 5), "lon": round(lon, 5),
            "towards": headsign or schedule[-1][2] or "",
            "next_stop": schedule[after][2] or "", "next_ts": times[after],
            "delay": delay, "state": state(delay)})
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
