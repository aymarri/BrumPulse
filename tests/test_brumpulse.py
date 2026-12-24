import json
import sqlite3
import sys
import threading
import urllib.error
import urllib.request
from datetime import date, datetime

import pytest
from google.transit import gtfs_realtime_pb2

from brumpulse import __main__ as cli
from brumpulse import analysis, awake, collector, config, dashboard, live, store, timetable, weather
from brumpulse.api import ApiError, AuthError, Client
from brumpulse.timetable import LONDON, to_timestamp

from fakes import APP_ID, APP_KEY, add_trip, gtfs_zip, new_feed

DAY = date(2026, 11, 10)
NINE = 9 * 3600
SCHEDULE = {"T": [(1, "A", NINE, NINE, 0), (2, "B", NINE + 300, NINE + 300, 0),
                  (3, "C", NINE + 600, NINE + 600, 1)]}


def ts(day, seconds):
    return to_timestamp(day, seconds)


# --- settings ---

def test_env_file_from_notepad_is_read(tmp_path, monkeypatch):
    for name in ("TFWM_APP_ID", "TFWM_APP_KEY", "ROUTE", "POLL_SECONDS", "LOCATION_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        '\ufeffTFWM_APP_ID=abc\n# note\nTFWM_APP_KEY="k=1"\nROUTE=11A\nPOLL_SECONDS=\n',
        encoding="utf-8")
    loaded = config.load(tmp_path)
    assert (loaded.app_id, loaded.app_key, loaded.route) == ("abc", "k=1", "11A")
    assert (loaded.poll_seconds, loaded.location_seconds) == (60, 30)
    assert "k=1" not in repr(loaded)


KEY = "TFWM_APP_ID=a\nTFWM_APP_KEY=b\n"


@pytest.mark.parametrize("text", [
    "", KEY + "POLL_SECONDS=2", KEY + "POLL_SECONDS=fast", KEY + "LOCATION_SECONDS=2",
    KEY + "LOCATION_SECONDS=90",                       # too far apart to time a departure
    KEY + "POLL_SECONDS=15\nLOCATION_SECONDS=15"])     # over TfWM's daily limit together
