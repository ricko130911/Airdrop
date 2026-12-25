"""Pengaturan bot: bawaan di sini, ditimpa oleh config.env, lalu oleh variabel lingkungan."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass
class Config:
    modal: float = 100.0         # saldo awal (USDT), dasar ukuran order dan batas rugi
    biaya_taker: float = 2.5     # % dari nilai order
    margin: float = 4.0          # jarak aman dari harga wajar (sen)
    kelly: float = 0.25          # bagian dari ukuran Kelly penuh
    maks_persen: float = 5.0     # taruhan terbesar per ronde (% saldo)
    harga_min: float = 5.0       # tidak membeli di bawah harga ini (sen)
    harga_maks: float = 95.0     # tidak membeli di atas harga ini (sen)
    sisa_min: int = 30           # batas akhir memasang order (sisa detik)
    rugi_harian: float = 10.0    # berhenti hari itu setelah rugi sekian % dari modal
    alarm: float = 75.0          # kirim sinyal saat peluang satu sisi mencapai % ini
    zona: float = 7.0            # selisih jam dari UTC: WIB 7, WITA 8, WIT 9
    sumber: str = "auto"         # auto, binance, atau mexc
    telegram_token: str = ""
    telegram_chat_id: str = ""


LIMITS = {
    "modal": (1, 1e9), "biaya_taker": (0, 50), "margin": (0, 50), "kelly": (0.01, 1),
    "maks_persen": (0.1, 100), "harga_min": (0.1, 99), "harga_maks": (1, 99.9),
    "sisa_min": (0, 290), "rugi_harian": (0.1, 100), "alarm": (50, 100), "zona": (-12, 14),
}


class ConfigError(ValueError):
    pass


def read_env_file(path: str) -> dict[str, str]:
    values = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as file:
            for line in file:
                line = line.split("#", 1)[0].strip()
                if "=" in line:
                    key, value = line.split("=", 1)
                    values[key.strip().upper()] = value.strip().strip("\"'")
    return values


def save(path: str, values: dict[str, str]) -> None:
    """Ganti nilai tertentu tanpa menyentuh baris lain. Berkasnya hanya bisa dibaca pemiliknya."""
    lines = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as file:
            lines = [line.rstrip("\n") for line in file if line.split("=", 1)[0].strip().upper() not in values]
    lines += [f"{key}={value}" for key, value in values.items()]
    with open(path, "w", encoding="utf-8", opener=lambda name, flags: os.open(name, flags, 0o600)) as file:
        file.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)


def load(path: str, environ=os.environ) -> Config:
    config = Config()
    values = read_env_file(path)
    for name, default in vars(config).copy().items():
        text = environ.get(name.upper(), values.get(name.upper(), ""))
        if text == "":
            continue
        if isinstance(default, str):
            setattr(config, name, text)
            continue
        try:
            number = type(default)(float(text.replace(",", ".")))
        except ValueError:
            raise ConfigError(f"{name.upper()} harus berupa angka, bukan '{text}'") from None
        low, high = LIMITS[name]
        if not low <= number <= high:
            raise ConfigError(f"{name.upper()} harus antara {low:g} dan {high:g}, bukan {text}")
        setattr(config, name, number)
    config.sumber = config.sumber.lower()
    if config.sumber not in ("auto", "binance", "mexc"):
        raise ConfigError("SUMBER harus auto, binance, atau mexc")
    if config.harga_min >= config.harga_maks:
        raise ConfigError("HARGA_MIN harus lebih kecil dari HARGA_MAKS")
    return config
