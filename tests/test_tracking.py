"""When did the bus leave each stop? Worked out from where it was, on journeys we made up."""
import pytest

from brumpulse import tracking
from brumpulse.tracking import Stop

from fakes import drive

START = 1_800_000_000


def road(*places, minutes=5):
    """Stops this many minutes apart. Sequences start at 1."""
    return [Stop(i, START + (i - 1) * minutes * 60, START + (i - 1) * minutes * 60, lat, lon)
            for i, (lat, lon) in enumerate(places, 1)]


STOPS = road((52.40, -1.90), (52.41, -1.89), (52.42, -1.90), (52.43, -1.89))


def journey(stops, delays, stand=0):
    """[(reached, left, lat, lon)]: each stop left this late, after standing there."""
    return [(s.depart + late - stand, s.depart + late, s.lat, s.lon)
            for s, late in zip(stops, delays)]


def reports(path, first=None, last=None, every=30):
    first = path[0][0] - 60 if first is None else first
    return [(at, *drive(path, at)) for at in range(first, (last or path[-1][1] + 60) + 1, every)]


def delays(stops, points):
    left = tracking.left(stops, points)
    return [left[s.sequence] - s.depart if s.sequence in left else None for s in stops]


def test_known_delays_are_found_at_every_stop_but_the_last():
    late = [0, 130, 400, 420]
    found = delays(STOPS, reports(journey(STOPS, late)))
    assert found[:3] == pytest.approx(late[:3], abs=5)
    assert found[3] is None


def test_a_bus_that_stands_at_a_stop_is_timed_when_it_leaves():
    found = delays(STOPS, reports(journey(STOPS, [0, 200, 200, 200], stand=190)))
    assert found[:3] == pytest.approx([0, 200, 200], abs=30)


def test_a_wobbling_location_is_not_a_departure():
    path = journey(STOPS, [600, 600, 600, 600], stand=590)
    points = [(at, lat + (0.00015 if at // 30 % 2 else -0.00015), lon)
              for at, lat, lon in reports(path)]
    assert delays(STOPS, points)[:3] == pytest.approx([600, 600, 600], abs=30)


def test_a_bus_waiting_at_its_first_stop_has_not_left():
    path = journey(STOPS, [0, 0, 0, 0], stand=280)
    assert tracking.left(STOPS, reports(path, START - 240, START - 30)) == {}


def test_a_stop_passed_during_a_long_silence_is_not_guessed():
    points = [p for p in reports(journey(STOPS, [0, 0, 0, 0]))
              if not START + 240 < p[0] < START + 390]
    assert [d is None for d in delays(STOPS, points)] == [False, True, False, True]


def test_two_missed_requests_are_allowed():
    points = [p for p in reports(journey(STOPS, [0, 0, 0, 0]))
              if not START + 240 < p[0] < START + 330]
    assert delays(STOPS, points)[1] == pytest.approx(0, abs=15)


def test_a_bus_on_a_diversion_is_not_timed_at_the_stops_it_missed():
    points = [(at, lat, lon + 0.02 if START + 200 < at < START + 400 else lon)
              for at, lat, lon in reports(journey(STOPS, [0, 0, 0, 0]))]
    assert [d is None for d in delays(STOPS, points)] == [False, True, False, True]


def test_a_street_used_twice_is_not_confused():
    # Out along one street, round a block, and back past the same places.
    loop = road((52.400, -1.90), (52.410, -1.90), (52.420, -1.90), (52.420, -1.89),
                (52.410, -1.8999), (52.400, -1.8999))
    late = [60, 120, 180, 240, 300, 300]
    assert delays(loop, reports(journey(loop, late)))[:5] == pytest.approx(late[:5], abs=15)


def test_the_trip_before_in_the_other_direction_does_not_count():
    back = [(START - 1800 + i * 300, START - 1800 + i * 300, s.lat, s.lon)
            for i, s in enumerate(reversed(STOPS))]
    points = (reports(back, START - 1800, START - 900)
              + reports(journey(STOPS, [90, 90, 90, 90], stand=60), START - 870))
    assert delays(STOPS, points)[:3] == pytest.approx([90, 90, 90], abs=30)


def test_a_stop_with_no_coordinates_is_skipped():
    stops = [s._replace(lat=None, lon=None) if s.sequence == 2 else s for s in STOPS]
    found = delays(stops, reports(journey(STOPS, [0, 0, 0, 0])))
    assert found[1] is None and found[2] == pytest.approx(0, abs=30)


def test_nothing_known_gives_nothing():
    assert tracking.left(STOPS, []) == {}
    assert tracking.left([], reports(journey(STOPS, [0, 0, 0, 0]))) == {}


# --- where the bus is now, for the map ---

def now(stops, points):
    return tracking.latest(stops, points)


def test_the_latest_location_gives_the_next_stop_and_the_delay():
    points = reports(journey(STOPS, [420, 420, 420, 420]), last=START + 450 + 420)
    seen = now(STOPS, points)
    assert seen.running and seen.next_stop.sequence == 3
    assert seen.delay == pytest.approx(420, abs=2)


@pytest.mark.parametrize("name,late,until,running", [
    ("early at the first stop", 0, START - 30, False),
    ("overdue at the first stop", 200, START + 120, True),
    ("left early", -120, START - 30, True),
    ("finished", 0, START + 930, False)])
def test_only_buses_on_their_trip_are_running(name, late, until, running):
    points = reports(journey(STOPS, [late] * 4, stand=100), START - 600, until)
    assert now(STOPS, points).running is running


def test_a_bus_on_the_trip_before_is_not_running():
    back = [(START - 900 + i * 300, START - 900 + i * 300, s.lat, s.lon)
            for i, s in enumerate(reversed(STOPS))]
    assert now(STOPS, reports(back, last=START - 400)).running is False


def test_a_bus_off_its_route_has_no_known_delay():
    points = reports(journey(STOPS, [0, 0, 0, 0]), last=START + 400)
    assert now(STOPS, points + [(START + 430, 52.5, -1.8)]) is None
    assert now(STOPS, []) is None


def test_two_stops_in_the_same_place_are_fine():
    stops = road((52.40, -1.90), (52.41, -1.89), (52.41, -1.89))
    points = reports(journey(stops, [0, 0, 0]))
    assert now(stops, points).running is False
    assert set(tracking.left(stops, points)) == {1}