def test_bad_settings_are_explained(tmp_path, monkeypatch, text):
    for name in ("TFWM_APP_ID", "TFWM_APP_KEY", "POLL_SECONDS", "LOCATION_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(text)
    with pytest.raises(config.ConfigError):
        config.load(tmp_path)


# --- timetable ---

def test_after_midnight_trip_belongs_to_previous_day():
    observed = datetime(2026, 11, 11, 0, 40, tzinfo=LONDON).timestamp()
    assert timetable.nearest_service_date(timetable.parse_time("24:30:00"), observed) == DAY


def test_early_bus_just_before_midnight_keeps_its_own_day():
    observed = datetime(2026, 11, 10, 23, 58, tzinfo=LONDON).timestamp()
    assert timetable.nearest_service_date(60, observed) == date(2026, 11, 11)


@pytest.mark.parametrize("day", [date(2026, 3, 29), date(2026, 10, 25), date(2026, 7, 1)])
def test_times_are_right_on_clock_change_days(day):
    local = datetime.fromtimestamp(ts(day, NINE), LONDON)
    assert (local.date(), local.hour) == (day, 9)


def test_route_is_picked_out_by_operator(tmp_path):
    path = tmp_path / "g.zip"
    path.write_bytes(gtfs_zip({"T": [("A", NINE), ("B", NINE + 300)]}))
    assert {r["agency"] for r in timetable.find_routes(path, "50")} == {
        "Test Buses", "Other Buses"}
    route = timetable.load_route(path, "50", "NX")
    assert route["route_ids"] == {"R50"} and set(route["trips"]) == {"T"}
    with pytest.raises(timetable.TimetableError):
        timetable.load_route(path, "999")


def test_calendar_exceptions_override_the_week():
    route = {"calendar": {"S": {"start_date": "20260101", "end_date": "20261231",
                                **{d: "1" for d in timetable.WEEKDAYS}}},
             "exceptions": {("S", "20261225"): False, ("S", "20270101"): True}}
    assert timetable.runs_on(route, "S", DAY)
    assert not timetable.runs_on(route, "S", date(2026, 12, 25))
    assert timetable.runs_on(route, "S", date(2027, 1, 1))
    assert not timetable.runs_on(route, "S", date(2027, 1, 2))


# --- matching ---

def match(feed, schedule=SCHEDULE, now=None):
    return collector.match_feed(feed, {"R50"}, schedule, now or ts(DAY, NINE))


def test_delay_is_estimate_minus_timetable():
    feed = new_feed(ts(DAY, NINE))
    add_trip(feed, "T", [(2, "B", ts(DAY, NINE + 300) + 240)])
    (row,) = match(feed).rows
    assert row[:5] == ("2026-11-10", "T", 2, "B", 0) and row[6] - row[5] == 240


def test_delay_only_updates_and_departures_are_understood():
    feed = new_feed(ts(DAY, NINE))
    update = add_trip(feed, "T", [])
    update.stop_time_update.add(stop_id="A", stop_sequence=1).arrival.delay = 0
    stop = update.stop_time_update.add(stop_id="B", stop_sequence=2)
    stop.arrival.delay, stop.departure.delay = -30, 90
    assert [r[6] - r[5] for r in match(feed).rows] == [0, 90]


def test_stop_ids_work_alone_but_ambiguous_ones_are_dropped():
    loop = {"T": SCHEDULE["T"][:2] + [(3, "A", NINE + 600, NINE + 600, 1)]}
    feed = new_feed(ts(DAY, NINE))
    add_trip(feed, "T", [(None, "A", ts(DAY, NINE)), (None, "B", ts(DAY, NINE + 300)),
                         (3, "A", ts(DAY, NINE + 600)), (2, "Z", ts(DAY, NINE))])
    assert [r[2] for r in match(feed, loop).rows] == [2, 3]


def test_unknown_trips_are_counted_only_on_our_route():
    feed = new_feed(ts(DAY, NINE))
    add_trip(feed, "new", [(1, "A", ts(DAY, NINE))])
    add_trip(feed, "else", [(1, "A", ts(DAY, NINE))], route_id="R1")
    result = match(feed)
    assert result.unmatched == 1 and not result.rows


def test_skipped_stops_and_cancelled_trips():
    feed = new_feed(ts(DAY, NINE))
    update = add_trip(feed, "T", [(1, "A", ts(DAY, NINE)), (2, "B", ts(DAY, NINE + 300))])
    update.stop_time_update[0].schedule_relationship = collector.STOP.SKIPPED
    assert [r[2] for r in match(feed).rows] == [2]
    update.trip.schedule_relationship = gtfs_realtime_pb2.TripDescriptor.CANCELED
    result = match(feed)
    assert result.cancelled == [("2026-11-10", "T")] and not result.rows


def test_absurd_times_are_ignored():
    feed = new_feed(ts(DAY, NINE))
    add_trip(feed, "T", [(1, "A", 2**60), (2, "B", ts(DAY, NINE + 300))])
    assert [r[2] for r in match(feed).rows] == [2]


# --- storage ---

def poll(db, at, estimate, trip="T"):
    feed = new_feed(at)
    add_trip(feed, trip, [(2, "B", estimate)])
    store.save_poll(db, "50", at, match(feed, now=at), 10)


def test_latest_estimate_wins_and_older_feed_cannot_overwrite(db):
    due = ts(DAY, NINE + 300)
    poll(db, due - 600, due + 60)
    poll(db, due - 60, due + 200)
    poll(db, due - 300, due + 999)
    assert db.execute("SELECT estimated_ts - scheduled_ts, last_seen_ts - first_seen_ts "
                      "FROM estimates").fetchall() == [(200, 540)]


def test_only_buses_that_were_followed_to_the_stop_count(db):
    due = ts(DAY, NINE + 300)
    poll(db, due - 60, due)
    assert analysis.settled(db, "50") == ([], 0)      # has not been yet
    store.save_poll(db, "50", due + 60, collector.Matched(due + 60))
    assert analysis.settled(db, "50") == ([(due, 0)], 0)
    next_due = ts(date(2026, 11, 11), NINE + 300)
    poll(db, next_due - 1200, next_due)               # then lost for 20 minutes
    store.save_poll(db, "50", next_due + 60, collector.Matched(next_due + 60))
    assert analysis.settled(db, "50") == ([(due, 0)], 1)


def follow(db, late, until, day=DAY, first=NINE - 1800):
    """Record trip T every 30 seconds like the real feed, which drops each stop once the
    bus has passed it or its timetabled time has gone, whichever is first."""
    for at in range(ts(day, first), ts(day, until) + 1, 30):
        feed = new_feed(at)
        listed = [(seq, stop, ts(day, due) + late) for seq, stop, _, due, _ in SCHEDULE["T"]
                  if at <= ts(day, due) + min(late, 0)]
        if listed:
            add_trip(feed, "T", listed)
        store.save_poll(db, "50", at, match(feed, now=at), 10)


def test_late_buses_count_although_the_feed_drops_their_stops_early(db):
    follow(db, late=420, until=NINE + 1800)
    assert sorted(analysis.settled(db, "50")[0]) == [
        (ts(DAY, NINE), 420), (ts(DAY, NINE + 300), 420)]


def test_late_bus_does_not_count_if_recording_stopped_before_it_came(db):
    follow(db, late=600, until=NINE + 360)       # due at A 09:10 and B 09:15
    store.save_poll(db, "50", ts(DAY, NINE + 7200), collector.Matched(ts(DAY, NINE + 7200)))
    assert analysis.settled(db, "50") == ([], 2)


def test_accuracy_includes_late_buses(db, monkeypatch):
    monkeypatch.setattr(analysis, "MIN_HOUR_SAMPLE", 1)
    follow(db, late=420, until=NINE + 1800)
    assert [(r["horizon"], r["n"], r["timetable_error"])
            for r in analysis.accuracy(db, "50")] == [(10, 2, 420), (20, 2, 420), (30, 2, 420)]


def test_database_from_first_version_still_works(server, settings, db):
    """Stage 1 databases have no coordinates: collect must fetch them, not fail."""
    client = Client(settings)
    collector.refresh_timetable(db, client, settings)
    with db:
        db.execute("DROP TABLE stop_points")
        db.execute("DROP TABLE forecasts")
        db.execute("CREATE TABLE stops (stop_id TEXT PRIMARY KEY, name TEXT)")
    upgraded = store.connect(settings.db_path)
    collector.run(upgraded, client, settings, lambda _: None, 1)
    assert upgraded.execute("SELECT name, lat FROM stop_points WHERE stop_id = 'A'"
                            ).fetchone() == ("Alpha", 52.40)
    upgraded.close()


def test_new_timetable_keeps_past_counts(db, tmp_path):
    def load(trip, now):
        path = tmp_path / "g.zip"
        path.write_bytes(gtfs_zip({trip: [("A", NINE), ("B", NINE + 300)]}))
        store.save_timetable(db, "50", "NX", timetable.load_route(path, "50", "NX"), now)
    load("old", ts(DAY, NINE))
    load("new", ts(date(2026, 11, 12), 3 * 3600))
    days = dict(db.execute("SELECT service_date, GROUP_CONCAT(trip_id) FROM timetabled "
                           "GROUP BY service_date"))
    assert days["2026-11-10"] == "old" and days["2026-11-13"] == "new"
    assert set(store.load_schedule(db)[1]) == {"new"}


# --- forecast history ---

def forecasts(db):
    return db.execute("SELECT horizon, estimated_ts, made_ts FROM forecasts "
                      "ORDER BY horizon").fetchall()


def test_forecasts_are_kept_at_10_20_and_30_minutes(db):
    due = ts(DAY, NINE + 300)
    for minutes, late in ((40, 0), (30, 60), (29, 90), (19, 120), (10, 180), (2, 240)):
        poll(db, due + late - minutes * 60, due + late)
    assert forecasts(db) == [
        (10, due + 180, due + 180 - 600),
        (20, due + 120, due + 120 - 19 * 60),
        (30, due + 60, due + 60 - 1800)]
    assert db.execute("SELECT estimated_ts FROM estimates").fetchall() == [(due + 240,)]


def test_forecast_missed_during_a_gap_is_not_made_up(db):
    due = ts(DAY, NINE + 300)
    poll(db, due - 25 * 60, due)       # between horizons: neither 30 nor 20
    poll(db, due - 5 * 60, due)
    assert forecasts(db) == []


def test_accuracy_compares_forecast_and_timetable(db):
    with db:
        for i in range(40):
            due = ts(DAY, NINE) + i * 60
            db.execute("INSERT INTO estimates VALUES (?,?,?,?,?,?,?,?,?,?)",
                       ("50", "2026-11-10", f"t{i}", 1, "A", 0, due, due + 300, due, due + 300))
            db.execute("INSERT INTO forecasts VALUES (?,?,?,?,?,?,?)",
                       ("50", "2026-11-10", f"t{i}", 1, 10, due - 300, due + 240))
    end = ts(DAY, NINE * 2)
    store.save_poll(db, "50", end, collector.Matched(end))
    (row,) = analysis.accuracy(db, "50")
    assert row == {"horizon": 10, "n": 40, "measured": False, "error": 60, "within": 1.0,
                   "timetable_error": 300, "timetable_within": 0.0}


# --- weather ---

def weather_body(start, rain):
    hours = [start + i * 3600 for i in range(len(rain))]
    return json.dumps({"hourly": {
        "time": hours, "temperature_2m": [5.0] * len(rain), "precipitation": rain,
        "snowfall": [0.0] * len(rain), "wind_speed_10m": [10.0] * len(rain),
        "wind_gusts_10m": [20.0] * len(rain)}}).encode()


def test_weather_is_saved_without_future_or_empty_hours(server, db):
    start, now = ts(DAY, 0), ts(DAY, 3 * 3600)
    store.save_poll(db, "50", start, collector.Matched(start))
    server.weather_body = weather_body(start, [0.0, 1.5, None, 0.0, 9.0])
    assert weather.update(db, "50", now, base_url=server.url) == 3
    assert db.execute("SELECT ts, rain_mm FROM weather ORDER BY ts").fetchall() == [
        (start, 0.0), (start + 3600, 1.5), (start + 3 * 3600, 0.0)]
    assert server.weather_query["start_date"] == ["2026-11-10"]
    assert not {"app_id", "app_key"} & set(server.weather_query)


@pytest.mark.parametrize("status,body", [
    (400, b'{"error":true,"reason":"bad dates"}'), (500, b"oops"), (200, b"<html>"),
    (200, b"{}")])
def test_weather_problems_are_explained(server, db, status, body):
    store.save_poll(db, "50", ts(DAY, 0), collector.Matched(ts(DAY, 0)))
    server.weather_status, server.weather_body = status, body
    with pytest.raises(weather.WeatherError):
        weather.update(db, "50", ts(DAY, 3600), base_url=server.url)
    assert db.execute("SELECT COUNT(*) FROM weather").fetchone()[0] == 0


def test_rain_is_matched_to_the_hour_it_fell_in(db):
    # Open-Meteo's 10:00 figure is the rain that fell from 09:00 to 10:00.
    with db:
        db.executemany("INSERT INTO weather VALUES (?,5,?,0,10,20)",
                       [(ts(DAY, 10 * 3600), 2.0), (ts(DAY, 11 * 3600), 0.0)])
    visits = [(ts(DAY, NINE), 600), (ts(DAY, NINE + 3599), 600), (ts(DAY, NINE + 3600), 0)]
    split = analysis.by_weather(db, visits)
    assert (split["wet"]["n"], split["wet"]["on_time"]) == (2, 0)
    assert (split["dry"]["n"], split["dry"]["on_time"], split["dry"]["hours"]) == (1, 1, 1)


# --- analysis ---

@pytest.mark.parametrize("delay,expected", [(-61, False), (-60, True), (359, True),
                                            (360, False)])
def test_official_on_time_limits(delay, expected):
    assert analysis.is_on_time(delay) is expected


def test_by_hour_uses_local_time_and_hides_thin_hours():
    summer = date(2026, 7, 1)
    data = [(ts(summer, NINE), d) for d in [0, 60, 600] * 10] + [(ts(summer, 0), 0)]
    (hour,) = analysis.by_hour(data)
    assert (hour["hour"], hour["n"], hour["median"]) == (9, 30, 60)
    assert hour["on_time"] == pytest.approx(2 / 3)


@pytest.fixture
def busy_route(db, tmp_path):
    """A bus every 3 minutes from 09:00 and from midnight, for an hour each, with five
    stops a minute apart. One lonely bus runs at 05:00."""
    trips = {f"{h}-{m}": [(s, h * 3600 + (m + i) * 60) for i, s in enumerate("ABCAB")]
             for h in (9, 24) for m in range(0, 55, 3)}
    trips["lonely"] = [("A", 18000), ("B", 18300)]
    path = tmp_path / "g.zip"
    path.write_bytes(gtfs_zip(trips))
    store.save_timetable(db, "50", "NX", timetable.load_route(path, "50", "NX"), ts(DAY, NINE))
    return db


def test_hours_are_counted_by_kind_of_day(busy_route):
    tuesday, wednesday, saturday = DAY, date(2026, 11, 11), date(2026, 11, 14)
    visits = ([(ts(day, NINE + i), 0) for day in (tuesday, wednesday, saturday)
               for i in range(30)]
              + [(ts(date(2026, 11, 12), NINE + i), 0) for i in range(29)]  # one too few
              + [(ts(date(2026, 11, 15), 60 + i), 0) for i in range(30)])   # Saturday night
    assert analysis.days_by_hour(busy_route, "50", visits) == [
        {"hour": 9, "days": {"Weekdays": 2, "Saturdays": 1, "Sundays": 0}},
        {"hour": 0, "days": {"Weekdays": 0, "Saturdays": 1, "Sundays": 0}}]


def test_status_shows_what_is_left_to_record(busy_route, settings):
    store.save_poll(busy_route, "50", ts(DAY, NINE), collector.Matched(ts(DAY, NINE)))
    text = analysis.status(busy_route, settings, ts(DAY, NINE + 60))
    assert "09:00       0 of 3      0 of 1      0 of 1" in text


def test_hours_with_enough_days_are_marked_done():
    rows = [{"hour": 9, "days": {"Weekdays": 4, "Saturdays": 1}}]
    assert analysis.days_table(rows)[-1] == "  09:00         done        done           -"


@pytest.fixture
def offline_from_nine_to_ten(db):
    """Recorded 08:59 to 09:01 and 10:00 to 10:02, with one bus due in each stretch,
    one while offline, and one after recording stopped. Only the 09:00 bus was seen."""
    with db:
        db.executemany("INSERT INTO timetabled VALUES ('50', '2026-11-10', ?, ?, 'City')",
                       [("T", ts(DAY, NINE)), ("offline", ts(DAY, NINE + 1800)),
                        ("missed", ts(DAY, NINE + 3660)), ("later", ts(DAY, NINE + 7200))])
    poll(db, ts(DAY, NINE), ts(DAY, NINE + 300))
    for start in (NINE - 60, NINE + 3600):
        for at in range(start, start + 121, 30):
            store.save_poll(db, "50", ts(DAY, at), collector.Matched(ts(DAY, at)))
    store.save_poll(db, "50", ts(DAY, NINE + 1800), error="TfWM answered HTTP 502")


def test_status_counts_only_buses_due_while_recording(db, settings, offline_from_nine_to_ten):
    text = analysis.status(db, settings, ts(DAY, NINE + 4 * 3600))
    assert "Timetabled trips due while recording: 2. Seen live: 1 (50%)" in text


def test_dashboard_counts_only_buses_due_while_recording(db, settings,
                                                         offline_from_nine_to_ten):
    result = dashboard.summary(db, settings)
    assert (result["trips_due"], result["trips_seen"]) == (2, 1)


# --- against the fake server ---

def test_collector_survives_outages_and_logs_them(server, settings, db):
    server.script = ["ok", "500", "html", "empty", "403", "ok"]
    log = []
    collector.run(db, Client(settings), settings, log.append, 6, lambda _: None)
    assert [r[0] for r in db.execute("SELECT ok FROM polls ORDER BY id")] == [1, 0, 0, 0, 0, 1]
    assert db.execute("SELECT COUNT(*) FROM estimates").fetchone()[0] == 9
    assert sum("Request failed" in line for line in log) == 1
    assert any("Back to normal" in line for line in log)
    assert "3 trips" in " ".join(log)


def test_every_request_shows_a_line(server, settings, db):
    log = []
    collector.run(db, Client(settings), settings, log.append, 4, lambda _: None)
    assert sum("3 trips" in line for line in log) == 4


def test_a_busy_database_does_not_stop_collection(server, settings, db, monkeypatch):
    real, calls, log = store.save_poll, [], []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)
    monkeypatch.setattr(store, "save_poll", flaky)
    collector.run(db, Client(settings), settings, log.append, 3, lambda _: None)
    assert db.execute("SELECT SUM(ok) FROM polls").fetchone()[0] == 2
    assert any("database is locked" in line for line in log)


