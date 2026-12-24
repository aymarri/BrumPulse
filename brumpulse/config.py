"""Settings, read from environment variables first and then from .env."""
import os
from dataclasses import dataclass, field
from pathlib import Path

MIN_POLL_SECONDS = 15
# Further apart, and a bus could not be timed at a stop after a single failed request.
MAX_LOCATION_SECONDS = 60
MAX_REQUESTS_A_DAY = 9000  # TfWM allows 10,000. This leaves room for the other commands.


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    app_id: str = field(repr=False)
    app_key: str = field(repr=False)
    route: str = "50"
    agency_id: str = ""
    poll_seconds: int = 60  # between requests for predictions
    location_seconds: int = 30
    data_dir: Path = Path("data")
    base_url: str = "http://api.tfwm.org.uk"

    @property
    def db_path(self):
        return self.data_dir / "brumpulse.sqlite3"

    @property
    def gtfs_path(self):
        return self.data_dir / "tfwm_gtfs.zip"


def read_env_file(path):
    values = {}
    if not path.exists():
        return values
    # utf-8-sig: Windows Notepad can put an invisible marker at the start.
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip("\"'")
    return values


def _seconds(values, name, default):
    try:
        seconds = int(values.get(name, "").strip() or default)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number.") from None
    if seconds < MIN_POLL_SECONDS:
        raise ConfigError(f"{name} must be at least {MIN_POLL_SECONDS}.")
    return seconds


def load(root=Path("."), need_key=True):
    values = {**read_env_file(root / ".env"), **os.environ}
    app_id = values.get("TFWM_APP_ID", "").strip()
    app_key = values.get("TFWM_APP_KEY", "").strip()
    if need_key and not (app_id and app_key):
        raise ConfigError(
            "TFWM_APP_ID and TFWM_APP_KEY are missing. Copy .env.example to .env "
            "and fill in both values from the TfWM developer portal."
        )
    poll = _seconds(values, "POLL_SECONDS", Config.poll_seconds)
    locations = _seconds(values, "LOCATION_SECONDS", Config.location_seconds)
    if locations > MAX_LOCATION_SECONDS:
        raise ConfigError(f"LOCATION_SECONDS must be at most {MAX_LOCATION_SECONDS}.")
    if 86400 / poll + 86400 / locations > MAX_REQUESTS_A_DAY:
        raise ConfigError("POLL_SECONDS and LOCATION_SECONDS together would go over TfWM's "
                          "limit of 10,000 requests a day. Raise one of them.")
    return Config(
        app_id=app_id,
        app_key=app_key,
        route=values.get("ROUTE", "").strip() or "50",
        agency_id=values.get("AGENCY_ID", "").strip(),
        poll_seconds=poll,
        location_seconds=locations,
        data_dir=root / (values.get("DATA_DIR", "").strip() or "data"),
        base_url=(values.get("TFWM_BASE_URL", "").strip()
                  or "http://api.tfwm.org.uk").rstrip("/"),
    )
