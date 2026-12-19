import json
import os
import subprocess
import sys
import time

import pytest
from rich.console import Console

from probbot import app, files, runner, ui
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
    status.step("cek")
    status.step("markets", total=10)
    status.progress(4, 10)
    status.step("prices", total=5)
    data = json.loads((tmp_path / "status.json").read_text())
    assert data["state"] == "berjalan" and data["step"] == "prices"
    assert [s["state"] for s in data["steps"]] == ["selesai", "selesai", "berjalan", "menunggu", "menunggu"]
    status.fail("Boom")
    data = json.loads((tmp_path / "status.json").read_text())
    assert data["state"] == "gagal" and data["error"] == "Boom"
    assert data["steps"][2]["state"] == "gagal"


def test_failed_api_check_stops_pipeline_before_download(base, monkeypatch):
    from probbot import check

    def fake_checks(**kwargs):
        bad = check.Check("Daftar pasar (Gamma)", check.FAIL, "HTTP 403")
        kwargs["on_check"](bad)
        return [bad]

    monkeypatch.setattr(check, "run_checks", fake_checks)
    monkeypatch.setattr("probbot.polymarket.run_fetch",
                        lambda *a, **k: pytest.fail("must not download after a failed check"))
    logs = []
    with pytest.raises(runner.PipelineStop):
        runner.run_pipeline(base, "2025-01-01", "2025-12-31", log=logs.append)
    status = runner.read_status(base)
    assert status["state"] == "gagal"
    assert status["error"].startswith("Cek API gagal: Daftar pasar (Gamma): HTTP 403")
    assert [s["state"] for s in status["steps"]][:2] == ["gagal", "menunggu"]
    assert any("[gagal] Daftar pasar" in line for line in logs)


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


def test_process_args_waits_for_new_program_and_spots_zombies():
    proc = subprocess.Popen(["sleep", "30"])
    try:  # read at once: the new program may still be loading, with no arguments shown yet
        assert files.process_args(proc.pid)[0].endswith(b"sleep")
    finally:
        proc.kill()
        proc.wait()
    zombie = subprocess.Popen([sys.executable, "-c", "pass"])
    stat = f"/proc/{zombie.pid}/stat"
    deadline = time.time() + 10
    while open(stat).read().rsplit(")", 1)[1].split()[0] != "Z" and time.time() < deadline:
        time.sleep(0.02)
    assert files.process_args(zombie.pid) is None  # exited, not yet reaped
    assert not files.pid_matches(zombie.pid, "python")
    zombie.wait()
    assert files.process_args(zombie.pid) is None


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
    answers = iter(["5", "", "0"])  # open results, press Enter, quit
    monkeypatch.setattr("builtins.input", lambda *args, **kwargs: next(answers))
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "Jalankan riset" in out and "Sampai jumpa" in out


def test_check_results_render_on_a_phone():
    from probbot.check import FAIL, PASS, WARN, Check

    checks = [Check("Daftar pasar (Gamma)", PASS, "40 pasar lewat /markets/keyset v1+v2 (cara resmi SDK)"),
              Check("Jadwal fee per pasar", WARN, "40 pasar terbaru: resmi 0, nonaktif 3, tanpa info 37; "
                                                   "semua pakai fee cadangan (konservatif)", critical=False),
              Check("Token YES cocok dengan hasil", FAIL, "1/8 cocok; harga terbalik: token YES kemungkinan tertukar")]
    console = narrow_console(40)
    for c in checks:
        console.print(ui.render_check(c))
    console.print(ui.render_check_verdict(False, "Token YES cocok dengan hasil: 1/8 cocok"))
    console.print(ui.render_check_verdict(True))
    text = console.export_text()
    assert "✓ Daftar pasar" in text and "! Jadwal fee" in text and "✗ Token YES" in text
    assert "BELUM SIAP" in text and "SIAP" in text and "konservatif" in text
    assert max(len(line) for line in text.splitlines()) <= 40


# --- daily schedule (with a stand-in crontab) ------------------------------------------

@pytest.fixture
def fake_crontab(tmp_path, monkeypatch):
    bin_dir, store = tmp_path / "bin", tmp_path / "crontab.txt"
    bin_dir.mkdir()
    script = bin_dir / "crontab"
    script.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = \"-l\" ]; then\n"
        "  if [ -f \"$FAKE_CRONTAB\" ]; then cat \"$FAKE_CRONTAB\"; exit 0; fi\n"
        "  echo \"no crontab for $(id -un)\" >&2; exit 1\n"
        "fi\n"
        "if [ \"$1\" = \"-\" ]; then cat > \"$FAKE_CRONTAB\"; exit 0; fi\n"
        "exit 2\n"
    )
    script.chmod(0o755)
    monkeypatch.setenv("FAKE_CRONTAB", str(store))
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    return store


