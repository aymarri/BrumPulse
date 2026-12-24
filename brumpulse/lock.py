"""Make sure only one recording runs at a time: two would double the requests to TfWM."""
import sys
from contextlib import contextmanager


class AlreadyRunning(Exception):
    pass


def _take(file):
    # The system lets go by itself when the program ends, even after a crash.
    if sys.platform == "win32":
        import msvcrt
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def only_one(folder):
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / "collect.lock", "a") as file:
        try:
            _take(file)
        except OSError:
            raise AlreadyRunning("BrumPulse is already recording in another window. "
                                 "That one carries on.") from None
        yield
