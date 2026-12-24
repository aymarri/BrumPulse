"""Turn stored estimates into a status report and a chart."""
from collections import defaultdict
from datetime import datetime
from statistics import median, quantiles

from .timetable import LONDON

# Official definition: from 1 minute early to 5 minutes 59 seconds late.
EARLY_LIMIT = -60
LATE_LIMIT = 360
# How long before it was needed an estimate, or the bus itself, may have been last seen.
# Longer means the bus dropped out of the feed, or we were offline, and it is a guess.
MAX_LEAD = 180
# TfWM drops a stop once the bus has passed it or its timetabled time has gone, whichever
# is first. So a late bus's last estimate is as old as the bus is late. It still counts,
# as long as the bus was followed until it came, or until its last stop was dropped.
VISITS = """
    WITH tracked AS (
        SELECT *, MAX(last_seen_ts) OVER trip AS bus_seen_ts,
               MAX(scheduled_ts) OVER trip AS trip_end_ts
        FROM estimates WHERE route = :route
        WINDOW trip AS (PARTITION BY service_date, trip_id)),
    visits AS (
        SELECT *, MIN(estimated_ts, scheduled_ts) - last_seen_ts <= :lead
                  AND MIN(estimated_ts, trip_end_ts) - bus_seen_ts <= :lead AS followed
        FROM tracked WHERE is_last = 0 AND estimated_ts <= :latest)
"""
MIN_HOUR_SAMPLE = 30


def is_on_time(delay):
    return EARLY_LIMIT <= delay < LATE_LIMIT


# An hour counts as wet from this much rain. Below it is a trace nobody would notice.
WET_MM = 0.2
CLOSE = 120  # a forecast within 2 minutes counts as close


def _latest_feed(db, route):
    return db.execute("SELECT MAX(feed_ts) FROM polls WHERE route = ? AND ok = 1",
                      (route,)).fetchone()[0] or 0


def _limits(db, route):
    return {"route": route, "latest": _latest_feed(db, route), "lead": MAX_LEAD}


def settled(db, route):
    """[(scheduled_ts, delay seconds)] for buses that have been, plus the number rejected.

    Final stops are left out: arriving early at the end of the line is not a fault.
    """
    rows = db.execute(
        VISITS + "SELECT scheduled_ts, estimated_ts - scheduled_ts, followed FROM visits",
        _limits(db, route)).fetchall()
    good = [(scheduled, delay) for scheduled, delay, followed in rows if followed]
    return good, len(rows) - len(good)


def by_hour(observations):
    groups = defaultdict(list)
    for scheduled, delay in observations:
        groups[datetime.fromtimestamp(scheduled, LONDON).hour].append(delay)
    result = []
    for hour, delays in sorted(groups.items()):
        if len(delays) < MIN_HOUR_SAMPLE:
            continue
        low, _, high = quantiles(delays, n=4, method="inclusive")
        result.append({"hour": hour, "n": len(delays), "median": median(delays),
                       "low": low, "high": high,
                       "on_time": sum(map(is_on_time, delays)) / len(delays)})
    return result


def accuracy(db, route):
    """How close TfWM's forecasts came, next to simply trusting the timetable.

    The truth here is TfWM's own last estimate, under the same rules as `settled`.
    """
    groups = defaultdict(list)
    for horizon, forecast, final, scheduled in db.execute(
            VISITS + """SELECT f.horizon, f.estimated_ts, v.estimated_ts, v.scheduled_ts
               FROM visits v JOIN forecasts f USING
                   (route, service_date, trip_id, stop_sequence)
               WHERE v.followed""", _limits(db, route)):
        groups[horizon].append((abs(final - forecast), abs(final - scheduled)))
    result = []
    for horizon, pairs in sorted(groups.items()):
        if len(pairs) < MIN_HOUR_SAMPLE:
            continue
        forecast, table = zip(*pairs)
        result.append({
            "horizon": horizon, "n": len(pairs),
            "error": median(forecast), "within": sum(e <= CLOSE for e in forecast) / len(pairs),
            "timetable_error": median(table),
            "timetable_within": sum(e <= CLOSE for e in table) / len(pairs)})
    return result


def by_weather(db, observations):
    """Split stop visits into wet and dry hours. Not adjusted for time of day."""
    rain = dict(db.execute("SELECT ts, rain_mm FROM weather WHERE rain_mm IS NOT NULL"))
    groups = {"wet": ([], set()), "dry": ([], set())}
    for scheduled, delay in observations:
        hour_end = scheduled - scheduled % 3600 + 3600
        if hour_end in rain:
            delays, hours = groups["wet" if rain[hour_end] >= WET_MM else "dry"]
            delays.append(delay)
            hours.add(hour_end)
    return {name: {"n": len(delays), "hours": len(hours),
                   "on_time": sum(map(is_on_time, delays)) / len(delays) if delays else None,
                   "median": median(delays) if delays else None}
            for name, (delays, hours) in groups.items()}


