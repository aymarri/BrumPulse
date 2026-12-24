"""Start recording when you log in to Windows, with a small file in the Startup folder."""
import os
import sys
from pathlib import Path


class AutostartError(Exception):
    pass


def startup_folder():
    if sys.platform != "win32":
        raise AutostartError("autostart only works on Windows")
    return Path(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu", "Programs", "Startup")


def script_path():
    return startup_folder() / "BrumPulse.cmd"


def is_on():
    return script_path().exists()


def turn_on(project):
    """The file only says where the project is. The key stays in .env."""
    def quoted(path):
        return '"' + str(path).replace("%", "%%") + '"'
    lines = ["@echo off",
             "chcp 65001 >nul",  # the file is UTF-8, in case a folder name has accents
             "title BrumPulse is recording. Close this window to stop.",
             f"cd /d {quoted(project)}",
             f"{quoted(sys.executable)} -m brumpulse collect",
             "pause",  # so that an error can be read
             ""]
    path = script_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8", newline="\r\n")


def turn_off():
    script_path().unlink(missing_ok=True)