def test_schedule_time_conversion():
    from probbot import schedule

    assert schedule.parse_time("03:00") == (3, 0) and schedule.parse_time("7") == (7, 0)
    with pytest.raises(ValueError):
        schedule.parse_time("25:00")
    assert schedule.wib_to_server(3, 0, offset_minutes=0) == (20, 0)  # 03:00 WIB = 20:00 UTC
    assert schedule.wib_to_server(3, 30, offset_minutes=60) == (21, 30)  # server on UTC+1
    assert schedule.server_to_wib(20, 0, offset_minutes=0) == (3, 0)


def test_schedule_on_off_keeps_other_entries(base, fake_crontab):
    from probbot import schedule

    fake_crontab.write_text("0 5 * * 1 /usr/bin/true # punya orang lain\n")
    assert schedule.current() is None
    entry = schedule.enable(base, "03:00")
    assert entry["wib"] == "03:00"
    lines = fake_crontab.read_text().splitlines()
    assert lines[0] == "0 5 * * 1 /usr/bin/true # punya orang lain"
    assert lines[1].endswith(schedule.MARKER) and " jalan >> " in lines[1] and "jadwal.log" in lines[1]
    assert len(lines) == 2

    schedule.enable(base, "04:15")  # changing the time replaces, never duplicates
    assert schedule.current()["wib"] == "04:15"
    assert sum(line.endswith(schedule.MARKER) for line in fake_crontab.read_text().splitlines()) == 1

    assert schedule.disable() is True and schedule.current() is None
    assert fake_crontab.read_text().splitlines() == ["0 5 * * 1 /usr/bin/true # punya orang lain"]
    assert schedule.disable() is False


def test_schedule_line_names_its_data_folder_and_escapes_percent(tmp_path):
    import shlex

    from probbot import schedule

    base = tmp_path / "data 50%"
    line = schedule.job_line(base, 20, 0)
    assert line.startswith("0 20 * * * PROBBOT_HOME=") and line.endswith(schedule.MARKER)
    assert "%" not in line.replace("\\%", "")  # cron would cut the command at a bare %
    command = line.split(" ", 5)[5].replace("\\%", "%")  # what cron hands to /bin/sh
    words = shlex.split(command, comments=True)
    assert words[0] == f"PROBBOT_HOME={base}" and words[1].endswith("scripts/probbot") and words[2] == "jalan"
    assert words[3:] == [">>", str(base / "logs" / "jadwal.log"), "2>&1"]


def test_schedule_next_run_and_description():
    from datetime import datetime, timezone

    from probbot import schedule

    entry = {"hour": 20, "minute": 0, "wib": "03:00"}
    now = datetime(2026, 12, 17, 19, 30, tzinfo=timezone.utc)
    assert schedule.next_run(entry, now).strftime("%d/%m %H:%M") == "18/12 03:00"
    later = datetime(2026, 12, 17, 20, 30, tzinfo=timezone.utc)
    assert schedule.next_run(entry, later).strftime("%d/%m %H:%M") == "19/12 03:00"
    assert "03:00 WIB" in schedule.describe(entry, now) and "mati" in schedule.describe(None)


def test_cli_jadwal(base, fake_crontab, capsys):
    assert main(["jadwal", "on", "--jam", "02:30"]) == 0
    assert "02:30 WIB" in capsys.readouterr().out
    assert main(["jadwal"]) == 0 and "02:30 WIB" in capsys.readouterr().out
    assert main(["jadwal", "on", "--jam", "99"]) == 1 and "Jam tidak valid" in capsys.readouterr().out
    assert main(["jadwal", "off"]) == 0 and "dimatikan" in capsys.readouterr().out


def test_watch_forever_waits_for_next_run_until_ctrl_c(base, fake_crontab, monkeypatch):
    from probbot import schedule

    schedule.enable(base, "03:00")
    sleeps = []

    def fake_sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) >= 3:
            raise KeyboardInterrupt

    monkeypatch.setattr(app.time, "sleep", fake_sleep)
    console = narrow_console()
    app.watch(console, base, forever=True, idle_refresh=5.0)  # nothing running: must not return early
    assert sleeps == [5.0, 5.0, 5.0]
    assert "Keluar dari pantauan" in console.export_text()


@pytest.mark.parametrize("pip_code, expected, unexpected", [
    (0, "Update selesai", "gagal"),
    (1, "pemasangan dependensi gagal", "Update selesai"),
])
def test_update_reports_dependency_failure(base, monkeypatch, pip_code, expected, unexpected):
    heads = iter(["aaa", "bbb"])  # HEAD before and after the pull: a new version arrived

    def fake_run(cmd, **kwargs):
        if "rev-parse" in cmd:
            return subprocess.CompletedProcess(cmd, 0, next(heads) + "\n", "")
        if "pull" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "Updating aaa..bbb\n", "")
        return subprocess.CompletedProcess(cmd, pip_code, "", "ERROR: No matching distribution\n" if pip_code else "")

    monkeypatch.setattr(app.subprocess, "run", fake_run)
    console = narrow_console()
    app.update(console, base)
    text = " ".join(console.export_text().split())  # undo the 40-column line wrapping
    assert expected in text and unexpected not in text
