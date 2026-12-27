"""Perintah baris: live, backtest, cek."""

from __future__ import annotations

import argparse
import math
import sys
from datetime import datetime

from .binance import BinanceError, BinanceRest, mid_price
from .config import Settings
from .rounds import fmt_time, parse_zone, round_bounds


def _df(text: str) -> float:
    if text.lower() in ("inf", "normal"):
        return math.inf
    value = float(text)
    if value <= 2:
        raise argparse.ArgumentTypeError("df harus > 2 atau 'normal'")
    return value


def _prob(text: str) -> float:
    value = float(text.rstrip("%"))
    if value > 1:
        value /= 100.0
    if not 0.5 <= value < 1:
        raise argparse.ArgumentTypeError("peluang harus antara 0.5 dan 1 (mis. 0.97 atau 97)")
    return value


SUPPORTED_ASSETS = ("BTC", "ETH", "BNB")


def parse_assets(text: str | None, fallback: str = "BTC", allow_new: bool = False) -> list[str]:
    """'btc, eth,BNB' -> ['BTC', 'ETH', 'BNB'] (urutan dipertahankan, tanpa duplikat).

    Kripto BTC/ETH/BNB, saham (NVDA, QQQ, ...) dan komoditas (XAU) dari assets.py."""
    from .assets import parse_list

    try:
        out = parse_list(text, allow_new=allow_new)
    except ValueError as exc:
        raise SystemExit(f"aset tidak didukung: {exc}") from None
    return out or [fallback]


def parse_stocks(text: str | None) -> list[str]:
    """Isi BOT_SAHAM: daftar saham/komoditas, 'semua' (daftar bawaan), atau kosong/'tidak' (mati)."""
    from .assets import DEFAULT_STOCKS

    raw = (text or "").strip()
    if not raw or raw.lower() in ("0", "tidak", "no", "off", "mati"):
        return []
    if raw.lower() in ("semua", "all", "ya", "1"):
        return list(DEFAULT_STOCKS)
    # 'semua' boleh digabung dengan saham tambahan, mis. 'semua,TSLA,AAPL'.
    parts = [p for p in raw.replace(" ", ",").split(",") if p.strip()]
    extra = [p for p in parts if p.strip().lower() not in ("semua", "all")]
    base = list(DEFAULT_STOCKS) if len(extra) != len(parts) else []
    return list(dict.fromkeys(base + parse_assets(",".join(extra), allow_new=True))) if extra else base


def _add_model_args(p: argparse.ArgumentParser) -> None:
    d = Settings()
    p.add_argument("--simbol", default=d.symbol, help="pasangan Binance (bawaan BTCUSDT)")
    p.add_argument("--min-prob", type=_prob, default=d.min_prob,
                   help=f"peluang minimal untuk tembak (bawaan {d.min_prob})")
    p.add_argument("--jendela", type=float, default=d.window_start,
                   help=f"mulai cari tembakan saat sisa <= detik ini (bawaan {d.window_start:g})")
    p.add_argument("--batas-akhir", type=float, default=d.window_end,
                   help=f"jangan tembak bila sisa < detik ini (bawaan {d.window_end:g})")
    p.add_argument("--df", type=_df, default=d.df,
                   help=f"ekor tebal Student-t, > 2; 'normal' = tanpa ekor tebal (bawaan {d.df:g})")
    p.add_argument("--fee", type=float, default=d.fee,
                   help="biaya dari kemenangan, mis. 0.02 untuk 2%% (bawaan 0)")
    p.add_argument("--margin", type=float, default=d.margin,
                   help=f"margin keamanan harga maksimal (bawaan {d.margin})")
    p.add_argument("--penjaga", type=float, default=d.guard_factor,
                   help=f"penjaga lonjakan: jarak ke target >= N x lonjakan terbesar; 0 = mati (bawaan {d.guard_factor:g})")
    p.add_argument("--penjaga-menit", type=int, default=d.guard_lookback // 60,
                   help=f"rentang riwayat lonjakan dalam menit (bawaan {d.guard_lookback // 60})")
    p.add_argument("--batal", type=_prob, default=d.cancel_prob,
                   help=f"peringatan BATAL bila peluang sisi sinyal turun di bawah ini (bawaan {d.cancel_prob})")
    p.add_argument("--zona", default=None, help="zona waktu tampilan, mis. +7 untuk WIB (bawaan: zona sistem)")


