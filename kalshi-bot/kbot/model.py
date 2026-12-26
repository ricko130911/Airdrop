"""Model harga wajar: peluang rata-rata 60 detik terakhir BRTI >= target.

Harga dianggap gerak acak tanpa arah. Pasar selesai pada RATA-RATA 60 detik
terakhir, bukan harga terakhir, jadi variansnya lebih kecil dari opsi biasa.
"""
import math

AVG = 60.0  # panjang jendela rata-rata penyelesaian (detik)
EPS = 1e-4


def clamp(p, eps=EPS):
    return min(1 - eps, max(eps, p))


def logit(p):
    p = clamp(p)
    return math.log(p / (1 - p))


def sigmoid(x):
    if x >= 0:
        return 1 / (1 + math.exp(-min(x, 700)))
    e = math.exp(max(x, -700))
    return e / (1 + e)


def norm_cdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2))


def eff_seconds(t_left):
    """Varians efektif (dalam detik gerak acak) dari rata-rata penyelesaian."""
    if t_left <= 0:
        return 0.0
    if t_left >= AVG:
        return (t_left - AVG) + AVG / 3
    return t_left ** 3 / (3 * AVG ** 2)


def outlook(spot, sigma, t_left, avg_so_far=None, avg60=True):
    """(perkiraan harga penyelesaian, simpangan bakunya).

    sigma = volatilitas per akar-detik (log-return). avg_so_far: rata-rata
    harga sejak 60 detik terakhir dimulai; hanya dipakai kalau t_left < 60.
    avg60=False: pasar selesai di harga penutupan (komoditas, indeks, forex),
    bukan rata-rata 60 detik.
    """
    mean = spot
    if avg60 and t_left < AVG and avg_so_far is not None:
        t = max(0.0, t_left)
        mean = (avg_so_far * (AVG - t) + spot * t) / AVG
    secs = eff_seconds(t_left) if avg60 else max(0.0, t_left)
    return mean, spot * sigma * math.sqrt(secs)


def fair_prob(spot, strike, sigma, t_left, avg_so_far=None, avg60=True):
    """Peluang UP: seberapa mungkin harga penyelesaian >= target."""
    mean, sd = outlook(spot, sigma, t_left, avg_so_far, avg60)
    if sd <= 0:
        return 1.0 if mean >= strike else 0.0
    return norm_cdf((mean - strike) / sd)


class Vol:
    """Volatilitas EWMA cepat + lambat dari return 1 menit."""

    def __init__(self, fast=10, slow=240, mix=0.7):
        self.af = 1 - 0.5 ** (1 / fast)
        self.as_ = 1 - 0.5 ** (1 / slow)
        self.mix = mix
        self.vf = self.vs = None
        self.last = None

    def add_close(self, price):
        if self.last:
            r2 = math.log(price / self.last) ** 2
            self.vf = r2 if self.vf is None else self.vf + self.af * (r2 - self.vf)
            self.vs = r2 if self.vs is None else self.vs + self.as_ * (r2 - self.vs)
        self.last = price

    @property
    def sigma(self):
        """Per akar-detik; None sebelum ada data."""
        if self.vf is None:
            return None
        v = self.mix * self.vf + (1 - self.mix) * self.vs
        return max(math.sqrt(v / 60), 1e-6)


def logloss(p, y):
    return -math.log(clamp(p if y else 1 - p))
