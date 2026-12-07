"""Fixture bersama untuk tes."""
import pytest


@pytest.fixture(autouse=True)
def _clear_shared_api_cache():
    """Cache pencarian market bersama (autotrade) dikosongkan tiap tes."""
    try:
        from btc5m_bot.autotrade import clear_shared_cache
    except ImportError:  # pragma: no cover
        yield
        return
    clear_shared_cache()
    yield
    clear_shared_cache()


@pytest.fixture()
def fake_api():
    """Server API prediksi Binance tiruan (cek tanda tangan HMAC & parameter order)."""
    pytest.importorskip("binance_sdk_w3w_prediction")
    from test_autotrade import fake_api_server

    yield from fake_api_server()


@pytest.fixture()
def multi_dashboard(tmp_path):
    """Dashboard dengan dua engine (BTC & ETH) yang memakai satu pembukuan uang asli."""
    import threading
    from http.server import ThreadingHTTPServer

    from btc5m_bot.ledger import Ledger
    from btc5m_bot.web import Dashboard
    from test_engine_web import ROUND, make_engine, wiggle

    shared = Ledger(str(tmp_path))
    engines = {}
    for asset, base in (("BTC", 60000.0), ("ETH", 3500.0)):
        eng, clock = make_engine(lambda t, base=base: base + wiggle(t) * base / 60000, ROUND + 5,
                                 tmp_path, symbol=f"{asset}USDT")
        eng.ledger = shared
        eng.primary = not engines
        eng.bootstrap()
        eng.step()
        engines[asset] = eng
    dash = Dashboard(engines, "rahasia", backtest=None, zone_offset_minutes=420)
    server = ThreadingHTTPServer(("127.0.0.1", 0), dash.make_handler())
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", engines, shared
    server.shutdown()