def _settings(args: argparse.Namespace) -> Settings:
    if args.batas_akhir > args.jendela:
        raise SystemExit("--batas-akhir harus lebih kecil dari --jendela")
    if args.penjaga < 0 or args.penjaga_menit < 1:
        raise SystemExit("--penjaga harus >= 0 dan --penjaga-menit >= 1")
    return Settings(symbol=args.simbol.upper(), min_prob=args.min_prob, window_start=args.jendela,
                    window_end=args.batas_akhir, df=args.df, fee=args.fee, margin=args.margin,
                    guard_factor=args.penjaga, guard_lookback=args.penjaga_menit * 60,
                    cancel_prob=args.batal)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m btc5m_bot",
        description="Bot market prediksi BTC/ETH/BNB Naik/Turun 5 menit (harga spot Binance).",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    live = sub.add_parser("live", help="pantau ronde berjalan dan beri sinyal tembak")
    _add_model_args(live)
    live.add_argument("--rest", action="store_true", help="pakai REST polling saja (tanpa WebSocket)")
    live.add_argument("--telegram", action="store_true",
                      help="kirim sinyal ke Telegram (isi TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID)")
    live.add_argument("--tanpa-bunyi", action="store_true", help="matikan bunyi bel saat sinyal")
    live.add_argument("--jurnal", default="data/jurnal_sinyal.csv",
                      help="file CSV catatan sinyal & hasil ('' untuk mematikan)")
    live.add_argument("--ronde", type=int, default=None, help="berhenti setelah N ronde selesai")

    web = sub.add_parser("web", help="jalankan bot + dashboard web real-time (untuk VPS)")
    _add_model_args(web)
    web.add_argument("--host", default="127.0.0.1", help="alamat server (bawaan 127.0.0.1)")
    web.add_argument("--port", type=int, default=8080, help="port server (bawaan 8080)")
    web.add_argument("--password", default=None,
                     help="password dashboard (bawaan: variabel BOT_DASHBOARD_PASSWORD, atau dibuat acak)")
    web.add_argument("--jurnal", default="data/jurnal_sinyal.csv", help="file CSV catatan sinyal")
    web.add_argument("--rest", action="store_true", help="pakai REST polling saja (tanpa WebSocket)")
    web.add_argument("--telegram", action="store_true", help="kirim sinyal juga ke Telegram")
    web.add_argument("--backtest-hari", type=float, default=0.0,
                     help="backtest otomatis di latar, N hari (bawaan 0 = mati; dashboard hanya menampilkan live)")
    web.add_argument("--aset", default=None,
                     help="aset yang dijalankan, mis. BTC,ETH,BNB (bawaan: variabel BOT_ASSETS, atau "
                          "aset dari --simbol)")
    web.add_argument("--durasi", default=None,
                     help="durasi market, mis. 5m,15m,1h (bawaan: variabel BOT_DURASI, atau 5m)")

    bt = sub.add_parser("backtest", help="uji model & strategi pada data historis Binance")
    _add_model_args(bt)
    bt.add_argument("--hari", type=float, default=3.0, help="lama data yang diuji (bawaan 3 hari)")
    bt.add_argument("--detik", default="60,30,20,10,5,3",
                    help="sisa detik untuk tabel kalibrasi (bawaan 60,30,20,10,5,3)")
    bt.add_argument("--cache", default="data/cache", help="folder cache data ('' untuk mematikan)")
    bt.add_argument("--simulasi", action="store_true", help="pakai data tiruan (tanpa internet)")

    api = sub.add_parser("api-cek", help="cek API key prediksi Binance, wallet, saldo dan market (tanpa order)")
    api.add_argument("--zona", default=None, help="zona waktu, mis. +7 untuk WIB")
    api.add_argument("--aset", default="BTC", type=str.upper,
                     help="aset market yang dicek: BTC/ETH/BNB, saham (NVDA, QQQ, ...) atau XAU (bawaan BTC)")
    api.add_argument("--durasi", default="5m", type=str.lower, choices=("5m", "15m", "1h"),
                     help="durasi market yang dicek: 5m, 15m atau 1h (bawaan 5m)")
    api.add_argument("--quote", type=float, default=1.0,
                     help="minta quote (tanpa order) sebesar N USDT untuk sisi unggul; 0 = lewati (bawaan 1)")
    api.add_argument("--env-file", default=ENV_FILE, help=f"file variabel lingkungan (bawaan {ENV_FILE})")
    api.add_argument("--tes-order", type=float, default=0.0,
                     help="pasang SATU order ASLI sebesar N USDT untuk menguji alur (minta konfirmasi YA)")
    api.add_argument("--slippage", type=int, default=None,
                     help="slippage order tes dalam basis poin (bawaan BOT_SLIPPAGE_BPS, mis. 100 = 1%%)")
    api.add_argument("--sisi", choices=("NAIK", "TURUN"), default=None,
                     help="sisi order tes (bawaan: sisi yang sedang unggul)")
    api.add_argument("--book", action="store_true",
                     help="tampilkan order book NAIK & TURUN ronde berjalan (data mentah) lalu selesai")
    api.add_argument("--daftar", action="store_true",
                     help="daftar SEMUA market Naik/Turun berdurasi --durasi di API (mis. saham 15 menit) "
                          "beserta sumber harga resminya, lalu selesai")

    stt = sub.add_parser("status", help="cek LIVE: mode tiap aset, Edge scan sekarang, saldo & taruhan uang asli")
    stt.add_argument("--url", default="http://127.0.0.1:8080", help="alamat dashboard lokal (bawaan port 8080)")
    stt.add_argument("--env-file", default=ENV_FILE, help=f"file berisi BOT_DASHBOARD_PASSWORD (bawaan {ENV_FILE})")
    stt.add_argument("--password", default=None, help="password dashboard (bawaan: dari file env)")
    stt.add_argument("--pantau", action="store_true", help="tampilkan terus, diperbarui tiap 5 detik (Ctrl+C keluar)")

    sm = sub.add_parser("sim", help="riwayat & hasil taruhan SIMULASI semua market (tanpa uang asli)")
    sm.add_argument("--jam", type=float, default=24.0, help="periode ke belakang dalam jam (bawaan 24; 0 = semua)")
    sm.add_argument("--baris", type=int, default=30, help="jumlah riwayat yang ditampilkan (bawaan 30; 0 = semua)")
    sm.add_argument("--data", default="data", help="folder data bot (bawaan data)")
    sm.add_argument("--zona", default="+7", help="zona waktu, mis. +7 untuk WIB")

    bl = sub.add_parser("belajar", help="apa yang sudah dipelajari bot dari hasil ronde, dan apakah sudah dipakai")
    bl.add_argument("--data", default="data", help="folder data bot (bawaan data)")

    rt = sub.add_parser("rutin", help="hasil Mode Rutin: berapa kali beli, menang/kalah, adu aturan beli")
    rt.add_argument("--jam", type=float, default=24.0, help="periode ke belakang dalam jam (bawaan 24; 0 = semua)")
    rt.add_argument("--data", default="data", help="folder data bot (bawaan data)")
    rt.add_argument("--zona", default="+7", help="zona waktu, mis. +7 untuk WIB")
    rt.add_argument("--env-file", default=ENV_FILE, help=f"file variabel lingkungan (bawaan {ENV_FILE})")

    oc = sub.add_parser("order-cek", help="analisis order uang asli yang gagal: per sisa waktu, ruang harga, "
                                          "slippage, harga, ukuran, likuiditas, percobaan, durasi")
    oc.add_argument("--file", default="data/order_live.csv",
                    help="file catatan order (bawaan data/order_live.csv)")
    oc.add_argument("--market", default=None, help="hanya satu market, mis. 'BTC 5m'")
    oc.add_argument("--jam", type=float, default=None,
                    help="hanya order N jam terakhir, mis. --jam 24 (bandingkan sebelum/sesudah update)")

    hv = sub.add_parser("cek-vps", help="cek kesehatan VPS & bot: server, layanan, dashboard, data, Telegram, log")
    hv.add_argument("--url", default="http://127.0.0.1:8080", help="alamat dashboard lokal (bawaan port 8080)")
    hv.add_argument("--env-file", default=ENV_FILE, help=f"file berisi BOT_DASHBOARD_PASSWORD (bawaan {ENV_FILE})")
    hv.add_argument("--password", default=None, help="password dashboard (bawaan: dari file env)")
    hv.add_argument("--zona", default="+7", help="zona waktu, mis. +7 untuk WIB")
    hv.add_argument("--data", default="data", help="folder data bot (bawaan data)")
    hv.add_argument("--singkat", action="store_true", help="hanya: siap membeli pakai uang asli atau tidak, dan sebabnya")
    hv.add_argument("--tunggu", type=float, default=0.0, help="tunggu bot tersambung ke API paling lama N detik")
    hv.add_argument("--judul", default="SIAP MEMBELI?", help="judul jawaban singkat")
    hv.add_argument("--log", action="store_true", help="bersama --singkat: baca juga log 24 jam terakhir")

    bl2 = sub.add_parser("beli", help="nyalakan/matikan pembelian otomatis (sama dengan tombol di dashboard)")
    bl2.add_argument("aksi", choices=("nyala", "mati"))
    bl2.add_argument("--url", default="http://127.0.0.1:8080", help="alamat dashboard lokal (bawaan port 8080)")
    bl2.add_argument("--env-file", default=ENV_FILE, help=f"file berisi BOT_DASHBOARD_PASSWORD (bawaan {ENV_FILE})")
    bl2.add_argument("--password", default=None, help="password dashboard (bawaan: dari file env)")
    bl2.add_argument("--zona", default="+7", help="zona waktu, mis. +7 untuk WIB")
    bl2.add_argument("--data", default="data", help="folder data bot (bawaan data)")

    hs = sub.add_parser("hasil", help="cek hasil resmi Binance tiap ronde: Seri / tidak sesuai aturan (bukti untuk CS)")
    hs.add_argument("--jam", type=float, default=72.0, help="periode ke belakang dalam jam (bawaan 72)")
    hs.add_argument("--semua", action="store_true", help="tampilkan semua ronde, bukan hanya yang Seri/janggal")
    hs.add_argument("--zona", default=None, help="zona waktu, mis. +7 untuk WIB")
    hs.add_argument("--env-file", default=ENV_FILE, help=f"file variabel lingkungan (bawaan {ENV_FILE})")
    tg = sub.add_parser("telegram-tes", help="kirim pesan contoh ke Telegram untuk menguji token & chat id")
    tg.add_argument("--zona", default="+7", help="zona waktu, mis. +7 untuk WIB")
    tg.add_argument("--env-file", default=ENV_FILE, help=f"file variabel lingkungan (bawaan {ENV_FILE})")

    cek = sub.add_parser("cek", help="tampilkan harga target & hasil ronde dari Binance (cocokkan dengan app)")
    cek.add_argument("--simbol", default="BTCUSDT")
    cek.add_argument("--zona", default=None, help="zona waktu, mis. +7 untuk WIB")
    cek.add_argument("--jumlah", type=int, default=8,
                     help="tampilkan N ronde terakhir untuk dicocokkan dengan tab 'Lampau' (bawaan 8)")
    cek.add_argument("--mulai", default=None,
                     help="detail satu ronde: waktu mulai 'YYYY-MM-DD HH:MM' (zona --zona), sampai milidetik")
    return parser


