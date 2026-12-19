"""Small file helpers for long-running processes: atomic JSON, CSV rows that
survive a crash, a single-instance lock and a rotating log in WIB time."""
from __future__ import annotations

import csv
import fcntl
import json
import math
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

WIB = timezone(timedelta(hours=7), "WIB")


class AlreadyRunning(RuntimeError):
    """Another process holds the lock; the message is meant for the user."""


def _plain(x):
    """JSON-safe copy: NaN and infinity become None."""
    if isinstance(x, float):
        return x if math.isfinite(x) else None
    if isinstance(x, (list, tuple)):
        return [_plain(v) for v in x]
    if isinstance(x, dict):
        return {k: _plain(v) for k, v in x.items()}
    return x


def write_json(path: Path, data, sync: bool = True) -> None:
    """Write JSON atomically: readers see the old file or the new one, never half."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(_plain(data), fh, ensure_ascii=False)
        if sync:
            fh.flush()
            os.fsync(fh.fileno())
    os.replace(tmp, path)


def read_json(path: Path) -> dict | None:
    """The file's JSON object, or None when it is missing or unreadable."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def append_row(path: Path, columns: list[str], row: dict) -> None:
    """Append one CSV row (header first in a new file) and flush it to disk."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    with open(path, "a+", newline="", encoding="utf-8") as fh:
        if not new:  # a crash in the middle of a row must not glue the next row to it
            fh.seek(fh.seek(0, os.SEEK_END) - 1)
            if fh.read(1) != "\n":
                fh.write("\n")
        writer = csv.DictWriter(fh, fieldnames=columns, extrasaction="ignore")
        if new:
            writer.writeheader()
        writer.writerow({k: "" if row.get(k) is None else row.get(k) for k in columns})
        fh.flush()
        os.fsync(fh.fileno())


class RunLock:
    """Only one process at a time may own a folder."""

    def __init__(self, path: Path, message: str):
        self.path, self.message, self.fh = Path(path), message, None

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a+")
        try:
            fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.fh.close()
            raise AlreadyRunning(self.message) from None
        return self

    def __exit__(self, *exc) -> None:
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


class Log:
    """Append-only log with WIB timestamps, rotated at ``max_bytes`` (one old copy)."""

    def __init__(self, path: Path, echo: Callable[[str], None] | None = None, max_bytes: int = 1_000_000):
        self.path, self.echo, self.max_bytes = Path(path), echo, max_bytes

    def __call__(self, message: str) -> None:
        stamp = datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > self.max_bytes:
                os.replace(self.path, self.path.with_name(self.path.name + ".1"))
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(f"{stamp} {message}\n")
        except OSError:
            pass  # a full disk must not stop the process; its state file says what happens
        if self.echo:
            self.echo(message)


def tail(path: Path, n: int = 20) -> list[str]:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 16_384))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    return [line for line in lines if line.strip()][-n:]


def pid_matches(pid, *words: str) -> bool:
    """True when ``pid`` runs and its command line holds every one of ``words``."""
    try:
        pid = int(pid)
        os.kill(pid, 0)
    except (TypeError, ValueError, ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True
    args = process_args(pid)
    if args is None:
        return False
    return not args or all(word.encode() in args for word in words)


def process_args(pid: int, settle: float = 1.0) -> list[bytes] | None:
    """Arguments of process ``pid``: None when it is gone or a zombie, [] when
    they cannot be read. Right after a start Linux shows no arguments for a
    moment while the new program loads (long enough to notice on a 1-CPU VPS),
    so an empty list is read again for up to ``settle`` seconds."""
    proc = Path(f"/proc/{pid}")
    deadline = time.monotonic() + settle
    while True:
        try:
            state = (proc / "stat").read_text().rsplit(")", 1)[1].split()[0]
            raw = (proc / "cmdline").read_bytes()
        except FileNotFoundError:
            return None if Path("/proc/self").exists() else []
        except (OSError, IndexError):
            return []
        if state in ("Z", "X"):
            return None
        if raw or time.monotonic() >= deadline:
            return raw.split(b"\0")  # still empty: a kernel thread, so not ours
        time.sleep(0.02)
