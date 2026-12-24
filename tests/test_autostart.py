"""Starting with Windows, and never recording twice at once."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from brumpulse import __main__ as cli
from brumpulse import autostart, lock
from brumpulse.api import Client

from fakes import APP_ID, APP_KEY


@pytest.fixture
def project(server, tmp_path, monkeypatch):
    """A folder with working settings, and a stand-in for the Windows Startup folder."""
    for name in ("TFWM_APP_ID", "TFWM_APP_KEY", "ROUTE", "POLL_SECONDS", "LOCATION_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    folder = tmp_path / "Bus 100% project"
    folder.mkdir()
    (folder / ".env").write_text(f"TFWM_APP_ID={APP_ID}\nTFWM_APP_KEY={APP_KEY}\nAGENCY_ID=NX\n"
                                 f"TFWM_BASE_URL={server.url}\n")
    monkeypatch.chdir(folder)
    startup = tmp_path / "Startup"
    startup.mkdir()
    monkeypatch.setattr(autostart, "startup_folder", lambda: startup)
    return folder


def test_autostart_can_be_turned_on_and_off(project, capsys):
    assert cli.main(["autostart"]) == 0
    assert "is off" in capsys.readouterr().out
    assert cli.main(["autostart", "on"]) == 0
    assert cli.main(["autostart"]) == 0
    assert "is on" in capsys.readouterr().out
    assert cli.main(["autostart", "off"]) == 0
    assert cli.main(["autostart", "off"]) == 0               # twice does no harm
    assert list(autostart.startup_folder().iterdir()) == []


def test_the_startup_file_runs_collect_in_this_folder_without_the_key(project):
    cli.main(["autostart", "on"])
    text = autostart.script_path().read_text(encoding="utf-8")
    assert f'cd /d "{str(project).replace("%", "%%")}"' in text  # % is special to Windows
    assert f'"{sys.executable}" -m brumpulse collect' in text
    assert APP_KEY not in text


def test_autostart_is_refused_without_a_key(project, capsys):
    (project / ".env").unlink()
    assert cli.main(["autostart", "on"]) == 1
    assert "TFWM_APP_ID" in capsys.readouterr().err
    assert not autostart.script_path().exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has a Startup folder")
def test_autostart_explains_itself_on_other_systems(monkeypatch, capsys):
    assert cli.main(["autostart", "on"]) == 1
    assert "only works on Windows" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "win32", reason="runs the real startup file")
def test_the_startup_file_works_on_windows(project):
    cli.main(["autostart", "on"])
    script = autostart.script_path()
    text = script.read_text(encoding="utf-8")
    script.write_text(text.replace("brumpulse collect", "brumpulse status"), encoding="utf-8",
                      newline="\r\n")
    done = subprocess.run(["cmd", "/c", str(script)], input="\n", capture_output=True,
                          text=True, timeout=60, env=with_package())
    assert "Nothing collected for route 50 yet" in done.stdout, done.stderr


def with_package():
    return {**os.environ, "PYTHONPATH": str(Path(autostart.__file__).parent.parent)}


HOLD = """
import sys
from pathlib import Path
from brumpulse import lock
with lock.only_one(Path(sys.argv[1])):
    print("held", flush=True)
    sys.stdin.read()
"""


def test_a_second_recording_is_refused_until_the_first_ends(project, capsys, monkeypatch):
    monkeypatch.setattr(Client, "trip_updates", lambda _: pytest.fail("it recorded twice"))
    other = subprocess.Popen([sys.executable, "-c", HOLD, str(project / "data")],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=with_package())
    try:
        assert other.stdout.readline().strip() == b"held"
        assert cli.main(["collect"]) == 1
        assert "already recording" in capsys.readouterr().err
    finally:
        other.kill()                                         # a crash must not leave it locked
        other.communicate()
    with lock.only_one(project / "data"):
        pass