ENV_FILE = "/etc/btc5m-bot.env"


def _parse_env_line(line: str) -> tuple[str, str] | None:
    """KEY=VALUE (boleh diawali 'export', spasi di sekitar '=', nilai dalam tanda kutip)."""
    line = line.strip().lstrip("\ufeff")
    if not line or line.startswith("#") or "=" not in line:
        return None
    key, _, value = line.partition("=")
    key = key.strip()
    if key.lower().startswith("export "):
        key = key[7:].strip()
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        value = value[1:-1]
    return (key, value) if key else None


def load_env_file(path: str) -> None:
    """Muat KEY=VALUE dari file env (mis. /etc/btc5m-bot.env). Variabel yang sudah terisi tidak ditimpa."""
    import os

    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return
    for line in lines:
        parsed = _parse_env_line(line)
        if parsed and not os.environ.get(parsed[0]):
            os.environ[parsed[0]] = parsed[1]


def diagnose_env_file(path: str, names: tuple[str, ...] = ("BINANCE_API_KEY", "BINANCE_API_SECRET")) -> list[str]:
    """Jelaskan kenapa variabel kunci tidak terbaca, tanpa menampilkan isi kuncinya."""
    import os

    if not os.path.exists(path):
        return [f"file {path} tidak ada"]
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        return [f"file {path} tidak bisa dibaca ({exc.__class__.__name__}); jalankan sebagai root"]
    notes = []
    for name in names:
        found = False
        for no, raw in enumerate(lines, 1):
            if name not in raw:
                continue
            found = True
            line = raw.strip()
            parsed = _parse_env_line(line)
            if line.startswith("#"):
                notes.append(f"baris {no}: {name} masih diawali '#' (dianggap catatan). Hapus tanda '#'.")
            elif parsed is None:
                notes.append(f"baris {no}: {name} formatnya salah. Tulis persis {name}=nilai (pakai '=').")
            elif parsed[0] != name:
                notes.append(f"baris {no}: nama '{parsed[0]}' tidak persis {name} (cek huruf/spasi).")
            elif not parsed[1]:
                notes.append(f"baris {no}: {name} kosong, nilai belum ditempel setelah '='.")
            elif " " in parsed[1]:
                notes.append(f"baris {no}: {name} berisi spasi di tengah ({len(parsed[1])} karakter); "
                             "tempel ulang tanpa spasi.")
            else:
                notes.append(f"baris {no}: {name} terisi ({len(parsed[1])} karakter) ✓")
        if not found:
            notes.append(f"{name} tidak ditemukan sama sekali di {path}.")
    return notes


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    zone = parse_zone(getattr(args, "zona", None))

    if args.cmd == "live":
        from .live import run_live
        from .notify import Notifier

        cfg = _settings(args)
        run_live(cfg, zone=zone, use_ws=not args.rest,
                 notifier=Notifier(bell=not args.tanpa_bunyi, telegram=args.telegram),
                 journal_path=args.jurnal or None, max_rounds=args.ronde)
        return 0

    if args.cmd == "web":
        from .engine import BotEngine
        from .notify import Notifier
        from .web import serve

        cfg = _settings(args)
        offset = None
        if zone is not None:
            delta = zone.utcoffset(None)
            offset = int(delta.total_seconds() // 60) if delta is not None else None
        import os

        from dataclasses import replace

        from .autotrade import AutoSwitch, build_from_env
        from .binance import BinanceRest
        from .clock import ServerClock
        from .engine import asset_of
        from .ledger import Ledger
        from .rounds import DURATIONS, parse_durations
        from .telegram import Telegram

        assets = parse_assets(args.aset or os.environ.get("BOT_ASSETS"), fallback=asset_of(cfg.symbol))
        try:
            durations = parse_durations(args.durasi or os.environ.get("BOT_DURASI"))
            stock_durations = parse_durations(os.environ.get("BOT_DURASI_SAHAM") or "15m")
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        # Saham & komoditas (BOT_SAHAM) memakai durasinya sendiri (bawaan 15 menit).
        from .assets import is_relative

        plan = [(a, stock_durations if is_relative(a) else durations) for a in assets]
        if args.aset is None:
            plan += [(a, stock_durations) for a in parse_stocks(os.environ.get("BOT_SAHAM"))
                     if a not in assets]
        data_dir = os.path.dirname(os.path.abspath(args.jurnal)) if args.jurnal else os.path.abspath("data")
        # Dipakai bersama semua aset: satu saldo uang asli, satu tombol ON/OFF, satu bot Telegram.
        ledger = Ledger(data_dir)
        switch = AutoSwitch(os.path.join(data_dir, "auto.json"))
        telegram = Telegram.from_env(offset, on_error=None)
        from .orderlog import OrderLog

        order_log = OrderLog(os.path.join(data_dir, "order_live.csv"))
        from .edge import EdgeSettings
        from .learning import Learner

        learner = Learner.from_env(data_dir, EdgeSettings.from_env().min_edge)
        from .routine import FILE, RoutineBook

        routine = RoutineBook(os.path.join(data_dir, FILE), trim=True)
        engines: dict[str, BotEngine] = {}
        from .assets import info as asset_info

        clock = None
        for asset, tfs in plan:
            symbol = asset_info(asset).symbol
            # Satu koneksi REST dan feed harga per simbol (dipakai semua durasi aset itu); jam server
            # Binance satu untuk semua.
            rest = BinanceRest()
            clock = clock or ServerClock(rest)
            feed = None
            for tf in tfs:
                journal = args.jurnal or None
                if journal and (asset, tf) != ("BTC", "5m"):     # BTC 5m tetap memakai file lama
                    root, ext = os.path.splitext(journal)
                    tail = asset.lower() if tf == "5m" else f"{asset.lower()}_{tf}"
                    journal = f"{root}_{tail}{ext or '.csv'}"
                # Telegram ditangani modul telegram.py (hanya order uang asli), bukan notifikasi sinyal.
                eng = BotEngine(replace(cfg, symbol=symbol, round_seconds=DURATIONS[tf]), use_ws=not args.rest,
                                journal_path=journal, notifier=Notifier(bell=False, telegram=False),
                                ledger=ledger, rest=rest, clock=clock, feed=feed, asset=asset)
                # Catatan selisih target resmi - harga Binance (basis) TIDAK dipakai bersama: sumber harga resmi
                # bisa beda per durasi (mis. BTC 5m/15m Chainlink, BTC 1h Binance BTCUSDT).
                feed = eng.feed
                eng.trader = build_from_env(os.path.join(data_dir, "auto.json"),
                                            log=lambda kind, msg, eng=eng: eng.emit(kind, msg),
                                            asset=asset, switch=switch, round_seconds=DURATIONS[tf])
                eng.telegram = telegram
                eng.order_log = order_log
                eng.learner = learner
                eng.routine = routine
                eng.primary = not engines
                eng.primary_engine = next(iter(engines.values()), None)
                engines[eng.market] = eng
        for eng in engines.values():
            eng.peers = list(engines.values())
        primary = next(iter(engines.values()))
        if telegram is not None:
            telegram.on_error = lambda msg: primary.emit("warning", msg)
        print("Market: " + ", ".join(f"{e.label} ({e.edge_mode()})" for e in engines.values()))
        print("Telegram: " + ("aktif (hanya order uang asli)" if telegram
                               else "tidak aktif (TELEGRAM_BOT_TOKEN/CHAT_ID kosong)"))
        if primary.trader is not None:
            print(f"Auto-tembak: mode {primary.trader.settings.mode}, "
                  f"{'ON' if switch.enabled else 'OFF'} (ubah ON/OFF di dashboard, berlaku semua market).")
        serve(engines, host=args.host, port=args.port, password=args.password,
              backtest_days=args.backtest_hari, zone_offset_minutes=offset)
        return 0

    if args.cmd == "backtest":
        from .backtest import run_backtest

        cfg = _settings(args)
        taus = tuple(int(x) for x in args.detik.split(",") if x.strip())
        run_backtest(cfg, days=args.hari, taus=taus, zone=zone, cache_dir=args.cache or None,
                     synthetic=args.simulasi)
        return 0

    if args.cmd == "cek":
        return _cek(args, zone)

    if args.cmd == "status":
        return _status(args)

    if args.cmd == "sim":
        import time

        from .simlog import format_sim, read_sim_bets

        delta = zone.utcoffset(None) if zone else None
        offset = int(delta.total_seconds() // 60) if delta is not None else None
        print(format_sim(read_sim_bets(args.data), time.time(), offset, hours=args.jam, rows=args.baris))
        return 0

    if args.cmd == "belajar":
        import os

        from .edge import EdgeSettings
        from .learning import Learner, format_learning

        path = os.path.join(args.data, "belajar.csv")
        if not os.path.exists(path):
            print("Belum ada catatan belajar. Tunggu beberapa ronde setelah bot diperbarui\n"
                  "(atau BOT_BELAJAR=tidak di pengaturan).")
            return 0
        print(format_learning(Learner(path, EdgeSettings.from_env().min_edge).status()))
        return 0

    if args.cmd == "rutin":
        return _routine(args, zone)

    if args.cmd == "cek-vps":
        return _cek_vps(args, zone)

    if args.cmd == "beli":
        return _beli(args, zone)

    if args.cmd == "order-cek":
        import os

        from .orderlog import analyze, format_analysis, is_sale

        if not os.path.exists(args.file):
            print(f"File {args.file} belum ada: belum ada order uang asli yang tercatat.")
            return 0
        rows = _read_order_rows(args.file)
        if args.market:
            rows = [r for r in rows if (r.get("market") or "").lower() == args.market.lower()]
        if args.jam:
            import time

            since = time.time() - args.jam * 3600
            rows = [r for r in rows if _order_time(r) >= since]
            print(f"(hanya order {args.jam:g} jam terakhir)")
        failed = [r for r in rows if r.get("hasil") == "GAGAL" and not is_sale(r)][-8:][::-1]
        print(format_analysis(analyze(rows), recent=failed))
        return 0

    if args.cmd == "telegram-tes":
        load_env_file(args.env_file)
        return _telegram_tes(args, zone)

    if args.cmd == "api-cek":
        load_env_file(args.env_file)
        return _api_cek(args, zone)
    if args.cmd == "hasil":
        load_env_file(args.env_file)
        return _hasil(args, zone)
    return 1


def _hasil(args: argparse.Namespace, zone) -> int:
    """Audit hasil resmi Binance (hanya membaca). Tidak pernah menampilkan API key/secret."""
    import os
    import time

    from .autotrade import AutoSettings, AutoTradeError, AutoTrader, PredictionAPI
    from .official import audit, format_audit

    key = os.environ.get("BINANCE_API_KEY", "").strip()
    secret = os.environ.get("BINANCE_API_SECRET", "").strip()
    if not key or not secret:
        print(f"BINANCE_API_KEY / BINANCE_API_SECRET belum terbaca dari {args.env_file}.")
        return 1
    try:
        api = PredictionAPI(key, secret, base_path=os.environ.get("BINANCE_API_BASE") or None)
        trader = AutoTrader(api, AutoSettings.from_env())
        trader.setup()
    except AutoTradeError as exc:
        print(f"API prediksi belum siap: {exc}")
        return 1
    now = time.time()
    print(f"Membaca posisi selesai {args.jam:g} jam terakhir dari Binance (bisa 1-2 menit)...")
    try:
        rows = audit(api, trader.wallet_address or "", since=now - args.jam * 3600, now=now, rest=BinanceRest(),
                     progress=print)
    except AutoTradeError as exc:
        print(f"Gagal membaca riwayat posisi: {exc}")
        return 1
    print(format_audit(rows, zone, show_all=args.semua, hours=args.jam))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())


def _cek(args: argparse.Namespace, zone) -> int:
    from .clock import ServerClock
    from .rounds import ROUND_SECONDS, fmt_time_ms

    rest = BinanceRest(timeout=10.0)
    symbol = args.simbol.upper()
    clock = ServerClock(rest)
    clock.sync()
    now = clock.now()
    try:
        if args.mulai:
            naive = datetime.strptime(args.mulai, "%Y-%m-%d %H:%M")
            moment = naive.replace(tzinfo=zone) if zone else naive.astimezone()
            start, end = round_bounds(moment.timestamp())
            print(f"Ronde {fmt_time(start, zone, True)} - {fmt_time(end, zone)} ({symbol} spot Binance)")
            for label, boundary in (("Harga yang perlu dikalahkan", start), ("Harga akhir", end)):
                if boundary > now - 1.5:
                    print(f"  {label:<28}: belum ada (ronde belum sampai di sini)")
                    continue
                price = rest.price_at_boundary(symbol, boundary)
                before, after = rest.trades_around(symbol, boundary)
                print(f"  {label:<28}: {price:,.2f}" if price is not None else f"  {label}: tidak ada data")
                for title, row in ((f"transaksi terakhir sebelum {fmt_time(boundary, zone)}", before),
                                   ("transaksi pertama sesudahnya", after)):
                    if row:
                        side = "jual agresif = BID" if row["m"] else "beli agresif = ASK"
                        print(f"      {title:<36}: {float(row['p']):,.2f} ({side}) "
                              f"pada {fmt_time_ms(int(row['T']), zone)}")
            return 0

        n = max(1, min(args.jumlah, 288))
        current, _ = round_bounds(now)
        starts = [current - ROUND_SECONDS * k for k in range(n)]
        boundaries = sorted({b for s in starts for b in (s, s + ROUND_SECONDS) if b <= now - 1.5})
        prices = rest.boundary_prices(symbol, boundaries)
    except BinanceError as exc:
        print(f"Gagal mengambil data Binance: {exc}")
        return 1

    print(f"{n} ronde terakhir {symbol} (harga tengah order book Binance). Cocokkan dengan tab 'Lampau' di app.")
    print(f"{'Ronde':<23}{'Target':>14}{'Akhir':>14}  Hasil")
    for s in starts:
        strike = prices.get(s)
        final = prices.get(s + ROUND_SECONDS)
        label = f"{fmt_time(s, zone, True)[5:16]}-{fmt_time(s + ROUND_SECONDS, zone)[:5]}"
        if strike is None:
            print(f"{label:<23}{'-':>14}")
            continue
        if final is None:
            print(f"{label:<23}{strike:>14,.2f}{'berjalan':>14}")
            continue
        outcome = "NAIK" if final > strike else "TURUN" if final < strike else "SERI"
        print(f"{label:<23}{strike:>14,.2f}{final:>14,.2f}  {outcome}")
    if clock.synced and abs(clock.offset) >= 1.0:
        print(f"\n[peringatan] jam perangkat ini selisih {clock.offset:+.1f} detik dari server Binance.")
    return 0


def _ready_text(args: argparse.Namespace, zone, state: dict, title: str) -> str:
    import time

    from .ready import format_ready, switch_time
    from .simlog import read_real_bets

    delta = zone.utcoffset(None) if zone else None
    return format_ready(state, read_real_bets(args.data), time.time(),
                        int(delta.total_seconds() // 60) if delta is not None else None, switch_time(args.data), title)


def _wait_state(url: str, password: str, seconds: float) -> dict:
    """/api/state; ditunggu paling lama ``seconds`` sampai dashboard menjawab dan API prediksi tersambung."""
    import time

    from .ready import from_state
    from .status import StatusError, fetch_state

    until = time.time() + seconds
    while True:
        try:
            state = fetch_state(url, password)
            if (from_state(state) or {}).get("code") != "api" or time.time() >= until:
                return state
        except StatusError:
            if time.time() >= until:
                raise
        time.sleep(2.0)


def _beli(args: argparse.Namespace, zone) -> int:
    """btc5m-nyala / btc5m-mati: tombol auto-tembak dashboard lewat satu perintah."""
    import base64
    import json
    import os
    import time
    import urllib.error
    import urllib.request

    from .status import StatusError

    load_env_file(args.env_file)
    password = args.password or os.environ.get("BOT_DASHBOARD_PASSWORD", "").strip()
    if not password:
        print(f"Password dashboard tidak ditemukan di {args.env_file}. Jalankan sebagai root.")
        return 1
    on = args.aksi == "nyala"
    try:
        _wait_state(args.url, password, 60.0)            # dashboard mungkin baru dinyalakan ulang
        req = urllib.request.Request(args.url.rstrip("/") + "/api/auto", data=json.dumps({"enabled": on}).encode(),
                                     headers={"Content-Type": "application/json", "Authorization": "Basic "
                                              + base64.b64encode(f"admin:{password}".encode()).decode()})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=10):
            pass
        time.sleep(0.5)
        state = _wait_state(args.url, password, 60.0 if on else 0.0)
    except urllib.error.HTTPError as exc:
        try:
            reason = json.loads(exc.read()).get("error")
        except (ValueError, AttributeError):
            reason = None
        print(f"[GAGAL] {reason or f'dashboard menjawab error {exc.code}'}")
        return 1
    except (StatusError, OSError) as exc:
        print(f"[GAGAL] {exc}")
        return 1
    if on:
        print(_ready_text(args, zone, state, "PEMBELIAN OTOMATIS DINYALAKAN"))
        return 0
    print("PEMBELIAN OTOMATIS DIMATIKAN\n Bot tetap hidup, tetapi tidak membeli lagi.\n Yang sudah dibeli ditunggu sampai\n"
          " rondenya selesai.\n Nyalakan lagi: btc5m-nyala")
    return 0


def _cek_vps(args: argparse.Namespace, zone) -> int:
    import os
    import time
    from datetime import datetime

    from . import health
    from .status import StatusError

    load_env_file(args.env_file)
    password = args.password or os.environ.get("BOT_DASHBOARD_PASSWORD", "").strip()
    state, problem = {}, ""
    if password:
        try:
            state = _wait_state(args.url, password, args.tunggu)
        except StatusError as exc:
            problem = str(exc)
    else:
        problem = f"password dashboard tidak terbaca dari {args.env_file} (jalankan sebagai root)"
    if state:
        print(_ready_text(args, zone, state, args.judul))
    else:
        print(f"{args.judul}\n❌ BELUM: {problem}")
    if args.log or not args.singkat:
        from .ready import trouble_lines

        delta = zone.utcoffset(None) if zone else None
        print("\n".join(trouble_lines(health.recent_trouble(),
                                      int(delta.total_seconds() // 60) if delta is not None else None)))
    if args.singkat:
        return 0 if state else 1
    stamp = datetime.fromtimestamp(time.time(), zone).strftime("%d-%m %H:%M:%S") if zone else time.ctime()
    print(f"\nCEK VPS & BOT · {stamp}")
    rows = [("Server", *health.check_server()),
            ("Layanan bot", *health.check_service(health.SERVICE)),
            ("Caddy HTTPS", *health.check_service("caddy"))]
    rows += health.check_dashboard(args.url, health.public_domain())
    if state:
        rows += health.check_bot(state)
    else:
        rows.append(("Data bot", health.FAIL if password else health.WARN, problem))
    log = health.check_log()
    if log is not None:
        rows.append(("Log 1 jam", *log))
    print(health.format_rows(rows))
    return 1 if any(status == health.FAIL for _, status, _ in rows) else 0


def _routine(args: argparse.Namespace, zone) -> int:
    """btc5m-rutin: hanya membaca catatan bot (tanpa API, tanpa mengubah apa pun)."""
    import os
    import time

    from .assets import CRYPTO
    from .edge import EdgeSettings
    from .rounds import DURATIONS
    from .routine import (BRAKE_WINDOW, FILE, RoutineBook, brakes, format_routine, is_routine, is_rule, market_key,
                          routine_report, split_key)
    from .simlog import read_real_bets, read_sim_bets
    from .status import _clock

    load_env_file(args.env_file)
    s, now = EdgeSettings.from_env(), time.time()
    if not s.routine_mode:
        print("Mode Rutin mati (BOT_RUTIN=tidak di pengaturan).")
    book = RoutineBook(os.path.join(args.data, FILE))
    real = [b for b in read_real_bets(args.data) if is_routine(b)]
    sim = [b for b in read_sim_bets(args.data) if is_routine(b)]
    if not book.rows and not real and not sim:
        print("Belum ada catatan Mode Rutin. Tunggu beberapa ronde\nsetelah bot diperbarui.")
        return 0
    coins = dict.fromkeys(("BNB", "BTC", "ETH", *(split_key(r.market)[0] for r in book.rows)))
    live = [market_key(c, seconds) for c in coins for tf, seconds in DURATIONS.items()
            if s.live and s.wants_real(c, f"{c}-{tf}", CRYPTO)]
    last = sorted((b for b in real + sim if is_rule(b, s) and b["waktu"] >= now - BRAKE_WINDOW
                   and market_key(b["aset"], int(b.get("durasi") or 300)) in live), key=lambda b: b["waktu"])
    delta = zone.utcoffset(None) if zone else None
    offset = int(delta.total_seconds() // 60) if delta is not None else None
    print(format_routine(routine_report(book, real, sim, now, args.jam, s, live, brakes(last, s)),
                         _clock(now, offset, "%d-%m %H:%M")))
    return 0


def _status(args: argparse.Namespace) -> int:
    import os
    import time

    from .status import StatusError, fetch_state, format_status

    load_env_file(args.env_file)
    password = args.password or os.environ.get("BOT_DASHBOARD_PASSWORD", "").strip()
    if not password:
        print(f"Password dashboard tidak ditemukan di {args.env_file}. Jalankan sebagai root, atau pakai --password.")
        return 1
    while True:
        try:
            text = format_status(fetch_state(args.url, password))
        except StatusError as exc:
            text = f"[GAGAL] {exc}"
            if not args.pantau:
                print(text)
                return 1
        if args.pantau:
            print("\033[2J\033[H" + text + "\n\n(diperbarui tiap 5 detik · Ctrl+C untuk keluar)", flush=True)
            try:
                time.sleep(5)
            except KeyboardInterrupt:
                return 0
        else:
            print(text)
            return 0


def _api_cek(args: argparse.Namespace, zone) -> int:
    """Diagnosa API prediksi tanpa memasang order. Tidak pernah menampilkan API key/secret."""
    import os

    from .autotrade import AutoSettings, AutoTradeError, AutoTrader, PredictionAPI, from_wei, mask
    from .clock import ServerClock

    def ok(msg: str) -> None:
        print(f"  [OK]    {msg}")

    def bad(msg: str) -> None:
        print(f"  [GAGAL] {msg}")

    from .ping import TARGETS, grade, measure

    print("0) Ping VPS ke Binance (HTTPS, tercepat dari 5 kali)")
    for name, url in TARGETS:
        ms = measure(url, tries=5)
        label = {"data": "Data (harga)", "api": "API order"}.get(name, name)
        host = url.split("/")[2]
        print(f"  [{'OK' if ms is not None else 'GAGAL'}]    {label:<13} {host:<26} "
              + (f"{ms:6.1f} ms ({grade(ms)})" if ms is not None else "tidak terjangkau"))

    key = os.environ.get("BINANCE_API_KEY", "").strip()
    secret = os.environ.get("BINANCE_API_SECRET", "").strip()
    from .rounds import DURATIONS, tf_label

    from .assets import info as asset_info

    asset = getattr(args, "aset", "BTC") or "BTC"
    tf = getattr(args, "durasi", "5m") or "5m"
    length = DURATIONS[tf]
    try:
        meta = asset_info(asset)
    except ValueError as exc:
        bad(str(exc))
        return 1
    symbol = meta.symbol
    settings = AutoSettings.from_env(asset, length)
    print("1) Kunci API")
    if not key or not secret:
        bad(f"BINANCE_API_KEY / BINANCE_API_SECRET belum terbaca dari {args.env_file}.")
        for note in diagnose_env_file(args.env_file):
            print(f"          - {note}")
        print(f"          Perbaiki dengan: nano {args.env_file}  (lalu jalankan btc5m-api-cek lagi)")
        return 1
    ok(f"API key terbaca ({mask(key)}), secret terbaca (disembunyikan). Mode auto: {settings.mode}")
    try:
        api = PredictionAPI(key, secret, base_path=os.environ.get("BINANCE_API_BASE") or None)
    except AutoTradeError as exc:
        bad(str(exc))
        return 1
    trader = AutoTrader(api, settings)

    print("2) Akses API & Prediction Wallet")
    try:
        trader.setup()
        ok(f"Prediction wallet: {mask(trader.wallet_address)} (id {mask(trader.wallet_id)})")
    except AutoTradeError as exc:
        bad(str(exc))
        text = str(exc)
        if "451" in text or "restricted location" in text.lower():
            print("          -> Lokasi server VPS ini diblokir Binance. Pindahkan VPS ke negara yang dilayani.")
        elif "-2015" in text or "-2014" in text or "permission" in text.lower():
            print("          -> Cek: izin 'Prediction Trading' aktif di API Management, IP VPS di-whitelist.")
        return 1

    print("3) Saldo per sumber dana")
    try:
        for b in api.balances():
            ok(f"{b.get('accountType')}: {b.get('availableBalanceDisplay')} (aktif: {b.get('enabled')})")
    except AutoTradeError as exc:
        bad(str(exc))
    try:
        limit, room = api.quota()
        if room is not None:
            ok(f"Batas beli harian dari Binance: sisa ${room:,.2f}"
               + (f" dari ${limit:,.2f}" if limit is not None else ""))
    except AutoTradeError as exc:
        print(f"          batas beli harian: tidak terbaca ({exc})")

    clock = ServerClock(BinanceRest())
    clock.sync()
    start, end = round_bounds(clock.now(), length)
    if getattr(args, "daftar", False):
        return _api_daftar(api, length, start, end, zone)
    print(f"4) Mencari market {asset} Naik/Turun {tf_label(length).lower()} untuk ronde {fmt_time(start, zone)} - "
          f"{fmt_time(end, zone)}")
    try:
        cats = api.categories()
        names = []
        for c in cats:
            subs = ", ".join(str(x.get("name")) for x in (c.get("subcategories") or [])[:8])
            names.append(f"{c.get('name')} (id {c.get('id')})" + (f": {subs}" if subs else ""))
        print("          kategori: " + ("; ".join(names) if names else "-"))
    except AutoTradeError as exc:
        print(f"          kategori: error {exc}")
    try:
        rm = trader.market_for_round(start, end)
    except AutoTradeError as exc:
        bad(str(exc))
        return 1
    for line in trader.diag:
        print(f"          {line}")
    if rm is None:
        if tf == "5m":
            var = "BINANCE_PREDICTION_TOPIC_ID" + ("" if asset == "BTC" else f"_{asset}")
        else:
            var = f"BINANCE_PREDICTION_TOPIC_ID_{asset}_{tf.upper()}"
        bad(f"market {asset} {tf_label(length).lower()} ronde ini tidak ditemukan (mungkin belum ada di "
            f"Binance). Kirim seluruh hasil ini ke pengembang, atau isi {var} dengan ID topik "
            f"(dari link Bagikan di app).")
        return 1
    print("5) Market ronde berjalan")
    ok(f"topik {rm.topic_id}: {rm.title} | status trading {rm.trading_status or '-'}")
    ok(f"sumber harga resmi: {rm.price_feed or '-'} | tarif biaya market {rm.fee_rate_bps} bps | "
       f"slippage bawaan market {rm.slippage_bps} bps")
    ours = BinanceRest().strike_for_round(symbol, start, end - start)
    if rm.start_price is not None and meta.relative:
        print(f"  [OK]    target resmi API {rm.start_price:,.2f} (dipakai bot)"
              + (f" | token Binance {symbol} saat mulai {ours:,.2f} (rasio {rm.start_price / ours:.4f}; "
                 "bot memakai gerak token, bukan harganya)" if ours else f" | token {symbol} belum terbaca"))
    elif rm.start_price is not None:
        diff = (ours - rm.start_price) if ours is not None else None
        # Harga resmi wajar selisih sedikit dari perkiraan ini; "BEDA" hanya bila > 0,05% (sama dengan bot).
        status = "OK" if diff is None or abs(diff) <= abs(rm.start_price) * 0.0005 else "BEDA"
        print(f"  [{status}]    target resmi API {rm.start_price:,.2f} (dipakai bot)"
              + (f" | perkiraan bot {ours:,.2f}, selisih {diff:+,.2f}" if diff is not None else ""))
    else:
        print("  [INFO]  target resmi (startPrice) belum tersedia dari API untuk ronde ini.")
    if set(rm.tokens) == {"NAIK", "TURUN"}:
        ok(f"outcome dikenali: NAIK = '{rm.outcome_names['NAIK']}', TURUN = '{rm.outcome_names['TURUN']}'")
    else:
        bad(f"outcome tidak dikenali: {rm.outcome_names or 'kosong'}. Auto-tembak akan menolak order.")
        return 1

    if args.tes_order > 0:
        from .autotrade import run_test_order

        left = end - clock.now()
        last = mid_price(*BinanceRest().book_ticker(symbol))
        ref = (ours or last) if meta.relative else (rm.start_price or ours or last)
        side = args.sisi or ("NAIK" if last >= ref else "TURUN")
        print(f"6) TES ORDER ASLI ${args.tes_order:g} {side} | {asset} {last:,.2f} vs target {ref:,.2f} | "
              f"sisa {left:.0f} dtk")
        if left < 25:
            bad("ronde hampir habis (< 25 detik). Jalankan lagi di awal ronde berikutnya.")
            return 1
        try:
            run_test_order(trader, rm, side, args.tes_order,
                           confirm=lambda prompt: input(prompt).strip().upper() == "YA",
                           slippage_bps=args.slippage)
        except AutoTradeError as exc:
            bad(str(exc))
            return 1
        print("\nSelesai. Hasil ronde & klaim kemenangan otomatis ditangani bot yang sedang berjalan.")
        return 0

    if args.book:
        from .autotrade import parse_book_price, parse_book_size

        left = end - clock.now()
        print(f"6) Order book ronde berjalan (sisa {left:.0f} detik)")
        for side in ("NAIK", "TURUN"):
            try:
                book = api.order_book(rm.vendor, rm.market_id, rm.tokens[side])
            except AutoTradeError as exc:
                bad(f"{side}: {exc}")
                continue
            print(f"   {side} ({rm.outcome_names.get(side)}): kunci data {sorted(book.keys())}")
            for kind in ("asks", "bids"):
                rows = book.get(kind) or []
                print(f"     {kind}: {len(rows)} level")
                total = 0.0
                for row in rows[:6]:
                    p, q = parse_book_price(row.get("price")), parse_book_size(row.get("size"))
                    usdt = (p or 0) * (q or 0)
                    total += usdt
                    print(f"       harga '{row.get('price')}' -> {p if p is None else f'{p:.2%}'} | "
                          f"jumlah '{row.get('size')}' | ±${usdt:,.2f} (kumulatif ${total:,.2f})")
        print("\nSelesai. Tidak ada order yang dipasang.")
        return 0

    if args.quote > 0:
        print(f"6) Quote ${args.quote:g} (TANPA order)")
        last = mid_price(*BinanceRest().book_ticker(symbol))
        ref = (ours or last) if meta.relative else (rm.start_price or ours or last)
        side = "NAIK" if ref <= last else "TURUN"
        try:
            q = api.quote(trader.wallet_address or "", rm.tokens[side], args.quote,
                          settings.slippage_bps, settings.funding_source)
            shares = from_wei(q.get("amountOut"))
            min_shares = from_wei(q.get("minReceive")) or shares
            if shares:
                ok(f"{side}: bayar ${args.quote:g} -> {shares:.4f} lembar (harga {args.quote / shares:.2%}; "
                   f"terburuk {args.quote / min_shares:.2%}); biaya {from_wei(q.get('feeAmount')) or 0:.4f} USDT")
            else:
                bad(f"quote tanpa amountOut: {sorted(q.keys())}")
        except AutoTradeError as exc:
            bad(str(exc))
    print("\nSelesai. Tidak ada order yang dipasang.")
    return 0


def _api_daftar(api, length: int, start: int, end: int, zone) -> int:
    """Daftar semua market Naik/Turun berdurasi ``length`` yang ada di API sekarang."""
    from .assets import KNOWN, NO_SOURCE
    from .autotrade import (AutoTradeError, is_asset_topic, is_duration_topic, parse_round_market,
                            topic_window)
    from .rounds import tf_label

    print(f"4) Daftar market Naik/Turun {tf_label(length).lower()} di API")
    seen: dict[int, dict] = {}
    for order in ("ASC", "DESC"):
        offset = 0
        for _ in range(6):
            try:
                topics, more = api.list_markets("END_DATE", order, offset=offset, limit=100)
            except AutoTradeError as exc:
                print(f"  [GAGAL] daftar market: {exc}")
                break
            for t in topics:
                if t.get("marketTopicId") is not None and is_duration_topic(t, length):
                    seen.setdefault(int(t["marketTopicId"]), t)
            offset += len(topics)
            if not more or not topics:
                break
    series: dict[str, dict] = {}
    for t in seen.values():
        name = next((a for a in KNOWN if is_asset_topic(t, a)), None)
        title = str(t.get("title") or "")
        key = name or (title.split()[0].upper() if title.split() else "?")
        s0, _ = topic_window(t)
        cur = series.get(key)
        if cur is None or abs((s0 or 0) - start) < abs((topic_window(cur)[0] or 0) - start):
            series[key] = t
    if not series:
        print("  [INFO]  tidak ada market berdurasi ini di daftar API saat ini (pasar tutup?)")
        return 0
    print(f"  {'Aset':<9} {'Bot':<22} {'Sumber harga resmi':<28} Judul")
    for key in sorted(series):
        t = series[key]
        try:
            rm = parse_round_market(api.detail(int(t["marketTopicId"])), int(t["marketTopicId"]))
            feed = rm.price_feed or "-"
        except AutoTradeError as exc:
            feed = f"error {exc}"[:28]
        if key in KNOWN:
            bot = f"didukung ({KNOWN[key].symbol})"
        elif key in NO_SOURCE:
            bot = "tidak (tanpa token)"
        else:
            bot = f"coba BOT_SAHAM={key}"
        print(f"  {key:<9} {bot:<22} {feed:<28} {str(t.get('title') or '')[:50]}")
    print("\nSelesai. Tidak ada order yang dipasang.")
    return 0


def _telegram_sample_summary(offset: int | None, now: float) -> tuple[dict, bool]:
    """Ringkasan akun untuk pesan tes Telegram: data uang asli di ./data bila ada, selain itu contoh."""
    import os
    import time

    from .ledger import Ledger

    data_dir = os.path.abspath("data")
    if all(os.path.exists(os.path.join(data_dir, f)) for f in ("taruhan.csv", "mulai.json")):
        try:
            summary = Ledger(data_dir).summary(offset, now=time.time())
            if summary.get("bets_total"):
                return summary, True
        except (OSError, ValueError, KeyError):
            pass
    coin = {"bets": 0, "wins": 0, "losses": 0, "pnl_today": 0.0, "pnl_total": 0.0, "open_amount": 0.0}
    by_asset = {"BTC": {**coin, "bets": 31, "wins": 30, "losses": 1, "pnl_today": 18.55, "pnl_total": 168.41},
                "ETH": {**coin, "bets": 21, "wins": 19, "losses": 2, "pnl_today": 9.87, "pnl_total": 59.16},
                "BNB": {**coin, "bets": 46, "wins": 31, "losses": 15, "pnl_today": -2.44, "pnl_total": -1.19},
                "XAU": {**coin, "bets": 3, "wins": 2, "losses": 1, "pnl_today": -2.0, "pnl_total": 7.52},
                "NVDA": {**coin, "bets": 1, "wins": 1, "pnl_total": 0.82}}
    return {"balance": 334.72, "pnl_today": 23.98, "pnl_total": 234.72, "wins": 83, "losses": 19, "roi": 0.21,
            "live_since": now - 8 * 86400, "live_for": 8 * 86400 + 1380, "settings": {"modal_awal": 100.0},
            "by_asset": by_asset}, False


def _telegram_tes(args: argparse.Namespace, zone) -> int:
    import time as _time

    from .telegram import Telegram

    offset = None
    if zone is not None:
        delta = zone.utcoffset(None)
        offset = int(delta.total_seconds() // 60) if delta is not None else None
    tg = Telegram.from_env(offset)
    if tg is None:
        print("[GAGAL] TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID belum terbaca.")
        for note in diagnose_env_file(args.env_file, ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID")):
            print(f"        - {note}")
        print(f"        Perbaiki dengan: nano {args.env_file}")
        return 1
    now = int(_time.time()) // 300 * 300
    summary, real = _telegram_sample_summary(offset, now)
    win = {"status": "MENANG", "sisi": "NAIK", "ronde_mulai_epoch": now, "jumlah": 19.49,
           "untuk_dimenangkan": 25.17, "pnl": 5.68, "target": 60007.68, "harga_akhir": 60054.69}
    loss = {"status": "KALAH", "sisi": "TURUN", "ronde_mulai_epoch": now, "jumlah": 20.0,
            "untuk_dimenangkan": 26.0, "pnl": -20.0, "target": 60007.68, "harga_akhir": 60012.10}
    sold = {"sisi": "NAIK", "ronde_mulai_epoch": now, "jumlah": 1.0, "hasil_jual": 1.11, "pnl": 0.11,
            "waktu": now + 200.0, "waktu_jual": now + 231.0}
    samples = [
        tg.fmt_buy("NAIK", now, now + 300, 19.49, 25.17, 0.883, 0.093, 58, 60044.33, 60007.68,
                   summary=summary),
        tg.fmt_sell(sold, summary),
        tg.fmt_result(win, summary),
        tg.fmt_result(loss, summary, cooldown_minutes=30),
    ]
    note = ("contoh taruhan; saldo, total PnL &amp; ringkasan koin = data asli Anda" if real
            else "contoh tampilan")
    ok_all = True
    for i, text in enumerate(samples, 1):
        ok, err = tg.send_sync(f"🧪 <b>TES</b> ({note})\n" + text)
        print(f"  pesan {i}: " + ("[OK] terkirim" if ok else f"[GAGAL] {err}"))
        ok_all &= ok
    if not ok_all:
        print("  Cek: token benar? Sudah menekan Start di bot Telegram Anda? chat id benar (angka)?")
    else:
        print("\n  Berhasil. PENTING: restart bot supaya notifikasi aktif:  systemctl restart btc5m-bot")
    return 0 if ok_all else 1


def _read_order_rows(path: str) -> list[dict]:
    import csv

    with open(path, newline="", encoding="utf-8") as fh:
        return [r for r in csv.DictReader(fh) if r.get("hasil")]


def _order_time(row: dict) -> float:
    try:
        return float(row.get("waktu") or 0)
    except ValueError:
        return 0.0
