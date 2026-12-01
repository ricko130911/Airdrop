"""Stop long-running loops on SIGINT/SIGTERM without risking a deadlock.

A signal handler that takes a lock (Event.set, Thread.start, ...) deadlocks when a
second signal arrives while the first handler still holds that lock: Python runs
the second handler in the same thread, on top of the first. Two quick signals are
common (`timeout` forwarding the SIGTERM that `pkill` also sent, a double Ctrl+C,
systemd stopping a unit). These handlers only raise KeyboardInterrupt; the caller
does its cleanup in ordinary code after the `with` block.
"""

from __future__ import annotations

import signal
from contextlib import contextmanager


def _raise(signum, frame):
    raise KeyboardInterrupt


@contextmanager
def stop_on_signals():
    previous = {sig: signal.signal(sig, _raise) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    except KeyboardInterrupt:
        pass
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
