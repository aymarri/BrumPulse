from datetime import date, datetime

import pytest
from google.transit import gtfs_realtime_pb2

from brumpulse import __main__ as cli
from brumpulse import analysis, collector, config, store, timetable
from brumpulse.api import ApiError, AuthError, Client
from brumpulse.timetable import LONDON, to_timestamp

from fakes import APP_ID, APP_KEY, FakeTfwm, add_trip, gtfs_zip, new_feed, trips_around_now

DAY = date(2026, 11, 10)
NINE = 9 * 3600
SCHEDULE = {"T": [(1, "A", NINE, NINE, 0), (2, "B", NINE + 300, NINE + 300, 0),
                  (3, "C", NINE + 600, NINE + 600, 1)]}


def ts(day, seconds):
    return to_timestamp(day, seconds)


@pytest.fixture
def server():
    fake = FakeTfwm(trips_around_now())
    yield fake
    fake.close()


@pytest.fixture
def settings(server, tmp_path):
    return config.Config(APP_ID, APP_KEY, agency_id="NX", data_dir=tmp_path,
                         base_url=server.url)


@pytest.fixture
def db(tmp_path):
    connection = store.connect(tmp_path / "brumpulse.sqlite3")
    yield connection
    connection.close()


# --- settings ---

def test_env_file_from_notepad_is_read(tmp_path, monkeypatch):
    for name in ("TFWM_APP_ID", "TFWM_APP_KEY", "ROUTE", "POLL_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / ".env").write_text(
        '\ufeffTFWM_APP_ID=abc\n# note\nTFWM_APP_KEY="k=1"\nROUTE=11A\nPOLL_SECONDS=\n',
        encoding="utf-8")
    loaded = config.load(tmp_path)
    assert (loaded.app_id, loaded.app_key, loaded.route) == ("abc", "k=1", "11A")
    assert loaded.poll_seconds == 30
    assert "k=1" not in repr(loaded)


@pytest.mark.parametrize("text", ["", "TFWM_APP_ID=a\nTFWM_APP_KEY=b\nPOLL_SECONDS=2",
                                  "TFWM_APP_ID=a\nTFWM_APP_KEY=b\nPOLL_SECONDS=fast"])
def test_bad_settings_are_explained(tmp_path, monkeypatch, text):
    for name in ("TFWM_APP_ID", "TFWM_APP_KEY", "POLL_SECONDS"):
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


# --- against the fake server ---

def test_collector_survives_outages_and_logs_them(server, settings, db):
    server.script = ["ok", "500", "html", "empty", "403", "ok"]
    log, waits = [], []
    collector.run(db, Client(settings), settings, log.append, 6, waits.append)
    assert [r[0] for r in db.execute("SELECT ok FROM polls ORDER BY id")] == [1, 0, 0, 0, 0, 1]
    assert db.execute("SELECT COUNT(*) FROM estimates").fetchone()[0] == 9
    assert max(waits) > 290                      # backs off when the key is refused
    assert sum("Request failed" in line for line in log) == 1
    assert any("Back to normal" in line for line in log)
    assert "3 trips" in " ".join(log)


def test_every_request_shows_a_line(server, settings, db):
    log = []
    collector.run(db, Client(settings), settings, log.append, 4, lambda _: None)
    assert sum("3 trips" in line for line in log) == 4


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
