"""Pengaturan dari file .env (lihat .env.example)."""
import os
from dataclasses import dataclass, field, fields
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    mode: str = "paper"            # paper | live
    key_id: str = ""
    key_path: str = ""
    only: str = ""                 # mis. "BTC,ETH"; kosong = semua pasar
    tz: str = "Asia/Jakarta"
    web_port: int = 8088           # 0 = matikan website
    web_saldo: int = 0             # 1 = saldo asli juga tampil di website
    stream: int = 1                # 1 = WebSocket (butuh API key), 0 = REST
    live_every: float = 15.0       # detik antar ambil TWAP per pasar
    data_dir: str = str(BASE / "data")
    paper_balance: float = 100.0   # saldo simulasi
    martingale: float = 0.5        # martingale: untung minimal per ronde; 0 = mati
    # Ukuran posisi
    kelly: float = 0.25            # pecahan Kelly
    max_trade_usd: float = 10.0    # modal maksimum per pasar
    max_trade_pct: float = 0.02    # dan maksimum % saldo per pasar
    daily_loss_usd: float = 30.0   # rugi hari ini mencapai ini -> berhenti
    # Syarat masuk
    min_edge: float = 0.01         # untung harapan minimum per kontrak ($)
    doubt: float = 0.0             # potong peluang sebesar N simpangan baku
    max_spread: float = 0.03
    min_price: float = 0.05
    max_price: float = 0.95
    min_sure: float = 0.0          # peluang menang minimum menurut bot
    slip: float = 1.0              # batas order: sekian di atas harga sekarang
    min_left: int = 45             # detik sebelum tutup
    max_left: int = 840
    # Gerbang uang asli
    gate_trades: int = 100
    gate_t: float = 3.0            # ketat: banyak pasar diuji sekaligus
    # Uji uang asli kecil, dinyalakan dengan `kbot asli`
    trial_usd: float = 0.0         # rugi total paling banyak segini; 0 = mati
    trial_from: float = 0.0        # dihitung sejak detik ini
    trial_now: int = 0             # 1 = beli tanpa menunggu simulasi
    trial_bet: float = 0.0         # >0 = mode yakin: modal per ronde
    trial_sure: float = 0.0        # batas yakinnya; 0 = bawaan
    trial_grow: int = 0            # 1 = modalnya ikut naik dan turun
    trial_five: float = 0.0        # >0 = modal per pembelian di pasar 5 menit
    trial_mid: float = 0.0         # >0 = modal per pembelian mode tengah
    trial_main: int = 1            # 0 = uang asli hanya di dua jalur di atas
    # Martingale dengan uang asli, dinyalakan dengan `kbot asli martingale`
    martingale_usd: float = 0.0    # rugi paling banyak segini; 0 = uang mainan
    martingale_from: float = 0.0   # dihitung sejak detik ini
    martingale_stop: float = 0.0   # berhenti sesudah untung segini; 0 = terus
    # Kabar ke bot Telegram, dipasang dengan `kbot telegram`. Tokennya rahasia:
    # tidak ikut kalau pengaturan ini dicetak.
    telegram_token: str = field(default="", repr=False)
    telegram_chat: str = ""

    @property
    def flips(self):
        """Martingale memakai uang asli?"""
        return (self.mode == "live" and self.martingale_usd > 0
                and self.martingale > 0)

    @property
    def full(self):
        """Uang asli penuh: semua pasar, sesudah gerbang bukti terbuka?"""
        return (self.mode == "live" and self.trial_usd <= 0
                and self.martingale_usd <= 0)

    @property
    def real(self):
        """Ada cara yang memakai uang asli?

        Selama ada, website dan dasbor hanya menampilkan hasil uang asli.
        """
        return (self.flips or self.full
                or self.mode == "live" and self.trial_usd > 0)

    @property
    def alone(self):
        """Hanya martingale yang memakai uang asli?"""
        return self.flips and self.trial_usd <= 0


def load(path=None):
    path = Path(path or BASE / ".env")
    env = {}
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.split(" #")[0].strip().strip("\"'")
    c = Config()
    for f in fields(Config):
        v = os.environ.get("KBOT_" + f.name.upper(), env.get(f.name.upper()))
        if v in (None, ""):
            continue
        t = type(getattr(c, f.name))
        setattr(c, f.name, t(v))
    c.mode = c.mode.lower()
    if c.mode not in ("paper", "live"):
        raise SystemExit("MODE harus 'paper' atau 'live'")
    if c.mode == "live" and not (c.key_id and c.key_path):
        raise SystemExit("MODE=live butuh KEY_ID dan KEY_PATH")
    if not (0 < c.kelly <= 1 and 0 < c.max_trade_pct <= 1
            and c.max_trade_usd > 0 and c.daily_loss_usd > 0):
        raise SystemExit("Batas risiko di .env tidak masuk akal")
    return c
