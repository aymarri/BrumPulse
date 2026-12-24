"""Recording where buses are: from the feed, through the database, to the answers."""
from datetime import date

import pytest

from brumpulse import __main__ as cli
from brumpulse import analysis, collector, dashboard, live, store, timetable
from brumpulse.api import Client
from brumpulse.timetable import to_timestamp

from fakes import PLACES, add_bus, add_trip, drive, gtfs_zip, new_feed

DAY = date(2026, 11, 10)
NINE = to_timestamp(DAY, 9 * 3600)
TIMES = {1: NINE, 2: NINE + 300, 3: NINE + 600}
SEEN_EVERY = 30  # a bus is timed from the last place it was seen standing, so up to this early


def save_timetable(db, folder, trips, now=NINE):
    path = folder / "g.zip"
    path.write_bytes(gtfs_zip(trips))
    store.save_timetable(db, "50", "NX", timetable.load_route(path, "50", "NX"), now)


@pytest.fixture
def road(db, tmp_path):
    """One trip A, B, C at 09:00, 09:05 and 09:10, with nothing collected yet."""
    save_timetable(db, tmp_path, {"T": [("A", 9 * 3600), ("B", 9 * 3600 + 300),
                                        ("C", 9 * 3600 + 600)]})
    return db


def path(late):
    return [(TIMES[i] + late, TIMES[i] + late, *PLACES[stop])
            for i, stop in enumerate("ABC", 1)]


def see(db, at, late, trip="T", old=20):
    """One locations request, for a bus running this late, with a location this old."""
    feed = new_feed(at)
    add_bus(feed, trip, at - old, *drive(path(late), at - old))
    result = collector.match_locations(feed, *store.load_schedule(db), at)
    store.save_locations(db, "50", at, result, 1000)


def predict(db, at, late):
    """One predictions request, dropping each stop once it is passed or its time has gone."""
    feed = new_feed(at)
    listed = [(i, stop, TIMES[i] + late) for i, stop in enumerate("ABC", 1)
              if at <= TIMES[i] + min(late, 0)]
    if listed:
        add_trip(feed, "T", listed)
    store.save_poll(db, "50", at, collector.match_feed(feed, *store.load_schedule(db), at), 1000)


def record(db, really, predicted, first=NINE - 2400, last=NINE + 1500, blind=()):
    """Both feeds. `blind` is a (from, to) time when locations could not be fetched."""
    for at in range(first, last + 1, 30):
        if (at - first) % 60 == 0:
            predict(db, at, predicted)
        if not (blind and blind[0] <= at <= blind[1]):
            see(db, at, really)


# --- matching ---

def match(feed, now=NINE + 60):
    schedule = {"T": [(1, "A", 32400, 32400, 0), (2, "B", 32700, 32700, 1)]}
    return collector.match_locations(feed, {"R50"}, schedule, now)


def test_a_location_keeps_its_own_time_not_the_request_time():
    feed = new_feed(NINE + 60)
    add_bus(feed, "T", NINE + 15, 52.41, -1.89, vehicle="4001")
    (row,) = match(feed).rows
    assert row == ("2026-11-10", "T", "4001", NINE + 15, 52.41, -1.89, 90, 2, 2)


def test_a_bus_after_midnight_belongs_to_the_day_it_started():
    schedule = {"T": [(1, "A", 86100, 86100, 0), (2, "B", 88200, 88200, 1)]}
    at = to_timestamp(date(2026, 11, 11), 1200)
    feed = new_feed(at)
    add_bus(feed, "T", at, 52.41, -1.89)
    assert collector.match_locations(feed, {"R50"}, schedule, at).rows[0][0] == "2026-11-10"


def test_unusable_locations_are_ignored():
    feed = new_feed(NINE)
    add_bus(feed, "T", 0, 52.41, -1.89)                      # no time
    add_bus(feed, "T", NINE + 9999, 52.41, -1.89)            # from the future
    add_bus(feed, "T", NINE - 9999, 52.41, -1.89)            # hours old
    add_bus(feed, "T", NINE, 0, 0)                           # in the Atlantic
    add_bus(feed, "T", NINE, float("nan"), -1.89)
    add_bus(feed, "T", NINE, 52.41, -1.89).ClearField("position")
    assert match(feed, NINE).rows == []


def test_only_our_route_is_kept_and_unknown_trips_are_counted():
    feed = new_feed(NINE)
    add_bus(feed, "new", NINE, 52.41, -1.89)
    add_bus(feed, "else", NINE, 52.41, -1.89, route_id="R1")
    result = match(feed, NINE)
    assert (result.unmatched, result.rows) == (1, [])


