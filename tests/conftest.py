"""Fixture bersama untuk tes."""
import pytest


@pytest.fixture()
def fake_api():
    """Server API prediksi Binance tiruan (cek tanda tangan HMAC & parameter order)."""
    pytest.importorskip("binance_sdk_w3w_prediction")
    from test_autotrade import fake_api_server

    yield from fake_api_server()