def recorded(db, route, poll_seconds):
    """[(first, last)] stretches of successful requests. More than three missed polls
    end a stretch."""
    times = [r[0] for r in db.execute(
        "SELECT ts FROM polls WHERE route = ? AND ok = 1 ORDER BY ts", (route,))]
    if not times:
        return []
    limit = max(3 * poll_seconds, 90)
    breaks = [(a, b) for a, b in zip(times, times[1:]) if b - a > limit]
    return list(zip([times[0]] + [b for _, b in breaks],
                    [a for a, _ in breaks] + [times[-1]]))


def gaps(db, route, poll_seconds):
    """[(last before, first after)] for each time recording stopped and started again."""
    stretches = recorded(db, route, poll_seconds)
    return [(a, b) for (_, a), (b, _) in zip(stretches, stretches[1:])]


def coverage(db, route, poll_seconds):
    """(trips due, seen live, marked cancelled), for trips due to start while recording.

    Trips due during a gap could not have been seen, so they say nothing about the feed.
    """
    counts = [db.execute(
        """SELECT COUNT(*), COALESCE(SUM(EXISTS (
                    SELECT 1 FROM estimates e WHERE e.route = t.route
                    AND e.service_date = t.service_date AND e.trip_id = t.trip_id)), 0),
                  COALESCE(SUM(EXISTS (
                    SELECT 1 FROM cancelled c WHERE c.route = t.route
                    AND c.service_date = t.service_date AND c.trip_id = t.trip_id)), 0)
           FROM timetabled t WHERE route = ? AND start_ts BETWEEN ? AND ?""",
        (route, first, last)).fetchone() for first, last in recorded(db, route, poll_seconds)]
    return tuple(map(sum, zip(*counts))) or (0, 0, 0)


def _when(ts):
    return datetime.fromtimestamp(ts, LONDON).strftime("%a %d %b %H:%M")


def status(db, config, now):
    route = config.route
    total, ok, first, size, feed_ts = db.execute(
        "SELECT COUNT(*), SUM(ok), MIN(ts), SUM(bytes), MAX(feed_ts) FROM polls "
        "WHERE route = ?", (route,)).fetchone()
    if not total:
        return f"Nothing collected for route {route} yet. Run: python -m brumpulse collect"
    lines = [f"Route {route}, collecting since {_when(first)}",
             f"Requests: {ok} worked, {total - ok} failed, {size / 1e9:.2f} GB received"]
    if feed_ts:
        minutes = (now - feed_ts) / 60
        lines.append(f"Newest live data: {_when(feed_ts)} ({minutes:.0f} min ago)")
    for error, count in db.execute(
            "SELECT error, COUNT(*) FROM polls WHERE route = ? AND ok = 0 "
            "GROUP BY error ORDER BY 2 DESC LIMIT 3", (route,)):
        lines.append(f"  {count} x {error}")

    found = gaps(db, route, config.poll_seconds)
    if found:
        lines.append(f"Gaps: {len(found)}, {sum(b - a for a, b in found) / 3600:.1f} hours "
                     "in total. Longest:")
        for a, b in sorted(found, key=lambda g: g[0] - g[1])[:3]:
            lines.append(f"  {_when(a)} to {_when(b)}")
    else:
        lines.append("Gaps: none")

    due, seen, cancelled = coverage(db, route, config.poll_seconds)
    if due:
        lines.append(f"Timetabled trips due while recording: {due}. Seen live: {seen} "
                     f"({seen / due:.0%}). Marked cancelled: {cancelled}")
    unmatched = db.execute("SELECT unmatched FROM polls WHERE route = ? AND ok = 1 "
                           "ORDER BY id DESC LIMIT 1", (route,)).fetchone()
    if unmatched and unmatched[0]:
        lines.append(f"Warning: {unmatched[0]} live trips are not in the timetable, "
                     "so their delays cannot be worked out.")

    good, rejected = settled(db, route)
    lines.append(f"Usable stop delays: {len(good)} "
                 f"({rejected} left out, bus not followed all the way)")
    if good:
        delays = [d for _, d in good]
        lines.append(f"Typical delay: {median(delays) / 60:.1f} min. "
                     f"On time: {sum(map(is_on_time, delays)) / len(delays):.0%}")
        zero = sum(d == 0 for d in delays) / len(delays)
        if zero > 0.2:
            lines.append(f"Warning: {zero:.0%} of delays are exactly zero. The feed may be "
                         "repeating the timetable for buses it cannot track.")
    saved = db.execute("SELECT COUNT(*) FROM forecasts WHERE route = ?", (route,)).fetchone()[0]
    hours = db.execute("SELECT COUNT(*) FROM weather").fetchone()[0]
    lines.append(f"Forecasts saved at 10, 20 and 30 minutes ahead: {saved}")
    lines.append(f"Hours of weather saved: {hours}"
                 + ("" if hours else ". Run: python -m brumpulse weather"))
    return "\n".join(lines)


