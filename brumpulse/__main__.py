import argparse
import sys
import time
import webbrowser
from contextlib import closing
from pathlib import Path

from . import (analysis, autostart, awake, collector, config, dashboard, lock, store, timetable,
               weather)
from .api import ApiError, Client


def serve_dashboard(settings, port, open_browser):
    try:
        server = dashboard.Server(settings, port)
    except OSError:
        print(f"Error: port {port} is already in use. Is the dashboard already open? "
              f"If not, try: python -m brumpulse dashboard --port {port + 1}", file=sys.stderr)
        return 1
    address = f"http://127.0.0.1:{server.server_port}/"
    print(f"Dashboard: {address}  Only this computer can open it. Press Ctrl+C to stop.",
          flush=True)
    if open_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard closed. The collector is not affected.")
    finally:
        server.server_close()
    return 0


def print_accuracy(rows):
    if not rows:
        print(f"Not enough data yet: at least {analysis.MIN_HOUR_SAMPLE} finished forecasts "
              "are needed. They build up while collect is running.")
        return
    print("Judged against " + (
        "when each bus left the stop, from its locations." if rows[0]["measured"]
        else "TfWM's own last estimate, which makes them look better than they were."))
    print("How far out each was, and how often it was within 2 minutes:")
    print("Minutes ahead  Forecasts  TfWM forecast    Timetable alone")
    for r in rows:
        print(f"{r['horizon']:13d}  {r['n']:9d}"
              f"  {r['error'] / 60:4.1f} min, {r['within']:4.0%}"
              f"  {r['timetable_error'] / 60:4.1f} min, {r['timetable_within']:4.0%}")


def set_autostart(switch):
    on = autostart.is_on()  # first, because it says if this is not Windows
    if switch == "on":
        config.load()  # explains now, not at the next login, if the key is missing
        autostart.turn_on(Path.cwd())
        print("Recording will start each time you log in, in its own window.\n"
              "Windows will not go to sleep by itself while it runs. Close the window to stop.")
    elif switch == "off":
        autostart.turn_off()
        print("Recording will no longer start when you log in. "
              "If it is running now, it carries on until you stop it.")
    else:
        print(f"Autostart is {'on' if on else 'off'}. "
              "Change it with: python -m brumpulse autostart on, or off")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="brumpulse", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    routes = commands.add_parser("routes", help="check the key and list a route's operators")
    routes.add_argument("number")
    commands.add_parser("collect", help="record live data until stopped")
    commands.add_parser("status", help="show what has been collected")
    chart = commands.add_parser("chart", help="draw delays by hour")
    chart.add_argument("--out", type=Path, default=Path("data/delays.png"))
    commands.add_parser("accuracy", help="compare TfWM's forecasts with what happened")
    commands.add_parser("weather", help="fetch the weather for the days collected")
    page = commands.add_parser("dashboard", help="open the live map and charts")
    page.add_argument("--port", type=int, default=8050)
    page.add_argument("--no-browser", action="store_true", help="do not open a browser")
    login = commands.add_parser("autostart", help="record whenever you log in to Windows")
    login.add_argument("switch", nargs="?", choices=("on", "off"))
    args = parser.parse_args(argv)

    try:
        settings = config.load(need_key=args.command in ("routes", "collect"))
        if args.command == "routes":
            client = Client(settings)
            print("Checking the live feed...")
            feed, size = client.trip_updates()
            print(f"Key works. {len(feed.entity)} live trips ({size / 1e6:.1f} MB).")
            print("Downloading the timetable. This can take a few minutes.")
            client.download_timetable(settings.gtfs_path)
            found = timetable.find_routes(settings.gtfs_path, args.number)
            for r in found:
                print(f"  AGENCY_ID={r['agency_id']}  {r['agency']}  {r['name']}")
            if not found:
                print(f"Route {args.number} is not in the timetable.")
                return 1
            return 0

        if args.command == "autostart":
            set_autostart(args.switch)
            return 0

        if args.command == "dashboard":
            return serve_dashboard(settings, args.port, not args.no_browser)

        with closing(store.connect(settings.db_path)) as db:
            if args.command == "collect":
                with lock.only_one(settings.data_dir), awake.keep_awake() as working:
                    if working:
                        print("Windows will not go to sleep by itself while this runs.")
                    collector.run(db, Client(settings), settings,
                                  log=lambda text: print(text, flush=True))
            elif args.command == "status":
                print(analysis.status(db, settings, time.time()))
            elif args.command == "accuracy":
                print_accuracy(analysis.accuracy(db, settings.route))
            elif args.command == "weather":
                hours = weather.update(db, settings.route, time.time())
                print(f"Saved {hours} hours of weather. Source: Open-Meteo.com")
            elif args.command == "chart":
                hours = analysis.chart(db, settings.route, args.out)
                print("Hour  Visits  Typical delay  On time")
                for h in hours:
                    print(f"{h['hour']:02d}    {h['n']:6d}  {h['median'] / 60:9.1f} min"
                          f"  {h['on_time']:6.0%}")
                print(f"Chart saved to {args.out.resolve()}")
    except KeyboardInterrupt:
        print("\nStopped. Everything collected so far is saved.")
    except (config.ConfigError, ApiError, timetable.TimetableError,
            weather.WeatherError, lock.AlreadyRunning, autostart.AutostartError,
            ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
