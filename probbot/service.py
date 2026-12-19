"""Keep a probbot engine running 24 hours a day.

As root on a VPS with systemd it becomes a service (it starts again after a
crash or a reboot). Elsewhere (Termux, a container, a normal user) it falls back
to a detached background process, which a reboot ends.
"""
from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .files import pid_matches

REPO = Path(__file__).resolve().parents[1]
UNIT_DIR = Path("/etc/systemd/system")


@dataclass(frozen=True)
class Service:
    name: str  # unit name without .service, e.g. probbot-polybid
    args: tuple[str, ...]  # after `python -m probbot`
    description: str
    folder: str  # under the base folder, holds the pid and log files
    words: tuple[str, ...]  # command-line words that identify the process

    @property
    def unit(self) -> str:
        return f"{self.name}.service"


POLYBID = Service("probbot-polybid", ("polybid", "jalan"),
                  "probbot Polybid 99c paper trading (uang virtual, hanya membaca)", "polybid",
                  ("probbot", "polybid", "jalan"))
KEJAR = Service("probbot-kejar", ("kejar", "jalan"),
                "probbot Kejar-Balik paper trading + dashboard web (uang virtual, hanya membaca)", "kejar",
                ("probbot", "kejar", "jalan"))


def systemd_available() -> bool:
    return shutil.which("systemctl") is not None and Path("/run/systemd/system").is_dir()


def use_systemd() -> bool:
    return systemd_available() and os.geteuid() == 0


def _escape(value: str) -> str:
    return str(value).replace("%", "%%")


def unit_text(svc: Service, base: Path, python: str = sys.executable, repo: Path = REPO) -> str:
    exec_args = " ".join([f'"{_escape(python)}"', "-m", "probbot", *svc.args])
    return "\n".join([
        "[Unit]",
        f"Description={svc.description}",
        "After=network-online.target",
        "Wants=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        f"WorkingDirectory={_escape(repo)}",
        f'Environment="PROBBOT_HOME={_escape(base)}"',
        'Environment="PYTHONUNBUFFERED=1"',
        f"ExecStart={exec_args}",
        "Restart=always",
        "RestartSec=10",
        "Nice=5",
        "MemoryMax=350M",
        "NoNewPrivileges=yes",
        "PrivateTmp=yes",
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "",
    ])


def _systemctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", *args], capture_output=True, text=True)


def _pid_file(svc: Service, base: Path) -> Path:
    return Path(base) / svc.folder / "proses.pid"


def _fallback_pid(svc: Service, base: Path) -> int | None:
    try:
        pid = int(_pid_file(svc, base).read_text().strip())
    except (OSError, ValueError):
        return None
    return pid if pid_matches(pid, *svc.words) else None


def installed(svc: Service) -> bool:
    return (UNIT_DIR / svc.unit).exists()


def active(svc: Service, base: Path) -> bool:
    if use_systemd() and installed(svc):
        return _systemctl("is-active", "--quiet", svc.unit).returncode == 0
    return _fallback_pid(svc, base) is not None


def start(svc: Service, base: Path) -> str:
    """Start (or restart, to pick up new code) the engine. Returns what was done."""
    if use_systemd():
        path = UNIT_DIR / svc.unit
        text = unit_text(svc, base)
        if not path.exists() or path.read_text() != text:
            path.write_text(text)
            _check(_systemctl("daemon-reload"))
        _check(_systemctl("enable", svc.unit))
        _check(_systemctl("restart", svc.unit))
        return "systemd"
    pid = _fallback_pid(svc, base)
    if pid is not None:
        return f"sudah jalan (PID {pid})"
    folder = Path(base) / svc.folder
    folder.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PROBBOT_HOME": str(base)}
    with open(folder / "layanan.log", "ab") as log:
        proc = subprocess.Popen([sys.executable, "-m", "probbot", *svc.args], cwd=REPO, stdout=log,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, env=env)
    _pid_file(svc, base).write_text(str(proc.pid))
    return f"latar belakang (PID {proc.pid}); mati kalau VPS reboot"


def stop(svc: Service, base: Path, wait: float = 15.0) -> bool:
    """Stop the engine and keep it from starting again at boot. True if one ran."""
    stopped = False
    if systemd_available() and installed(svc) and os.geteuid() == 0:
        stopped = _systemctl("is-active", "--quiet", svc.unit).returncode == 0
        _systemctl("disable", "--now", svc.unit)
        (UNIT_DIR / svc.unit).unlink(missing_ok=True)
        _systemctl("daemon-reload")
    pid = _fallback_pid(svc, base)
    if pid is not None:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        deadline = time.time() + wait
        while time.time() < deadline and pid_matches(pid, *svc.words):
            time.sleep(0.2)
        stopped = True
    _pid_file(svc, base).unlink(missing_ok=True)
    return stopped


def restart_if_active(svc: Service, base: Path) -> bool:
    """After an update: run the new code if the engine was running."""
    if not active(svc, base):
        return False
    if use_systemd() and installed(svc):
        _check(_systemctl("restart", svc.unit))
        return True
    stop(svc, base)
    start(svc, base)
    return True


def _check(result: subprocess.CompletedProcess) -> None:
    if result.returncode != 0:
        raise RuntimeError(f"systemctl gagal: {(result.stderr or result.stdout).strip()}")
