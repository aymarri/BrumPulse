import sys
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parent), str(Path(__file__).parent.parent)]

import pytest

from brumpulse import config, store

from fakes import APP_ID, APP_KEY, FakeTfwm, trips_around_now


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