# --- storage ---

def test_every_raw_location_is_kept_once(road):
    for at in (NINE + 60, NINE + 90):
        see(road, at, 0)
    see(road, NINE + 100, 0, old=30)                         # the 09:01:10 one again
    assert road.execute("SELECT ts FROM locations").fetchall() == [(NINE + 40,), (NINE + 70,)]
    assert road.execute("SELECT SUM(ok), SUM(bytes) FROM location_polls").fetchone() == (3, 3000)


def test_locations_keep_the_timetable_they_were_recorded_under(road, tmp_path):
    see(road, NINE + 60, 0)
    save_timetable(road, tmp_path, {"T": [("C", 0), ("A", 60)], "new": [("A", 0), ("B", 60)]})
    see(road, NINE + 90, 0)
    assert road.execute("SELECT stop_id, depart_ts, lat FROM trip_stops ORDER BY stop_sequence"
                        ).fetchall() == [(s, TIMES[i], PLACES[s][0])
                                         for i, s in enumerate("ABC", 1)]


def test_a_second_bus_on_the_same_trip_does_not_confuse_the_first(road):
    for at in range(NINE - 60, NINE + 700, 30):
        see(road, at, 120)
        if at % 120 == 0:
            feed = new_feed(at)
            add_bus(feed, "T", at - 20, *PLACES["A"], vehicle="V2")
            store.save_locations(road, "50", at, collector.match_locations(
                feed, *store.load_schedule(road), at), 0)
    delays = [d for _, d in analysis.settled(road, "50")[0]]
    assert delays == pytest.approx([120, 120], abs=SEEN_EVERY)


# --- delays ---

def test_delay_comes_from_locations_not_from_tfwm(road):
    record(road, really=420, predicted=120)
    visits, left_out = analysis.settled(road, "50")
    assert [s for s, _ in sorted(visits)] == [TIMES[1], TIMES[2]] and left_out == 0
    assert [d for _, d in visits] == pytest.approx([420, 420], abs=SEEN_EVERY)
    assert analysis.timed(road, "50") == 2


def test_tfwms_estimate_is_the_backup_for_a_stop_missed(road):
    record(road, really=120, predicted=90, blind=(NINE + 330, NINE + 510))
    first, second = sorted(analysis.settled(road, "50")[0])
    assert first[1] == pytest.approx(120, abs=SEEN_EVERY) and second == (TIMES[2], 90)
    assert analysis.timed(road, "50") == 1


def test_a_bus_only_the_locations_feed_showed_still_counts(road):
    for at in range(NINE - 60, NINE + 700, 30):
        see(road, at, 60)
    assert len(analysis.settled(road, "50")[0]) == 2


def test_a_day_without_locations_stays_on_tfwms_estimates(road):
    for at in range(NINE - 600, NINE + 1500, 30):
        predict(road, at, 120)
    assert sorted(analysis.settled(road, "50")[0]) == [(TIMES[1], 120), (TIMES[2], 120)]
    assert analysis.timed(road, "50") == 0


def test_predictions_are_judged_against_when_the_bus_left(road, monkeypatch):
    monkeypatch.setattr(analysis, "MIN_HOUR_SAMPLE", 1)
    record(road, really=420, predicted=120)                  # always 5 minutes out
    rows = analysis.accuracy(road, "50")
    assert [(r["horizon"], r["n"], r["measured"]) for r in rows] == [
        (10, 2, True), (20, 2, True), (30, 2, True)]
    for r in rows:
        assert r["error"] == pytest.approx(300, abs=SEEN_EVERY)
        assert r["timetable_error"] == pytest.approx(420, abs=SEEN_EVERY)


def test_measured_and_unmeasured_forecasts_are_never_mixed(road, monkeypatch):
    monkeypatch.setattr(analysis, "MIN_HOUR_SAMPLE", 1)
    record(road, really=120, predicted=90, blind=(NINE + 330, NINE + 510))
    assert {(r["n"], r["measured"]) for r in analysis.accuracy(road, "50")} == {(1, True)}


# --- status ---

def test_status_reports_both_feeds_and_the_backup(road, settings):
    record(road, really=120, predicted=90, blind=(NINE + 330, NINE + 510))
    store.save_locations(road, "50", NINE + 1530, error="TfWM answered HTTP 502")
    text = analysis.status(road, settings, NINE + 1560)
    assert "Predictions: 66 worked, 0 failed" in text
    assert "Locations: 124 worked, 1 failed" in text
    assert "1 x TfWM answered HTTP 502" in text
    assert "Gaps in predictions: none" in text
    assert "Gaps in locations: 1," in text
    assert "1 timed from bus locations, 1 from TfWM's last estimate" in text


