"""Bot sinyal untuk market prediksi "BTC Naik atau Turun dalam 5 menit".

Bot menghitung peluang (probabilitas) harga BTC berakhir di atas atau di bawah
"Harga yang Perlu Dikalahkan" berdasarkan jarak harga saat ini ke target,
sisa waktu, dan volatilitas terkini. Di detik-detik terakhir ronde, bot hanya
memberi sinyal "TEMBAK" jika peluangnya sangat tinggi.

Tidak ada bot yang bisa menjamin menang 100%.
"""

__version__ = "0.1.0"
