# omenx-arb-bot

Bot arbitrase "beli Up dan Down sekaligus" untuk pasar prediksi gaya OmenX.
Bot **hanya** mengeksekusi jika profit **terjamin** setelah semua biaya,
apa pun hasil akhirnya (Up atau Down).

## Kesimpulan penting dulu

Di pasar OmenX yang harganya ditentukan model (BTC Up/Down 30 detik dsb.),
**membeli Up + Down bersamaan selalu rugi sekitar 2,8%**, di harga berapa pun:

| Up | Down | Modal | Kembali minimal | Profit |
|---|---|---|---|---|
| 40¢ | 60¢ | $83,63 | $81,30 | −$2,33 (−2,79%) |
| 50¢ | 50¢ | $99,94 | $97,06 | −$2,88 (−2,88%) |
| 60¢ | 40¢ | $83,63 | $81,30 | −$2,33 (−2,79%) |

Penyebabnya:

1. **Up + Down = $1,00 persis.** Tidak ada selisih harga yang bisa diambil.
2. **Biaya masuk 0,4%** dari stake, di kedua sisi.
3. **Potongan 5% dari profit** pada sisi yang menang.
4. **Strike berbeda.** Tiap order dihitung dari harga indeks saat order itu
   masuk. Dua order "bersamaan" bisa dapat harga pembuka yang berbeda,
   sehingga keduanya bisa kalah.

Agar hedge untung, harga harus **Up + Down < 97,05¢** (pada harga seimbang).
Ini hanya mungkin di venue berbasis orderbook, tempat Up dan Down dijual oleh
penjual yang berbeda, dan hanya saat harganya terdislokasi.

Model biaya ini mereproduksi persis contoh resmi yang dipublikasikan:
$50 di Up @ 53¢ → biaya $0,20 → payout $93,96 → potongan $2,20 → bersih $91,76
(lihat `tests/test_fees_arb.py`).

## Cara pakai

Butuh Python 3.10+. Tidak ada dependensi selain pytest untuk tes.

```bash
cd omenx-arb-bot

# Hitung hedge untuk satu pasang harga (Down default = 1 - Up, seperti OmenX)
python -m omenx_arb calc --up 0.53
python -m omenx_arb calc --up 0.45 --down 0.47 --budget 100   # contoh harga terdislokasi

# Tabel rugi/untung di seluruh rentang harga OmenX 40-60¢
python -m omenx_arb table

# Simulasi bot (paper trading, tanpa uang sungguhan)
python -m omenx_arb simulate --venue omenx            # bot aman: 0 trade
python -m omenx_arb simulate --venue omenx --naive    # strategi naif: rugi terus
python -m omenx_arb simulate --venue orderbook -v     # venue hipotetis dengan dislokasi harga

# Tes
python -m pytest -q
```

Contoh hasil simulasi, 2000 langkah, seed 1:

| Skenario | Hedge | PnL |
|---|---|---|
| OmenX, bot aman | 0 | $0 (bot tidak pernah masuk) |
| OmenX, naif (selalu beli dua sisi) | 2000 | **−$5.678** dari modal $191.229 |
| Orderbook hipotetis, bot aman | 8 | +$41,93, lalu berhenti karena 1 order hanya terisi satu sisi |

## Cara kerja bot

```
quote (harga Up, harga Down, likuiditas)
  → plan_hedge(): bagi stake agar payout Up-menang = payout Down-menang
  → lolos filter? (profit terjamin ≥ min_profit dan ROI ≥ min_roi)
  → kirim order Up & Down BERSAMAAN (2 thread) dengan limit harga = harga quote
  → kedua sisi terisi?   ya   → hedged
                          satu → UNHEDGED → bot berhenti (kill switch)
                          tidak→ rejected
  → cek strike: kalau harga pembuka kedua sisi beda → peringatan
```

Pengaman bawaan:

- `dry_run=True` secara default: hanya mencatat rencana, tidak mengirim order.
- Stake per order dibatasi $2–$50, sesuai chip OmenX.
- Limit harga per sisi: order ditolak jika harga bergerak lebih buruk.
- Kill switch saat hanya satu sisi yang terisi.
- `max_trades` untuk membatasi jumlah trade.

## Struktur

```
omenx_arb/
  fees.py      model biaya OmenX (0,4% masuk, 5% dari profit, pembulatan sen)
  arb.py       matematika hedge: plan_hedge, edge_ratio, break_even_price_sum
  exchange.py  interface Exchange + OmenXLiveExchange (placeholder)
  paper.py     exchange simulasi: PaperModelExchange (meniru OmenX),
               PaperOrderbookExchange (venue hipotetis)
  bot.py       ArbBot + BotConfig
  sim.py       menjalankan bot di paper exchange dan menyelesaikan posisi
  __main__.py  CLI
```

## Live trading di OmenX

Belum bisa. Per Desember 2026, OmenX belum mempublikasikan API trading, SDK,
atau alamat kontrak. Untuk menyambungkan bot ke OmenX, isi tiga method di
`OmenXLiveExchange` (`market_ids`, `quote`, `buy`) berdasarkan dokumentasi
API atau request yang direkam dari web app-nya. Logika bot tidak perlu diubah.

Meski sudah tersambung, bot ini **tidak akan pernah trading di pasar 30 detik
OmenX** karena harganya tidak pernah memenuhi syarat. Bot baru berguna jika
OmenX (atau venue lain) punya pasar orderbook dengan Up + Down < 97,05¢.

## Asumsi yang belum terverifikasi

- Biaya, rentang harga 40–60¢, dan aturan Up + Down = $1,00 diambil dari
  liputan media (Nov 2026), bukan dari dokumentasi resmi.
- Aturan seri (harga tutup = harga buka) belum dipublikasikan. Simulasi
  menganggapnya kalah.
- Satu review menyebut biaya maker 0,20% / taker 0,40% untuk produk OmenX
  yang lebih luas. Model biaya bisa diubah lewat `FeeModel(entry_fee=..., win_commission=...)`.

Ini bukan nasihat keuangan. Uji dengan `dry_run` dan nominal kecil dulu.
