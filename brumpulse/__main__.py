import argparse
import sys
import time
from contextlib import closing
from pathlib import Path

from . import analysis, collector, config, store, timetable
from .api import ApiError, Client


def main(argv=None):
    parser = argparse.ArgumentParser(prog="brumpulse", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    routes = commands.add_parser("routes", help="check the key and list a route's operators")
    routes.add_argument("number")
    commands.add_parser("collect", help="record live data until stopped")
    commands.add_parser("status", help="show what has been collected")
    chart = commands.add_parser("chart", help="draw delays by hour")
    chart.add_argument("--out", type=Path, default=Path("data/delays.png"))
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

        with closing(store.connect(settings.db_path)) as db:
            if args.command == "collect":
                collector.run(db, Client(settings), settings,
                              log=lambda text: print(text, flush=True))
            elif args.command == "status":
                print(analysis.status(db, settings, time.time()))
            elif args.command == "chart":
                hours = analysis.chart(db, settings.route, args.out)
                print("Hour  Visits  Typical delay  On time")
                for h in hours:
                    print(f"{h['hour']:02d}    {h['n']:6d}  {h['median'] / 60:9.1f} min"
                          f"  {h['on_time']:6.0%}")
                print(f"Chart saved to {args.out.resolve()}")
    except KeyboardInterrupt:
        print("\nStopped. Everything collected so far is saved.")
    except (config.ConfigError, ApiError, timetable.TimetableError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
