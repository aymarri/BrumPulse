"""Work out when a bus left each stop, from the places it was seen.

The route is taken as straight lines between stops. Each location is matched to the
nearest point on it, which says how many metres along the route the bus had got.
"""
import math
from collections import namedtuple

Stop = namedtuple("Stop", "sequence arrive depart lat lon")
Progress = namedtuple("Progress", "running next_stop delay")

OFF_ROUTE = 150  # metres from the straight lines at which a bus is not on its route
AT_STOP = 30     # still at the stop: buses queue behind each other, and GPS wobbles
# Longest silence, in seconds, in which a bus may pass a stop and still be timed there.
MAX_SILENCE = 120


def _xy(lat, lon):
    return lon * 67800, lat * 111200  # rough metres near Birmingham


def _line(stops):
    """[(stop, metres along the route)] for the stops whose place is known."""
    placed, total = [], 0
    for stop in stops:
        if stop.lat is None or stop.lon is None:
            continue
        if placed:
            total += math.dist(_xy(*placed[-1][0][3:]), _xy(*stop[3:]))
        placed.append((stop, total))
    return placed


def _choices(line, lat, lon):
    """[(metres off the route, metres along it)], one for each stretch that is near enough."""
    px, py = _xy(lat, lon)
    found = []
    for (stop, start), (following, end) in zip(line, line[1:]):
        (ax, ay), (bx, by) = _xy(*stop[3:]), _xy(*following[3:])
        dx, dy = bx - ax, by - ay
        done = ((px - ax) * dx + (py - ay) * dy) / ((dx * dx + dy * dy) or 1)
        done = min(1, max(0, done))
        off = math.hypot(px - ax - done * dx, py - ay - done * dy)
        if off <= OFF_ROUTE:
            found.append((off, start + done * (end - start)))
    return found


def _follow(line, points):
    """[(ts, metres along the route)], leaving out locations that are not on it.

    A route can use a street twice, so the nearest stretch may be the wrong one. The whole
    journey is matched at once, choosing the stretches that need the least going backwards.
    """
    steps = []  # [(ts, [(cost so far, metres along, choice at the step before)])]
    for ts, lat, lon in points:
        choices = _choices(line, lat, lon)
        if not choices:
            continue
        before = steps[-1][1] if steps else [(0, 0, None)]
        reached = []
        for off, along in choices:
            cost, came_from = min(
                (cost + (max(0, was - along) if steps else 0), i)
                for i, (cost, was, _) in enumerate(before))
            reached.append((cost + off, along, came_from))
        steps.append((ts, reached))
    track = []
    if steps:
        choice = min(range(len(steps[-1][1])), key=lambda i: steps[-1][1][i][:2])
        for ts, reached in reversed(steps):
            _, along, came_from = reached[choice]
            track.append((ts, along))
            choice = came_from
    return track[::-1]


def _departures(line, track):
    result = {}
    for stop, place in line[:-1]:
        # The last time it pulled away: it may have stood there, or come past beforehand
        # in the other direction on the trip before.
        passed = [(a, b) for a, b in zip(track, track[1:])
                  if a[1] <= place + AT_STOP < b[1]]
        if not passed:
            continue
        (ts, along), (next_ts, next_along) = passed[-1]
        if next_ts - ts <= MAX_SILENCE:
            done = max(0, (place - along) / (next_along - along))
            result[stop.sequence] = round(ts + done * (next_ts - ts))
    return result


def left(stops, points):
    """{stop sequence: when the bus left}, from its locations [(ts, lat, lon)] in order.

    The last stop is never included. Others are missing if the bus has not left yet, was
    off the route, or was not seen for over MAX_SILENCE around that time.
    """
    line = _line(stops)
    return _departures(line, _follow(line, points))


def latest(stops, points):
    """Progress at the newest location, or None if that is not on the route."""
    line = _line(stops)
    track = _follow(line, points)
    if not track or track[-1][0] != points[-1][0]:
        return None
    ts, along = track[-1]
    index = next((i for i, (_, place) in enumerate(line) if place > along), len(line) - 1)
    (before, start), (after, end) = line[index - 1], line[index]
    done = (along - start) / ((end - start) or 1)
    timetabled = before.depart + done * (after.arrive - before.depart)
    first, (_, finish) = line[0][0], line[-1]
    # Before its start time a bus may be waiting, or still on the trip before this one.
    started = ts >= first.depart or first.sequence in _departures(line, track)
    return Progress(started and along < finish - AT_STOP, after, round(ts - timetabled))