def test_status_works_before_any_locations(road, settings):
    predict(road, NINE, 0)
    assert "Locations: none recorded yet" in analysis.status(road, settings, NINE + 60)


def test_predictions_every_minute_are_not_gaps(road, settings):
    for at in (0, 60, 180, 240, 480):
        store.save_poll(road, "50", NINE + at, collector.Matched(NINE + at))
    assert analysis.gaps(road, "50", settings.poll_seconds) == [(NINE + 240, NINE + 480)]


# --- against the fake server ---

def collect(db, settings, predictions, log=None):
    """Run until this many predictions requests, without really waiting between them."""
    collector.run(db, Client(settings), settings, (log if log is not None else []).append,
                  predictions, lambda _: None)


def requests(db, feed):
    return [ok for ok, in db.execute(f"SELECT ok FROM {feed} ORDER BY id")]


@pytest.fixture
def clock(monkeypatch):
    """A clock that only moves when told to. `clock.sleep` moves it."""
    class Clock:
        now = 0.0

        def sleep(self, seconds):
            self.now += seconds
    fake = Clock()
    monkeypatch.setattr(collector.time, "monotonic", lambda: fake.now)
    return fake


def test_locations_are_fetched_twice_as_often_as_predictions(server, settings, db, clock):
    log = []
    collector.run(db, Client(settings), settings, log.append, 4, clock.sleep)
    assert requests(db, "polls") == [1] * 4
    assert requests(db, "location_polls") == [1] * 7
    assert clock.now == 180
    assert db.execute("SELECT COUNT(DISTINCT trip_id) FROM locations").fetchone() == (3,)
    assert sum("3 bus locations" in line for line in log) == 7


def test_locations_carry_on_when_predictions_fail(server, settings, db):
    server.script, log = ["ok", "500", "html"], []
    collect(db, settings, 4, log)
    assert requests(db, "polls") == [1, 0, 0, 1]
    assert requests(db, "location_polls") == [1] * 7
    assert [line.split(" ", 3)[3] for line in log if "failed" in line or "normal" in line] == [
        "Request failed for predictions: TfWM answered HTTP 500. Will keep trying.",
        "Back to normal for predictions."]


def test_predictions_carry_on_when_locations_are_refused_from_the_start(server, settings, db):
    server.location_script, log = ["403"] * 9, []
    collect(db, settings, 4, log)
    assert requests(db, "polls") == [1] * 4
    assert requests(db, "location_polls") == [0]             # tried again only after 5 minutes
    assert sum("Request failed for locations" in line for line in log) == 1


def test_a_refusal_slows_down_only_the_feed_it_came_from(server, settings, db):
    server.script = ["ok", "403"]
    collect(db, settings, 3)                                 # at 0, 60 and then 360 seconds
    assert requests(db, "polls") == [1, 0, 1]
    assert requests(db, "location_polls") == [1] * 13


def test_a_slow_answer_is_not_followed_by_a_burst(server, settings, db, clock,
                                                  monkeypatch):
    real, asked = Client.vehicle_positions, []
    real_predictions, predictions = Client.trip_updates, []

    def slow(client):
        asked.append(clock.now)
        clock.now += 200 if len(asked) == 2 else 1
        return real(client)
    monkeypatch.setattr(Client, "vehicle_positions", slow)
    monkeypatch.setattr(Client, "trip_updates", lambda client: (
        predictions.append(clock.now), real_predictions(client))[1])
    collector.run(db, Client(settings), settings, lambda _: None, 4, clock.sleep)
    assert asked[:4] == [0, 30, 230, 260]
    assert predictions[:3] == [1, 231, 291]


def test_a_database_from_before_locations_still_works(server, settings, db):
    for table in ("locations", "trip_stops", "departures", "location_polls"):
        db.execute(f"DROP TABLE {table}")
    upgraded = store.connect(settings.db_path)
    collect(upgraded, settings, 1)
    assert requests(upgraded, "location_polls") == [1]
    upgraded.close()


# --- the map ---

def follow(db, late, until, first=NINE - 300):
    for at in range(first, until + 1, 30):
        see(db, at, late)


def test_map_shows_where_the_bus_really_was(road):
    follow(road, 120, NINE + 450)
    predict(road, NINE + 420, 0)                             # TfWM thinks it is on time
    (bus,) = live.buses(road, "50", NINE + 460)["buses"]
    assert (bus["lat"], bus["lon"]) == pytest.approx(drive(path(120), NINE + 430), abs=1e-5)
    assert bus["seen_ts"] == NINE + 430
    assert (bus["next_stop"], bus["towards"], bus["state"]) == ("Gamma", "City", "on_time")
    assert bus["delay"] == pytest.approx(120, abs=2)
    assert bus["next_ts"] == pytest.approx(TIMES[3] + 120, abs=2)


