import json
import subprocess
import sys
import time

import pytest
from rich.console import Console

from probbot import app, runner, ui
from probbot.__main__ import main
from probbot.backtest import BacktestConfig, run_backtest
from probbot.models import RecalibrationModel
from probbot.report import brief, format_report, load_result, save_outputs
from probbot.synthetic import make_synthetic


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setenv("PROBBOT_HOME", str(tmp_path))
    return tmp_path


def narrow_console(width=46):
    return Console(width=width, record=True, color_system=None, highlight=False, emoji=False)


# --- status file and pipeline ----------------------------------------------------

def test_status_file_lifecycle(tmp_path):
    status = runner.StatusFile(tmp_path / "status.json", min_interval=0)
    status.begin(runner.PIPELINE_STEPS, pid=1)
    status.step("markets", total=10)
    status.progress(4, 10)
    status.step("prices", total=5)
    data = json.loads((tmp_path / "status.json").read_text())
    assert data["state"] == "berjalan" and data["step"] == "prices"
    assert [s["state"] for s in data["steps"]] == ["selesai", "berjalan", "menunggu", "menunggu"]
    status.fail("Boom")
    data = json.loads((tmp_path / "status.json").read_text())
    assert data["state"] == "gagal" and data["error"] == "Boom"
    assert data["steps"][1]["state"] == "gagal"


def test_synthetic_pipeline_saves_results(base):
    runs = runner.run_pipeline(base, "2025-01-01", "2025-12-31", horizons=(24.0,), models=("recalib", "market"),
                               synthetic=True, log=lambda *_: None)
    assert [r["name"] for r in runs] == ["sintetis_recalib_24h", "sintetis_market_24h"]
    status = runner.read_status(base)
    assert status["state"] == "selesai" and len(status["runs"]) == 2
    assert all(s["state"] == "selesai" for s in status["steps"])
    summary, equity = load_result(base / "results" / "sintetis_recalib_24h")
    assert summary["horizon_hours"] == 24.0 and equity is not None
    assert "DATA SINTETIS" in (base / "results" / "sintetis_recalib_24h" / "laporan.txt").read_text()


def test_background_run_survives_and_finishes(base):
    pid, log_path = runner.start_background(base, ["--synthetic", "--horizons", "24", "--models", "recalib"])
    assert pid > 0
    deadline = time.time() + 60
    while runner.running_pid(base) is not None and time.time() < deadline:
        time.sleep(0.2)
    status = runner.read_status(base)
    assert status["state"] == "selesai", log_path.read_text()
    assert (base / "results" / "sintetis_recalib_24h" / "ringkasan.json").exists()
    assert "Selesai." in log_path.read_text()


def test_start_refuses_second_run_and_stop_kills(base):
    # A stand-in process whose command line mentions probbot, like the real pipeline.
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "probbot"],
                            start_new_session=True)
    try:
        runner.logs_dir(base).mkdir(parents=True)
        runner.pid_path(base).write_text(str(proc.pid))
        assert runner.running_pid(base) == proc.pid
        with pytest.raises(RuntimeError):
            runner.start_background(base, ["--synthetic"])
        assert runner.stop_background(base)
        proc.wait(timeout=10)
        assert runner.running_pid(base) is None
    finally:
        if proc.poll() is None:
            proc.kill()


def test_running_pid_ignores_dead_or_foreign_processes(base):
    runner.logs_dir(base).mkdir(parents=True)
    runner.pid_path(base).write_text("999999")
    assert runner.running_pid(base) is None
    proc = subprocess.Popen(["sleep", "30"])
    try:
        runner.pid_path(base).write_text(str(proc.pid))
        assert runner.running_pid(base) is None  # alive, but not a probbot process
    finally:
        proc.kill()


# --- saved results ----------------------------------------------------------------

def test_saved_result_round_trip(tmp_path):
    result = run_backtest(make_synthetic(n=3000, bias=0.7, seed=9), RecalibrationModel(), BacktestConfig(n_boot=100))
    save_outputs(result, format_report(result.summary), tmp_path / "r")
    summary, equity = load_result(tmp_path / "r")
    assert format_report(summary) == format_report(result.summary)
    assert len(equity) == len(result.equity)


