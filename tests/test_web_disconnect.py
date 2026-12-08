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
