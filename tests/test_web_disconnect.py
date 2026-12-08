"""Klien (HP / Caddy) yang menutup koneksi di tengah jalan tidak boleh mencetak Traceback."""
import base64
import socket
import struct
import threading
import time


def _reset_after_request(port: int, path: str = "/") -> None:
    auth = base64.b64encode(b"admin:rahasia").decode()
    s = socket.create_connection(("127.0.0.1", port))
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))   # tutup paksa (RST)
    s.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\nAuthorization: Basic {auth}\r\n\r\n".encode())
    s.close()


def _reset_while_idle(port: int) -> None:
    """Seperti log VPS: jawaban diterima, lalu koneksi keep-alive diputus saat server menunggu
    permintaan berikutnya (rfile.readline -> ConnectionResetError)."""
    s = socket.create_connection(("127.0.0.1", port))
    s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    s.sendall(b"GET /healthz HTTP/1.1\r\nHost: x\r\n\r\n")
    s.settimeout(2)
    got = b""
    while b"\r\n\r\n" not in got:
        got += s.recv(4096)
    time.sleep(0.05)
    s.close()


def _serve(tmp_path, server_cls):
    from btc5m_bot.ledger import Ledger
    from btc5m_bot.web import Dashboard
    from test_engine_web import ROUND, make_engine, wiggle

    eng, _ = make_engine(lambda t: 60000 + wiggle(t), ROUND + 5, tmp_path)
    eng.ledger = Ledger(str(tmp_path))
    eng.bootstrap()
    eng.step()
    dash = Dashboard({"BTC-5M": eng}, "rahasia", backtest=None, zone_offset_minutes=420)
    server = server_cls(("127.0.0.1", 0), dash.make_handler())
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def test_idle_keepalive_reset_like_vps_log(tmp_path, capfd):
    from http.server import ThreadingHTTPServer

    from btc5m_bot.web import DashboardServer

    old = _serve(tmp_path / "lama", ThreadingHTTPServer)          # server lama: Traceback seperti di VPS
    for _ in range(3):
        _reset_while_idle(old.server_address[1])
    time.sleep(0.5)
    old.shutdown()
    err = capfd.readouterr().err
    assert "handle_one_request" in err and "ConnectionResetError" in err
    new = _serve(tmp_path / "baru", DashboardServer)
    for _ in range(3):
        _reset_while_idle(new.server_address[1])
    time.sleep(0.5)
    new.shutdown()
    assert "Traceback" not in capfd.readouterr().err


def test_client_reset_prints_no_traceback(tmp_path, capfd):
    from btc5m_bot.ledger import Ledger
    from btc5m_bot.web import Dashboard, DashboardServer
    from test_engine_web import ROUND, make_engine, wiggle

    eng, _ = make_engine(lambda t: 60000 + wiggle(t), ROUND + 5, tmp_path)
    eng.ledger = Ledger(str(tmp_path))
    eng.bootstrap()
    eng.step()
    dash = Dashboard({"BTC-5M": eng}, "rahasia", backtest=None, zone_offset_minutes=420)
    server = DashboardServer(("127.0.0.1", 0), dash.make_handler())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    for _ in range(20):
        _reset_after_request(port, "/")
        _reset_after_request(port, "/api/state")
    time.sleep(1.0)
    server.shutdown()
    err = capfd.readouterr().err
    assert "Traceback" not in err
