"""Stop Windows going to sleep by itself while collecting. Does nothing elsewhere."""
import sys
from contextlib import contextmanager

ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001


def _set_state(flags):
    import ctypes
    # Returns 0 on failure, otherwise the previous state.
    return ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags)) != 0


@contextmanager
def keep_awake():
    """Yields whether it worked. The screen may still turn off, and closing a laptop's
    lid or choosing Sleep still puts the computer to sleep."""
    if sys.platform != "win32":
        yield False
        return
    working = _set_state(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
    try:
        yield working
    finally:
        _set_state(ES_CONTINUOUS)