SURFACE, INK, MUTED = "#ffffff", "#191919", "#666666"
GRID, BASELINE, BLUE = "#e7e7e7", "#c2c2c2", "#257de0"


def chart(db, route, path):
    good, _ = settled(db, route)
    hours = by_hour(good)
    if not hours:
        raise ValueError(f"Not enough data to chart yet: at least {MIN_HOUR_SAMPLE} usable "
                         "stop delays are needed within one hour of the day.")
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    # Service hours from 4am, so buses after midnight sit at the end of their day.
    hours.sort(key=lambda h: (h["hour"] - 4) % 24)
    x = [(h["hour"] - 4) % 24 for h in hours]
    fig, (top, bottom) = plt.subplots(
        2, 1, figsize=(10, 7.6), dpi=160, sharex=True, facecolor=SURFACE)
    for axis in (top, bottom):
        axis.set_facecolor(SURFACE)
        axis.set_axisbelow(True)
        axis.grid(axis="y", color=GRID, linewidth=0.8)
        axis.tick_params(colors=MUTED, length=0, labelsize=9)
        for side in ("top", "right", "left", "bottom"):
            axis.spines[side].set_visible(False)

    # Points with a range: hours may be missing, and a line would bridge the hole.
    mid = [h["median"] / 60 for h in hours]
    low, high = [h["low"] / 60 for h in hours], [h["high"] / 60 for h in hours]
    top.axhline(0, color=BASELINE, linewidth=1, zorder=1)
    top.vlines(x, low, high, color=BLUE, alpha=0.35, linewidth=6, zorder=2)
    top.scatter(x, mid, s=70, color=BLUE, edgecolor=SURFACE, linewidth=1.5, zorder=3)
    top.set_ylim(min(0, *low) - 0.5, max(1, *high) + 0.8)
    for i in {mid.index(max(mid)), mid.index(min(mid))}:
        top.annotate(f"{mid[i]:.1f}", (x[i], mid[i]), xytext=(8, 0),
                     textcoords="offset points", va="center", fontsize=9, color=INK)
    top.set_title("Minutes late: dot is the typical bus, bar covers the middle half",
                  loc="left", fontsize=10.5, color=INK, pad=10)

    share = [h["on_time"] * 100 for h in hours]
    bottom.bar(x, share, width=0.5, color=BLUE)
    for xi, value in zip(x, share):
        bottom.text(xi, value + 2, f"{value:.0f}", ha="center", fontsize=8.5, color=INK)
    bottom.set_ylim(0, 110)
    bottom.set_yticks([0, 25, 50, 75, 100], ["0%", "25%", "50%", "75%", "100%"])
    bottom.axhline(0, color=BASELINE, linewidth=1)
    bottom.set_title("Share on time: 1 minute early to 5 min 59 s late",
                     loc="left", fontsize=10.5, color=INK, pad=10)
    span = range(min(x), max(x) + 1)
    bottom.set_xticks(list(span), [f"{(i + 4) % 24:02d}" for i in span])
    bottom.set_xlim(min(x) - 0.6, max(x) + 0.6)
    bottom.set_xlabel("Hour the bus was timetabled", fontsize=9, color=MUTED)

    first, last = min(s for s, _ in good), max(s for s, _ in good)
    dates = " to ".join(datetime.fromtimestamp(t, LONDON).strftime("%d %b %Y")
                        for t in (first, last))
    fig.text(0.06, 0.955, f"Route {route}: delays by hour of day",
             fontsize=15, weight="bold", color=INK)
    fig.text(0.06, 0.925, f"{dates}. {len(good):,} stop visits.", fontsize=9.5, color=MUTED)
    fig.text(0.06, 0.018,
             "Delays are TfWM's last estimate for each stop, not measured departures. "
             f"Hours with under {MIN_HOUR_SAMPLE} visits are hidden.",
             fontsize=8, color=MUTED)
    fig.subplots_adjust(left=0.06, right=0.98, top=0.865, bottom=0.10, hspace=0.24)
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)
    return hours
