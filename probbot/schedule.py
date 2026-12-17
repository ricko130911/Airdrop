"""Daily research run through cron, so the VPS keeps working while the phone is off.

The job only starts ``probbot jalan``, which detaches the pipeline into its own
session and returns; cron never has to wait for it. The entry lives in the
crontab of whoever runs ``probbot jadwal on`` and is tagged so it can be found
and removed again without touching other entries.
"""
from __future__ import annotations

import re
import shlex
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

MARKER = "# probbot-jadwal"
WIB = timezone(timedelta(hours=7), "WIB")
DEFAULT_TIME = "03:00"
_LINE = re.compile(r"^\s*(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+\*\s+")


class ScheduleError(RuntimeError):
    """cron is missing or refused the change; the message says what to do."""


def parse_time(text: str) -> tuple[int, int]:
    match = re.fullmatch(r"\s*(\d{1,2})(?:[:.](\d{2}))?\s*", text or "")
    if not match:
        raise ValueError(f"Jam tidak valid: {text!r}. Pakai format JJ:MM, mis. 03:00")
    hour, minute = int(match.group(1)), int(match.group(2) or 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Jam tidak valid: {text!r}. Pakai format JJ:MM, mis. 03:00")
    return hour, minute


def _server_offset_minutes(now: datetime | None = None) -> int:
    now = now or datetime.now().astimezone()
    return int(now.utcoffset().total_seconds() // 60)


def wib_to_server(hour: int, minute: int, offset_minutes: int | None = None) -> tuple[int, int]:
    """cron reads the server's local clock; convert a WIB (UTC+7) time to it."""
    offset = _server_offset_minutes() if offset_minutes is None else offset_minutes
    return divmod((hour * 60 + minute - 7 * 60 + offset) % (24 * 60), 60)


def server_to_wib(hour: int, minute: int, offset_minutes: int | None = None) -> tuple[int, int]:
    offset = _server_offset_minutes() if offset_minutes is None else offset_minutes
    return divmod((hour * 60 + minute + 7 * 60 - offset) % (24 * 60), 60)


def _crontab(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["crontab", *args], input=stdin, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise ScheduleError("cron belum terpasang. Pasang dulu: apt-get install -y cron") from exc


def read_lines() -> list[str]:
    result = _crontab("-l")
    if result.returncode != 0:  # "no crontab for root" is the normal empty state
        return []
    return result.stdout.splitlines()


def write_lines(lines: list[str]) -> None:
    result = _crontab("-", stdin="\n".join(lines) + "\n" if lines else "")
    if result.returncode != 0:
        raise ScheduleError(f"crontab menolak perubahan: {result.stderr.strip() or result.stdout.strip()}")


def current(lines: list[str] | None = None) -> dict | None:
    """The probbot entry: {"hour", "minute"} in server time plus WIB, or None."""
    for line in read_lines() if lines is None else lines:
        if line.rstrip().endswith(MARKER):
            match = _LINE.match(line)
            if match:
                minute, hour = int(match.group(1)), int(match.group(2))
                wib_hour, wib_minute = server_to_wib(hour, minute)
                return {"hour": hour, "minute": minute, "wib": f"{wib_hour:02d}:{wib_minute:02d}", "line": line}
    return None


def job_line(base: Path, hour: int, minute: int) -> str:
    """The crontab entry. It names the data folder itself (cron starts with an almost empty
    environment) and escapes % because cron turns a bare % into a line break."""
    wrapper = Path(__file__).resolve().parents[1] / "scripts" / "probbot"
    log = base / "logs" / "jadwal.log"
    command = (f"PROBBOT_HOME={shlex.quote(str(base))} {shlex.quote(str(wrapper))} jalan "
               f">> {shlex.quote(str(log))} 2>&1").replace("%", "\\%")
    return f"{minute} {hour} * * * {command} {MARKER}"


def enable(base: Path, at_wib: str = DEFAULT_TIME) -> dict:
    hour, minute = wib_to_server(*parse_time(at_wib))
    (base / "logs").mkdir(parents=True, exist_ok=True)
    lines = [line for line in read_lines() if not line.rstrip().endswith(MARKER)]
    write_lines(lines + [job_line(base, hour, minute)])
    entry = current()
    if entry is None:
        raise ScheduleError("Jadwal tidak tersimpan di crontab.")
    return entry


def disable() -> bool:
    lines = read_lines()
    kept = [line for line in lines if not line.rstrip().endswith(MARKER)]
    if len(kept) == len(lines):
        return False
    write_lines(kept)
    return True


def next_run(entry: dict, now: datetime | None = None) -> datetime:
    """Next start of the daily job, as an aware datetime in WIB."""
    now = (now or datetime.now().astimezone()).astimezone()
    run = now.replace(hour=entry["hour"], minute=entry["minute"], second=0, microsecond=0)
    if run <= now:
        run += timedelta(days=1)
    return run.astimezone(WIB)


def describe(entry: dict | None, now: datetime | None = None) -> str:
    if entry is None:
        return "Riset otomatis harian: mati · nyalakan: probbot jadwal on"
    when = next_run(entry, now)
    return f"Riset otomatis tiap hari {entry['wib']} WIB · berikutnya {when:%d/%m %H:%M} WIB"