def test_map_works_when_only_locations_are_coming_in(road):
    predict(road, NINE - 3600, 0)
    follow(road, 120, NINE + 450)
    result = live.buses(road, "50", NINE + 460)
    assert not result["stale"] and result["feed_ts"] == NINE + 450
    assert len(result["buses"]) == 1


def test_map_estimates_a_bus_whose_location_is_old(road):
    follow(road, 0, NINE + 60)
    for at in range(NINE, NINE + 361, 60):
        predict(road, at, 120)
    (bus,) = live.buses(road, "50", NINE + 361)["buses"]
    assert bus["seen_ts"] is None and bus["delay"] == 120


def test_a_bus_waiting_to_start_is_not_on_the_map(road):
    follow(road, 0, NINE - 30)
    predict(road, NINE - 30, -60)                            # TfWM says it has gone
    assert live.buses(road, "50", NINE - 20)["buses"] == []


def test_a_bus_on_a_diversion_is_shown_where_it_is_with_tfwms_delay(road):
    follow(road, 0, NINE + 330)
    for at in (NINE + 240, NINE + 300):
        predict(road, at, 60)
    feed = new_feed(NINE + 360)
    add_bus(feed, "T", NINE + 350, 52.43, -1.86)
    store.save_locations(road, "50", NINE + 360, collector.match_locations(
        feed, *store.load_schedule(road), NINE + 360))
    (bus,) = live.buses(road, "50", NINE + 361)["buses"]
    assert (bus["lat"], bus["lon"]) == (52.43, -1.86)
    assert (bus["delay"], bus["seen_ts"]) == (60, NINE + 350)


def test_a_bus_missing_from_two_predictions_is_still_shown(road):
    predict(road, NINE + 240, 0)
    for at in (300, 360, 420):
        store.save_poll(road, "50", NINE + at, collector.Matched(NINE + at))
    assert len(live.buses(road, "50", NINE + 430)["buses"]) == 1


def test_a_trip_seen_only_by_its_location_counts_as_seen(road, settings):
    for at in range(NINE - 60, NINE + 700, 60):
        store.save_poll(road, "50", at, collector.Matched(at))
    follow(road, 0, NINE + 600)
    assert analysis.coverage(road, "50", settings.poll_seconds)[:2] == (1, 1)


def test_dashboard_says_how_many_delays_were_timed(road, settings):
    record(road, really=120, predicted=90, blind=(NINE + 330, NINE + 510))
    result = dashboard.summary(road, settings)
    assert (result["visits"], result["timed"]) == (2, 1)


@pytest.mark.parametrize("measured,said", [
    (True, "when each bus left the stop, from its locations"),
    (False, "TfWM's own last estimate, which makes them look better")])
def test_accuracy_says_what_the_truth_was(capsys, measured, said):
    cli.print_accuracy([{"horizon": 10, "n": 40, "error": 60, "within": 1.0, "measured": measured,
                         "timetable_error": 300, "timetable_within": 0.0}])
    assert said in capsys.readouterr().out


# --- buses that wait just past their first stop ---

def leave(db, trips):
    """trips: [(delay at the first stop, delay at the second)]"""
    with db:
        for i, delays in enumerate(trips):
            for seq in (1, 2, 3):
                db.execute("INSERT INTO trip_stops VALUES (?,?,?,?,'A',?,?,52.4,-1.9)",
                           ("50", "2026-11-10", f"t{i}", seq, TIMES[seq], TIMES[seq]))
            for seq, late in enumerate(delays, 1):
                if late is not None:
                    db.execute("INSERT INTO departures VALUES ('50','2026-11-10',?,?,?,?)",
                               (f"t{i}", seq, TIMES[seq], TIMES[seq] + late))


def test_buses_early_only_at_the_first_stop_are_noticed(db):
    leave(db, [(-400, 30), (-90, 40),        # parked past the stop, then on time
               (-120, -100), (60, 200),      # really early, and on time
               (None, 30), (-400, None)])    # not enough to tell
    assert analysis.waiting_past_first_stop(db, "50") == (2, 4)


@pytest.mark.parametrize("odd,warned", [(5, True), (1, False)])
def test_status_warns_only_if_many_do_it(db, settings, odd, warned):
    predict(db, NINE, 0)
    leave(db, [(-400, 30)] * odd + [(0, 30)] * 20)
    assert ("first stop" in analysis.status(db, settings, NINE + 60)) is warned
