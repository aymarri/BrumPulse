"""TfWM requests. Error messages never contain the URL, because it holds the key."""
import zipfile

import requests
from google.protobuf.message import DecodeError
from google.transit import gtfs_realtime_pb2


class ApiError(Exception):
    pass


class AuthError(ApiError):
    pass


class Client:
    def __init__(self, config):
        self._config = config
        self._session = requests.Session()
        self._session.headers["Accept"] = "*/*"

    def _get(self, path, timeout, stream=False):
        try:
            response = self._session.get(
                self._config.base_url + path,
                params={"app_id": self._config.app_id, "app_key": self._config.app_key},
                timeout=timeout,
                stream=stream,
            )
        except requests.RequestException as error:
            # "from None" matters: the original message includes the full URL.
            raise ApiError(f"could not reach TfWM ({type(error).__name__})") from None
        if response.status_code in (401, 403):
            response.close()
            raise AuthError(f"TfWM refused the app ID or key (HTTP {response.status_code})")
        if response.status_code != 200:
            response.close()
            raise ApiError(f"TfWM answered HTTP {response.status_code}")
        return response

    def trip_updates(self):
        """Predicted times at stops: (FeedMessage, size in bytes) for the whole network."""
        return self._feed("/gtfs/trip_updates")

    def vehicle_positions(self):
        """Where every bus is: (FeedMessage, size in bytes) for the whole network."""
        return self._feed("/gtfs/vehicle_positions")

    def _feed(self, path):
        content = self._get(path, timeout=(10, 30)).content
        feed = gtfs_realtime_pb2.FeedMessage()
        try:
            feed.ParseFromString(content)
        except DecodeError:
            raise ApiError("TfWM's reply was not a live bus feed") from None
        if not feed.IsInitialized():
            raise ApiError("TfWM's reply was empty or incomplete")
        return feed, len(content)

    def download_timetable(self, target):
        """Download the timetable zip; an existing copy is replaced only on success."""
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_suffix(".part")
        try:
            with self._get("/gtfs/tfwm_gtfs.zip", timeout=(10, 120), stream=True) as response:
                with open(partial, "wb") as out:
                    for chunk in response.iter_content(1 << 20):
                        out.write(chunk)
            if not zipfile.is_zipfile(partial):
                raise ApiError("TfWM's timetable download was not a zip file")
            partial.replace(target)
        except requests.RequestException as error:
            raise ApiError(
                f"the timetable download was cut off ({type(error).__name__})") from None
        finally:
            partial.unlink(missing_ok=True)