# --- rendering -------------------------------------------------------------------

def test_report_and_cards_fit_a_phone_screen():
    result = run_backtest(make_synthetic(n=3000, bias=0.7, seed=10), RecalibrationModel(), BacktestConfig(n_boot=100))
    console = narrow_console()
    console.print(ui.banner())
    console.print(ui.render_menu())
    console.print(ui.render_report(result.summary, result.equity, width=46))
    console.print(ui.render_card("A", result.summary))
    text = console.export_text()
    assert "Brier" in text and "VERDICT" in text and "Kalibrasi" in text
    assert any(ch in text for ch in ui.SPARKS)
    assert max(len(line) for line in text.splitlines()) <= 46


def test_results_and_calibration_readable_at_40_columns():
    result = run_backtest(make_synthetic(n=3000, bias=0.7, seed=10), RecalibrationModel(), BacktestConfig(n_boot=100))
    runs = [brief("sintetis_recalib_168h", result.summary),
            {"name": "binned_24h", "n_trades": 0, "verdict": "BELUM TERBUKTI"}]
    console = narrow_console(40)
    console.print(ui.render_results(runs))
    console.print(ui.render_report(result.summary, result.equity, width=40))
    text = console.export_text()
    assert "sintetis_recalib_168h" in text and "binned_24h" in text  # names are never cut
    assert "Nyata" in text and "Nya…" not in text  # all calibration columns visible
    assert max(len(line) for line in text.splitlines()) <= 40


def test_dashboard_states_render():
    now = time.time()
    steps = [{"key": k, "label": label, "state": "menunggu"} for k, label in runner.PIPELINE_STEPS]
    running = {"state": "berjalan", "started_at": now - 60, "step_started_at": now - 30,
               "steps": [dict(steps[0], state="selesai"), dict(steps[1], state="berjalan"), *steps[2:]],
               "progress": {"done": 10, "total": 40}}
    for status, alive, expected in (
        (None, False, "Belum pernah dijalankan"),
        (running, True, "BERJALAN"),
        (running, False, "TERHENTI"),
        (dict(running, state="gagal", error="HTTPError: 403"), False, "403"),
        (dict(running, state="selesai", runs=[{"name": "recalib_24h", "n_trades": 0, "verdict": "BELUM TERBUKTI"}]),
         False, "recalib_24h"),
    ):
        console = narrow_console()
        console.print(ui.render_dashboard(status, alive, ["baris log"], now=now, width=46))
        assert expected in console.export_text()


def test_sparkline_and_duration():
    assert ui.sparkline([1, 2, 3]) == "▁▅█"
    assert len(ui.sparkline(range(100), width=20)) == 20
    assert ui.sparkline([5, 5, 5]) == "▄▄▄"
    assert ui.durasi(65) == "1:05" and ui.durasi(3725) == "1:02:05"


# --- CLI and menu --------------------------------------------------------------------

def test_cli_status_hasil_and_demo(base, capsys):
    assert main(["status"]) == 0
    assert "Belum pernah dijalankan" in capsys.readouterr().out
    assert main(["hasil"]) == 0
    assert "Belum ada hasil" in capsys.readouterr().out

    runner.run_pipeline(base, "2025-01-01", "2025-12-31", horizons=(24.0,), models=("recalib",),
                        synthetic=True, log=lambda *_: None)
    assert main(["hasil"]) == 0
    assert "sintetis_recalib_24h" in capsys.readouterr().out
    assert main(["hasil", "sintetis_recalib_24h"]) == 0
    assert "VERDICT" in capsys.readouterr().out

    assert main(["demo", "--n", "2000"]) == 0
    assert "SINTETIS" in capsys.readouterr().out


def test_cli_jalan_rejects_bad_dates(base, capsys):
    assert main(["jalan", "--since", "2025-13-01"]) == 1
    assert "Tanggal tidak valid" in capsys.readouterr().out


def test_menu_exits_on_zero(base, monkeypatch, capsys):
    answers = iter(["4", "", "0"])  # open results, press Enter, quit
    monkeypatch.setattr("builtins.input", lambda *args, **kwargs: next(answers))
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "Jalankan riset" in out and "Sampai jumpa" in out
