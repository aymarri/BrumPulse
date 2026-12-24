"""A stand-in TfWM server and timetable, so tests never touch the real one."""
import io
import threading
import time
import zipfile
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from google.transit import gtfs_realtime_pb2

from brumpulse.timetable import LONDON

APP_ID, APP_KEY = "test-id", "SECRET-KEY-123"
PLACES = {"A": (52.40, -1.90), "B": (52.42, -1.88), "C": (52.44, -1.90)}


def hms(seconds):
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def gtfs_zip(trips, start="20200101", end="20401231"):
    """trips: {trip_id: [(stop_id, seconds), ...]}, all on route R50, every day."""
    files = {
        "agency.txt": "\ufeffagency_id,agency_name\nNX,Test Buses\nOT,Other Buses\n",
        "routes.txt": "route_id,agency_id,route_short_name,route_long_name\n"
                      "R50,NX,50,City to Maypole\nR50B,OT,50,Elsewhere\nR1,NX,1,Not ours\n",
        "trips.txt": "route_id,service_id,trip_id,trip_headsign\n"
                     + "".join(f"R50,ALL,{t},City\n" for t in trips) + "R1,ALL,other,Away\n",
        "stop_times.txt": "trip_id,arrival_time,departure_time,stop_id,stop_sequence\n"
                          + "".join(f"{t},{hms(s)},{hms(s)},{stop},{i}\n"
                                    for t, stops in trips.items()
                                    for i, (stop, s) in enumerate(stops, 1))
                          + "other,08:00:00,08:00:00,A,1\n",
        "stops.txt": "stop_id,stop_name,stop_lat,stop_lon\n"
                     + "".join(f"{stop},{name},{lat},{lon}\n" for (stop, (lat, lon)), name
                               in zip(PLACES.items(), ("Alpha", "Beta", "Gamma"))),
        "calendar.txt": "service_id,monday,tuesday,wednesday,thursday,friday,saturday,"
                        f"sunday,start_date,end_date\nALL,1,1,1,1,1,1,1,{start},{end}\n",
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return buffer.getvalue()


def new_feed(ts):
    feed = gtfs_realtime_pb2.FeedMessage()
    feed.header.gtfs_realtime_version = "2.0"
    feed.header.timestamp = int(ts)
    return feed


def add_trip(feed, trip_id, updates, route_id="R50"):
    """updates: [(sequence or None, stop_id, timestamp)]"""
    entity = feed.entity.add(id=f"{trip_id}-{len(feed.entity)}")
    entity.trip_update.trip.trip_id = trip_id
    entity.trip_update.trip.route_id = route_id
    for sequence, stop_id, ts in updates:
        update = entity.trip_update.stop_time_update.add(stop_id=stop_id)
        if sequence is not None:
            update.stop_sequence = sequence
        update.arrival.time = int(ts)
    return entity.trip_update


def add_bus(feed, trip_id, ts, lat, lon, route_id="R50", vehicle="V1"):
    bus = feed.entity.add(id=f"{trip_id}-{len(feed.entity)}").vehicle
    bus.trip.trip_id, bus.trip.route_id = trip_id, route_id
    bus.position.latitude, bus.position.longitude, bus.position.bearing = lat, lon, 90
    bus.timestamp, bus.vehicle.id = int(ts), vehicle
    bus.current_stop_sequence, bus.current_status = 2, 2
    return bus


def drive(path, at):
    """(lat, lon) at this moment, for a bus with path [(reached, left, lat, lon)]."""
    if at <= path[0][1]:
        return path[0][2:]
    for (_, left, lat1, lon1), (reached, leaves, lat2, lon2) in zip(path, path[1:]):
        if at < reached:
            done = (at - left) / (reached - left)
            return lat1 + (lat2 - lat1) * done, lon1 + (lon2 - lon1) * done
        if at <= leaves:
            return lat2, lon2
    return path[-1][2:]


def trips_around_now():
    """Three trips, one of them under way, timed around the current minute."""
    now = datetime.now(LONDON)
    base = now.hour * 3600 + now.minute * 60
    if base < 7200:  # keep every start time positive just after midnight
        base += 86400
    return {f"T{i}": [("A", base + i * 600 - 600), ("B", base + i * 600),
                      ("C", base + i * 600 + 600)] for i in range(3)}


class FakeTfwm:
    """`script` holds one answer per predictions request: "ok", "500", "403", "html" or
    "empty". `location_script` does the same for bus locations."""

    def __init__(self, trips, delay=120):
        self.trips, self.delay, self.script, self.location_script = trips, delay, [], []
        self.weather_status, self.weather_body, self.weather_query = 200, b"{}", None
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                url = urlparse(self.path)
                query = parse_qs(url.query)
                if url.path == "/v1/forecast":
                    outer.weather_query = query
                    return self.reply(outer.weather_status, outer.weather_body)
                if query.get("app_key") != [APP_KEY] or query.get("app_id") != [APP_ID]:
                    return self.reply(403, b"Authentication failed")
                if url.path == "/gtfs/tfwm_gtfs.zip":
                    return self.reply(200, gtfs_zip(outer.trips))
                feeds = {"/gtfs/trip_updates": (outer.script, outer.live),
                         "/gtfs/vehicle_positions": (outer.location_script, outer.locations)}
                if url.path not in feeds:
                    return self.reply(404, b"")
                script, answer = feeds[url.path]
                mode = script.pop(0) if script else "ok"
                if mode.isdigit():
                    return self.reply(int(mode), b"broken")
                if mode in ("html", "empty"):
                    return self.reply(200, b"<html>sorry</html>" if mode == "html" else b"")
                self.reply(200, answer())

            def reply(self, code, body):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def live(self):
        from brumpulse.timetable import nearest_service_date, to_timestamp
        feed = new_feed(time.time())
        for trip, stops in self.trips.items():
            day = nearest_service_date(stops[0][1], time.time())
            add_trip(feed, trip, [(i, stop, to_timestamp(day, s) + self.delay)
                                  for i, (stop, s) in enumerate(stops, 1)])
        return feed.SerializeToString()

    def locations(self):
        """Every bus 20 seconds ago, on time to the second for the delay it is running with."""
        from brumpulse.timetable import nearest_service_date, to_timestamp
        seen = int(time.time()) - 20
        feed = new_feed(time.time())
        for trip, stops in self.trips.items():
            day = nearest_service_date(stops[0][1], seen)
            times = [to_timestamp(day, s) + self.delay for _, s in stops]
            add_bus(feed, trip, seen, *drive(
                [(t, t, *PLACES[stop]) for t, (stop, _) in zip(times, stops)], seen))
        return feed.SerializeToString()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
