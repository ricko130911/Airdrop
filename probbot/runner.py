"""Background pipeline: fetch -> snapshots -> backtests, with a status file the
dashboard follows.

The pipeline runs in its own session with output to a log file, so it keeps going
when the SSH connection from the phone drops.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from .files import process_args

PIPELINE_STEPS = (
    ("cek", "Cek API Polymarket"),
    ("markets", "Unduh daftar pasar"),
    ("prices", "Unduh riwayat harga"),
    ("snapshots", "Buat snapshot"),
    ("backtest", "Backtest model"),
)
SYNTHETIC_STEPS = (
    ("snapshots", "Siapkan data sintetis"),
    ("backtest", "Backtest model"),
)


class PipelineStop(RuntimeError):
    """A planned stop whose message is meant for the user as it is."""


def home() -> Path:
    """Repository folder that holds data/, results/ and logs/."""
    return Path(os.environ.get("PROBBOT_HOME") or Path(__file__).resolve().parents[1])


def logs_dir(base: Path) -> Path:
    return base / "logs"


def status_path(base: Path) -> Path:
    return logs_dir(base) / "status.json"


def pid_path(base: Path) -> Path:
    return logs_dir(base) / "pipeline.pid"


class StatusFile:
    """JSON file rewritten atomically as the pipeline moves along."""

    def __init__(self, path: Path, min_interval: float = 0.5):
        self.path, self.min_interval = path, min_interval
        self.data: dict = {}
        self._last_write = 0.0

    def write(self, force: bool = False, **fields) -> None:
        self.data.update(fields)
        now = time.time()
        if not force and now - self._last_write < self.min_interval:
            return
        self.data["updated_at"] = now
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
        self._last_write = now

    def begin(self, steps, **meta) -> None:
        self.data = {}
        self.write(force=True, state="berjalan", started_at=time.time(), finished_at=None,
                   steps=[{"key": key, "label": label, "state": "menunggu"} for key, label in steps],
                   step=None, progress=None, runs=[], error=None, **meta)

    def _close_running(self, new_state: str) -> None:
        for step in self.data.get("steps", []):
            if step["state"] == "berjalan":
                step["state"] = new_state

    def step(self, key: str, total: int | None = None) -> None:
        self._close_running("selesai")
        for step in self.data["steps"]:
            if step["key"] == key:
                step["state"] = "berjalan"
        self.write(force=True, step=key, step_started_at=time.time(), progress={"done": 0, "total": total})

    def progress(self, done: int, total: int | None = None) -> None:
        self.write(progress={"done": done, "total": total})

    def finish(self, runs: list[dict]) -> None:
        self._close_running("selesai")
        self.write(force=True, state="selesai", finished_at=time.time(), runs=runs, progress=None)

    def fail(self, error: str) -> None:
        self._close_running("gagal")
        self.write(force=True, state="gagal", finished_at=time.time(), error=error)


def read_status(base: Path) -> dict | None:
    try:
        return json.loads(status_path(base).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    args = process_args(pid)
    if args is None:
        return False
    return not args or any(b"probbot" in arg for arg in args)  # guard against a recycled PID


def running_pid(base: Path) -> int | None:
    try:
        pid = int(pid_path(base).read_text().strip())
    except (FileNotFoundError, ValueError):
        return None
    return pid if pid_alive(pid) else None


def start_background(base: Path, pipeline_args: list[str]) -> tuple[int, Path]:
    """Launch `python -m probbot pipeline ...` detached; returns (pid, log file)."""
    pid = running_pid(base)
    if pid is not None:
        raise RuntimeError(f"Masih ada proses berjalan (PID {pid}).")
    logs = logs_dir(base)
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / f"run-{datetime.now():%Y%m%d-%H%M%S}.log"
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PROBBOT_HOME": str(base)}
    with open(log_path, "ab") as log_fh:
        proc = subprocess.Popen(
            [sys.executable, "-m", "probbot", "pipeline", "--log-path", str(log_path), *pipeline_args],
            cwd=Path(__file__).resolve().parents[1], stdout=log_fh, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True, env=env,
        )
    pid_path(base).write_text(str(proc.pid))
    return proc.pid, log_path


def stop_background(base: Path) -> bool:
    pid = running_pid(base)
    if pid is None:
        return False
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        return False
    data = read_status(base)
    if data and data.get("state") == "berjalan":
        status = StatusFile(status_path(base))
        status.data = data
        status._close_running("gagal")
        status.write(force=True, state="dihentikan", finished_at=time.time())
    return True


def run_pipeline(base: Path, since: str, until: str, horizons=(24.0, 72.0), models=("recalib", "binned"),
                 max_markets: int = 3000, min_volume: float = 10_000, fees: str | Path | None = None,
                 synthetic: bool = False, log_path: str | None = None,
                 log: Callable[[str], None] = print) -> list[dict]:
    """Run every step in this process, keeping the status file up to date."""
    import pandas as pd

    from .backtest import BacktestConfig, run_backtest
    from .data import ID_DTYPES, build_snapshots
    from .fees import FeeSchedule
    from .models import make_model
    from .polymarket import run_fetch
    from .report import brief, format_report, save_outputs
    from .synthetic import make_synthetic

    status = StatusFile(status_path(base))
    status.begin(SYNTHETIC_STEPS if synthetic else PIPELINE_STEPS, pid=os.getpid(), log_path=log_path,
                 args={"since": since, "until": until, "horizons": list(horizons), "models": list(models),
                       "max_markets": max_markets, "synthetic": synthetic})
    try:
        fee_file = Path(fees) if fees else base / "fees.json"
        schedule = FeeSchedule.from_json(fee_file) if fee_file.exists() else FeeSchedule()
        log(f"Fee: jadwal resmi tiap pasar bila ada; cadangan rate {schedule.default:g}, "
            f"eksponen {schedule.exponent:g}, kategori {schedule.categories}")
        cfg = BacktestConfig(fees=schedule)
        data_dir = base / "data"
        snapshots: dict[float, pd.DataFrame] = {}

        if synthetic:
            status.step("snapshots", total=len(horizons))
            for i, h in enumerate(horizons, 1):
                snapshots[h] = make_synthetic(n=4000, seed=int(h), horizon_hours=h).assign(horizon_hours=h)
                status.progress(i, len(horizons))
        else:
            from .check import first_problem, ready, run_checks

            status.step("cek")
            log("Cek API Polymarket (parameter sama dengan riset)...")
            checks = run_checks(since=since, until=until, min_volume=min_volume, horizons=tuple(horizons),
                                on_check=lambda c: log(f"  [{c.state}] {c.name}: {c.detail}"))
            if not ready(checks):
                raise PipelineStop(f"Cek API gagal: {first_problem(checks)}. "
                                   "Riset tidak dimulai; detail: probbot cek")
            status.step("markets", total=max_markets)

            def on_progress(phase: str, done: int, total: int | None) -> None:
                if phase == "prices" and status.data.get("step") != "prices":
                    status.step("prices", total=total)
                status.progress(done, total)

            run_fetch(data_dir, since, until, min_volume=min_volume, max_markets=max_markets,
                      log=log, progress=on_progress)
            status.step("snapshots", total=len(horizons))
            markets = pd.read_csv(data_dir / "markets.csv", dtype=ID_DTYPES)
            prices = pd.read_csv(data_dir / "prices.csv", dtype=ID_DTYPES)
            for i, h in enumerate(horizons, 1):
                snaps, skips = build_snapshots(markets, prices, h)
                snaps.to_csv(data_dir / f"snapshots_{h:g}h.csv", index=False)
                log(f"Snapshot {h:g} jam: {len(snaps)} baris, dilewati {dict(skips)}")
                snapshots[h] = snaps
                status.progress(i, len(horizons))

        total = len(models) * len(horizons)
        status.step("backtest", total=total)
        runs: list[dict] = []
        prefix = "sintetis_" if synthetic else ""
        for model_name in models:
            for h in horizons:
                name = f"{prefix}{model_name.replace(':', '-')}_{h:g}h"
                result = run_backtest(snapshots[h], make_model(model_name), cfg)
                title = "HASIL BACKTEST (DATA SINTETIS)" if synthetic else "HASIL BACKTEST"
                save_outputs(result, format_report(result.summary, title=title), base / "results" / name)
                log(f"Backtest {name}: {result.summary['verdict']} ({result.summary['n_trades']} trade)")
                runs.append(brief(name, result.summary))
                status.progress(len(runs), total)
        status.finish(runs)
        log("Selesai.")
        return runs
    except BaseException as exc:
        status.fail(str(exc) if isinstance(exc, PipelineStop) else f"{type(exc).__name__}: {exc}")
        raise
