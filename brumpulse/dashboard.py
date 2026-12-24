"""A web page on this computer only. It reads the database and never contacts TfWM."""
import json
import os
import sqlite3
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from statistics import median
from urllib.parse import urlparse

from . import analysis, live, store

WEB = Path(__file__).parent / "web"
# Types are spelled out because Windows can report .js files as plain text.
FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/vendor/leaflet.js": ("vendor/leaflet.js", "text/javascript; charset=utf-8"),
    "/vendor/leaflet.css": ("vendor/leaflet.css", "text/css; charset=utf-8"),
}
SUMMARY_SECONDS = 60


def summary(db, config):
    route = config.route
    first = db.execute("SELECT MIN(ts) FROM polls WHERE route = ?", (route,)).fetchone()[0]
    visits, _ = analysis.settled(db, route)
    delays = [delay for _, delay in visits]
    due, seen, cancelled = analysis.coverage(db, route, config.poll_seconds)
    return {
        "route": route, "since": first, "visits": len(visits),
        "timed": analysis.timed(db, route),
        "needed": analysis.MIN_HOUR_SAMPLE,
        "on_time": sum(map(analysis.is_on_time, delays)) / len(delays) if delays else None,
        "median": median(delays) if delays else None,
        "trips_due": due, "trips_seen": seen, "trips_cancelled": cancelled,
        "hours": analysis.by_hour(visits), "accuracy": analysis.accuracy(db, route),
        "weather": analysis.by_weather(db, visits),
    }


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows, reuse would let two dashboards share one port without an error.
    allow_reuse_address = os.name != "nt"

    def __init__(self, config, port):
        self.config = config
        self._summary, self._summary_at = None, 0
        self._lock = threading.Lock()
        with closing(store.connect(config.db_path)):
            pass  # make sure every table exists before the first page view
        super().__init__(("127.0.0.1", port), Handler)

    def open_db(self):
        db = sqlite3.connect(self.config.db_path, timeout=30)
        db.execute("PRAGMA query_only = ON")
        return db

    def summary(self):
        # A week of data takes a moment to add up, so the answer is shared for a minute.
        with self._lock:
            if self._summary is None or time.monotonic() - self._summary_at > SUMMARY_SECONDS:
                with closing(self.open_db()) as db:
                    self._summary = summary(db, self.config)
                self._summary_at = time.monotonic()
            return self._summary


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlparse(self.path).path
        if path in FILES:
            name, kind = FILES[path]
            return self._send(200, kind, (WEB / name).read_bytes())
        if path == "/api/summary":
            return self._json(self.server.summary)
        if path == "/api/live":
            return self._json(lambda: self._query(
                lambda db: live.buses(db, self.server.config.route, time.time())))
        if path == "/api/route":
            return self._json(lambda: self._query(live.route_map))
        self._send(404, "text/plain; charset=utf-8", b"Not found")

    def _query(self, work):
        with closing(self.server.open_db()) as db:
            return work(db)

    def _json(self, work):
        try:
            code, body = 200, work()
        except sqlite3.Error as error:
            code, body = 503, {"error": f"The database could not be read: {error}"}
        self._send(code, "application/json", json.dumps(body).encode())

    def _send(self, code, kind, body):
        try:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            pass  # the page was closed or reloaded mid-answer
