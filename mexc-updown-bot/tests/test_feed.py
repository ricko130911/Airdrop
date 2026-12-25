import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock
from urllib.parse import parse_qs, urlsplit

from updown import feed

NOW = 1_800_000_000


class Server(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    newest_first = False
    status = 200
    connections = 0

    def setup(self):
        Server.connections += 1
        super().setup()

    def log_message(self, *args):
        pass

    def do_GET(self):
        url = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path.endswith("/time"):
            body = {"serverTime": NOW * 1000}
        elif url.path.endswith("/aggTrades"):  # 3 transaksi per detik, detik kelipatan 7 kosong
            low, high = int(q["startTime"]), int(q["endTime"])
            body = [{"p": str(s + k / 10), "T": s * 1000 + k * 100}
                    for s in range(low // 1000, high // 1000 + 1) if s % 7 for k in (1, 5, 9)
                    if low <= s * 1000 + k * 100 <= high]
            body = (body[::-1] if self.newest_first else body)[:int(q["limit"])]
        elif q["interval"] == "1s":
            low, high = int(q["startTime"]) // 1000, int(q["endTime"]) // 1000
            body = [[s * 1000, "0", "0", "0", str(s), "0"] for s in range(low, high + 1)][:int(q["limit"])]
        else:
            body = [[(NOW - 60 * k) * 1000, "1", "3", "0.5", "2", "0"] for k in range(int(q["limit"]) - 1, -1, -1)]
        data = json.dumps(body).encode()
        self.send_response(self.status)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FeedTest(unittest.TestCase):
    def setUp(self):
        Server.newest_first, Server.status, Server.connections = False, 200, 0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        patch = mock.patch.dict("os.environ", {"no_proxy": "*"})
        patch.start()
        self.addCleanup(patch.stop)

    def source(self, kind, base=None):
        source = kind(base or self.base)
        self.addCleanup(source.http.close)
        return source

    def test_binance_history_spans_several_pages_on_one_connection(self):
        source = self.source(feed.Binance)
        closes = source.seconds(NOW - 2500, NOW)
        self.assertEqual(sorted(closes), list(range(NOW - 2500, NOW)))
        self.assertEqual(closes[NOW - 1], NOW - 1)
        self.assertEqual(source.minutes(60)[NOW], (1.0, 3.0, 0.5, 2.0))
        self.assertEqual(Server.connections, 1)

    def test_mexc_trades_become_one_price_per_second_in_either_order(self):
        for Server.newest_first in (False, True):
            closes = self.source(feed.Mexc).seconds(NOW - 900, NOW)
            self.assertEqual(sorted(closes), list(range(NOW - 900, NOW)))
            for s, price in closes.items():
                last = s if s % 7 else s - 1  # detik tanpa transaksi memakai harga sebelumnya
                self.assertAlmostEqual(price, last + 0.9)

    def test_clock_follows_the_exchange(self):
        f = feed.Feed(lambda: self.source(feed.Binance), clock=lambda: NOW - 37.0)  # jam HP telat 37 detik
        f.refresh()
        self.assertAlmostEqual(f.now(), NOW)
        self.assertEqual(max(f.data()[0]), NOW)

    def test_errors_are_reported_not_raised_as_junk(self):
        Server.status = 503
        with self.assertRaisesRegex(feed.FeedError, "503"):
            self.source(feed.Binance).server_time()
        with self.assertRaises(feed.FeedError):
            self.source(feed.Binance, "http://127.0.0.1:1").server_time()

    def test_changing_source_discards_old_prices(self):
        sources = iter([self.source(feed.Binance), self.source(feed.Mexc)])
        f = feed.Feed(lambda: next(sources), clock=lambda: float(NOW))
        f.refresh()
        self.assertEqual(f.data()[0][NOW - 7], NOW - 7)
        f.source = None
        f.refresh()
        self.assertEqual(f.name, "MEXC")
        self.assertNotIn(float(NOW - 7), f.data()[0].values())  # tidak ada harga Binance tersisa


if __name__ == "__main__":
    unittest.main()