def test_computer_is_kept_awake_only_while_collecting():
    with awake.keep_awake() as working:
        assert working is (sys.platform == "win32")


def test_wrong_key_stops_at_once_and_is_never_shown(server, settings, db):
    server.script = ["403"]
    with pytest.raises(AuthError) as caught:
        collector.run(db, Client(settings), settings, lambda _: None, 5, lambda _: None)
    assert APP_KEY not in str(caught.value)
    assert db.execute("SELECT COUNT(*) FROM polls").fetchone()[0] == 1


def test_damaged_timetable_does_not_stop_collection(server, settings, db, monkeypatch):
    client, log = Client(settings), []
    collector.refresh_timetable(db, client, settings)
    monkeypatch.setattr(collector, "timetable_due", lambda *_: True)
    monkeypatch.setattr("fakes.gtfs_zip", lambda _: gtfs_zip({}).replace(b"routes.txt", b"rubbish.xx"))
    collector.run(db, client, settings, log.append, 3, lambda _: None)
    assert db.execute("SELECT SUM(ok) FROM polls").fetchone()[0] == 3
    assert sum("not refreshed" in line for line in log) == 2  # at start, then once an hour


def test_unreachable_server_does_not_leak_the_key(settings, server):
    server.close()
    with pytest.raises(ApiError) as caught:
        Client(settings).trip_updates()
    assert APP_KEY not in str(caught.value) and caught.value.__suppress_context__


def test_commands_end_to_end(server, tmp_path, monkeypatch, capsys):
    for name, value in {"TFWM_APP_ID": APP_ID, "TFWM_APP_KEY": APP_KEY, "AGENCY_ID": "NX",
                        "TFWM_BASE_URL": server.url, "ROUTE": "50"}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["routes", "50"]) == 0
    assert "Test Buses" in capsys.readouterr().out
    assert cli.main(["status"]) == 0
    assert "Nothing collected" in capsys.readouterr().out

    def stop(_):
        raise KeyboardInterrupt
    real_run = collector.run
    monkeypatch.setattr(collector, "run", lambda *a, **k: real_run(*a, **k, sleep=stop))
    assert cli.main(["collect"]) == 0
    assert cli.main(["status"]) == 0
    assert cli.main(["chart"]) == 1              # too little data, said politely
    out = capsys.readouterr()
    assert "1 worked, 0 failed" in out.out and "Not enough data" in out.err
    assert APP_KEY not in out.out + out.err


def test_chart_is_drawn(db, tmp_path):
    rows = [("50", "2026-11-10", f"t{h}-{i}", 1, "A", 0, ts(DAY, h * 3600),
             ts(DAY, h * 3600) + i * 20, ts(DAY, h * 3600), ts(DAY, h * 3600) + i * 20)
            for h in (7, 8, 12, 24) for i in range(40)]
    with db:
        db.executemany("INSERT INTO estimates VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    store.save_poll(db, "50", ts(DAY, 26 * 3600), collector.Matched(ts(DAY, 26 * 3600)))
    out = tmp_path / "c.png"
    assert [h["hour"] for h in analysis.chart(db, "50", out)] == [7, 8, 12, 0]
    assert out.read_bytes().startswith(b"\x89PNG")


# --- live positions and dashboard ---

@pytest.fixture
def road(db, tmp_path):
    """One trip A, B, C at 09:00, 09:05 and 09:10, with nothing collected yet."""
    path = tmp_path / "g.zip"
    path.write_bytes(gtfs_zip({"T": [("A", NINE), ("B", NINE + 300), ("C", NINE + 600)]}))
    store.save_timetable(db, "50", "NX", timetable.load_route(path, "50", "NX"), ts(DAY, NINE))
    return db


def test_bus_is_placed_between_stops_by_time(road):
    due = ts(DAY, NINE + 300)
    poll(road, due + 270, due + 420)          # 7 minutes late at B, so it left A at 09:07
    (bus,) = live.buses(road, "50", due + 270)["buses"]
    assert (bus["next_stop"], bus["delay"], bus["state"]) == ("Beta", 420, "late")
    assert bus["lat"] == pytest.approx(52.41) and bus["lon"] == pytest.approx(-1.89)
    assert bus["towards"] == "City"


def test_buses_not_yet_started_or_finished_are_hidden(road):
    due = ts(DAY, NINE + 300)
    poll(road, due - 400, due)
    assert live.buses(road, "50", due - 400)["buses"] == []
    poll(road, due + 280, due)
    assert len(live.buses(road, "50", due + 280)["buses"]) == 1
    assert live.buses(road, "50", due + 301)["buses"] == []


def test_old_data_shows_no_buses(road):
    due = ts(DAY, NINE + 300)
    poll(road, due - 100, due)
    result = live.buses(road, "50", due + 250)
    assert result["stale"] and result["buses"] == []


def test_next_departure_is_shown_when_nothing_is_running(road):
    start = ts(DAY, NINE)
    store.save_poll(road, "50", start - 600, collector.Matched(start - 600))
    result = live.buses(road, "50", start - 600)
    assert result["buses"] == [] and result["next"] == {"ts": start, "towards": "City"}


def test_route_map_has_each_stretch_once(road):
    drawn = live.route_map(road)
    assert {s["name"] for s in drawn["stops"]} == {"Alpha", "Beta", "Gamma"}
    assert sorted(drawn["lines"]) == [[[52.40, -1.90], [52.42, -1.88]],
                                      [[52.42, -1.88], [52.44, -1.90]]]


@pytest.fixture
def page(settings):
    server = dashboard.Server(settings, 0)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()


def test_dashboard_works_with_an_empty_database(page):
    for path in dashboard.FILES:
        assert urllib.request.urlopen(page + path).status == 200
    answer = {name: json.load(urllib.request.urlopen(f"{page}/api/{name}"))
              for name in ("summary", "live", "route")}
    assert answer["summary"]["visits"] == 0 and answer["summary"]["hours"] == []
    assert answer["live"]["stale"] and answer["route"] == {"stops": [], "lines": []}


@pytest.mark.parametrize("path", ["/../config.py", "/.env", "/vendor/../../api.py"])
def test_dashboard_serves_only_its_own_files(page, path):
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(page + path)
    assert caught.value.code == 404


def test_dashboard_reads_while_collecting(page, server, settings, db):
    collector.run(db, Client(settings), settings, lambda _: None, 2, lambda _: None)
    answer = json.load(urllib.request.urlopen(page + "/api/live"))
    assert not answer["stale"] and len(answer["buses"]) >= 1
