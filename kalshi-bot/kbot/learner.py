"""Otak bot: satu untuk semua koin, belajar terus, mulai PERSIS dari harga pasar.

Tebakan = harga pasar + koreksi. Koreksinya dipelajari lewat dua jalan, lalu
dirata-rata:
  menit : dari gerak harga pasar sampai catatan berikutnya (umpan balik cepat);
  hasil : dari hasil akhir tiap pasar (lambat, tapi itulah kebenarannya).
Tanpa bukti koreksinya nol, jadi bot tidak pernah mengaku lebih pintar dari
pasar tanpa alasan.
"""
import math
from copy import deepcopy
from statistics import NormalDist

from .model import clamp, logit, sigmoid

# Fitur: pasar, model-pasar, momentum, tetap, (model-pasar)*waktu, arus.
SD = [0.05, 0.125, 0.05, 0.025, 0.10, 0.05]  # seberapa jauh koreksi masuk akal
K = len(SD)
SCALE_SD = 0.15
FORGET = 2e-4     # per ronde: separuh pelajaran lama pudar dalam ~36 hari
RHO = 0.5         # koin bergerak mirip, jadi 9 koin bukan 9 bukti terpisah
NOISE = 0.0075    # getaran harga pasar yang bukan informasi
NORMAL = NormalDist()
# Koreksi yang mudah dibaca. Percaya pada model berubah menurut sisa waktu,
# jadi ditampilkan di awal dan di akhir ronde.
BELIEFS = {"pasar": [1, 0, 0, 0, 0, 0], "model_awal": [0, 1, 0, 0, 1, 0],
           "model_akhir": [0, 1, 0, 0, 0, 0], "momentum": [0, 0, 1, 0, 0, 0],
           "kebiasaan": [0, 0, 0, 1, 0, 0], "arus": [0, 0, 0, 0, 0, 1]}


def features(p_market, p_model, momentum, t_left, flow=0.0):
    lm = logit(p_market)
    d = max(-2.0, min(2.0, logit(p_model) - lm))
    m = max(-3.0, min(3.0, momentum))
    return [lm, d, m, 1.0, d * (t_left / 900.0), flow]


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def apply(M, v):
    return [dot(row, v) for row in M]


def diag(vals):
    return [[v if i == j else 0.0 for j in range(K)] for i, v in enumerate(vals)]


def inverse(M):
    """Kebalikan matriks kecil (eliminasi Gauss dengan pivot)."""
    n = len(M)
    a = [list(r) + [float(i == j) for j in range(n)] for i, r in enumerate(M)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(a[r][c]))
        a[c], a[p] = a[p], a[c]
        d = a[c][c]
        a[c] = [v / d for v in a[c]]
        for r in range(n):
            if r != c and a[r][c]:
                f = a[r][c]
                a[r] = [v - f * w for v, w in zip(a[r], a[c])]
    return [r[n:] for r in a]


class Learner:
    def __init__(self, state=None):
        prior = [1 / s ** 2 for s in SD]
        # Jalan "hasil": regresi logistik Bayesian (filter Kalman).
        self.w, self.P = [0.0] * K, diag([s ** 2 for s in SD])
        # Jalan "menit": selisih waktu (LSTD), A * v = b.
        self.A, self.B, self.b = diag(prior), diag(prior), [0.0] * K
        # Skala gerak: 1 = volatilitas apa adanya, 1,2 = bergerak 1/1,2-nya.
        self.scale, self.scale_var = 1.0, SCALE_SD ** 2
        self.n = self.steps = 0  # pasar selesai, pelajaran per menit
        if state and len(state.get("w", [])) == K:
            for k, v in state.items():
                setattr(self, k, deepcopy(v))
        self._mix()

    def state(self):
        return {k: getattr(self, k) for k in (
            "w", "P", "A", "B", "b", "scale", "scale_var", "n", "steps")}

    def _mix(self):
        """Rata-rata kedua jalan -> koreksi `t` dan keraguannya `C`."""
        inv = inverse(self.A)
        v = apply(inv, self.b)
        half = [apply(inv, col) for col in zip(*self.B)]       # (A^-1 B)^T
        cov = [apply(inv, col) for col in zip(*half)]          # A^-1 B A^-T
        self.t = [(a + b) / 2 for a, b in zip(self.w, v)]
        self.C = [[(self.P[i][j] + cov[i][j]) / 2 for j in range(K)]
                  for i in range(K)]

    # --- menebak ---
    def predict(self, x):
        """(peluang UP, simpangan baku logit = seberapa ragu koreksinya)."""
        var = dot(x, apply(self.C, x))
        return sigmoid(x[0] + dot(self.t, x)), math.sqrt(max(var, 0.0))

    def explain(self, x):
        """Dorongan [pasar, model, momentum, kebiasaan, arus] pada harga pasar.

        Dihitung berurutan, jadi jumlahnya PERSIS tebakan bot - harga pasar.
        """
        t, z = self.t, x[0]
        p, out = sigmoid(z), []
        for dz in (t[0] * x[0], t[1] * x[1] + t[4] * x[4], t[2] * x[2],
                   t[3] * x[3], t[5] * x[5]):
            z += dz
            q = sigmoid(z)
            out.append(q - p)
            p = q
        return out

    def beliefs(self):
        """Isi otak: {nama: [koreksi sekarang, keraguannya]}; awalnya 0."""
        return {k: [dot(v, self.t), math.sqrt(max(dot(v, apply(self.C, v)), 0))]
                for k, v in BELIEFS.items()}

    # --- belajar ---
    def _lesson(self, x, after, x_after, var, peers):
        """Pasar bergerak dari sigmoid(x[0]) ke `after`: apakah sudah diduga?"""
        m = sigmoid(x[0])
        g = [m * (1 - m) * v for v in x]
        nxt = [0.0] * K
        if x_after:
            nxt = [after * (1 - after) * v for v in x_after]
        w = 1 / (1 + (peers - 1) * RHO) / (var + NOISE ** 2)
        for i in range(K):
            self.b[i] += w * g[i] * (after - m)
            for j in range(K):
                self.A[i][j] += w * g[i] * (g[j] - nxt[j])
                self.B[i][j] += w * g[i] * g[j]

    def learn_move(self, a, b, peers=1):
        """Pelajaran tiap menit. a, b = (fitur, detik gerak yang tersisa)."""
        (x, secs), (x2, secs2) = a, b
        if secs <= secs2:
            return
        z = NORMAL.inv_cdf(clamp(sigmoid(x[0]), 1e-3))
        swing = math.exp(-z * z) / (2 * math.pi)
        self._lesson(x, sigmoid(x2[0]), x2, swing * (secs - secs2) / secs, peers)
        self.steps += 1
        self._mix()

    def learn_end(self, xs, models, y, peers=1):
        """Pasar selesai (y = 1 kalau UP). xs, models: semua catatannya.

        Tiap pasar hanya punya SATU hasil, jadi total bobotnya 1 berapa pun
        jumlah catatannya; koin lain di ronde yang sama mengurangi bobot itu.
        """
        if not xs:
            return
        share = 1 / (1 + (peers - 1) * RHO) / len(xs)
        fade = FORGET / peers
        self._learn_scale(models, y, share, fade)
        for i in range(K):
            top = SD[i] ** 2
            self.P[i][i] = min(top, self.P[i][i] + top * fade)
            self.b[i] *= 1 - fade
            for j in range(K):
                base = fade / top if i == j else 0.0
                self.A[i][j] = (1 - fade) * self.A[i][j] + base
                self.B[i][j] = (1 - fade) * self.B[i][j] + base
        for x in xs:
            p = sigmoid(x[0] + dot(self.w, x))
            h = max(p * (1 - p), 1e-4) * share
            px = apply(self.P, x)
            s = 1 + h * dot(x, px)
            g = share * (y - p) / s
            for i in range(K):
                self.w[i] += px[i] * g
                for j in range(K):
                    self.P[i][j] -= h * px[i] * px[j] / s
        m = sigmoid(xs[-1][0])
        self._lesson(xs[-1], float(y), None, m * (1 - m), peers)
        self.n += 1
        self._mix()

    def _learn_scale(self, models, y, share, fade):
        """Apakah harga biasanya bergerak sejauh yang dikira model?"""
        top = SCALE_SD ** 2
        info, pull = 1 / min(top, self.scale_var + top * fade), 0.0
        for p in models:
            p = clamp(p, 1e-3)
            q = NORMAL.inv_cdf(p)
            d = NORMAL.pdf(q) * q / self.scale
            info += share * d * d / (p * (1 - p))
            pull += share * d * (y - p) / (p * (1 - p))
        self.scale = min(2.0, max(0.5, self.scale + pull / info))
        self.scale_var = 1 / info


class Score:
    """Skor kumulatif lawan harga pasar; tetap ringkas selama apa pun jalan.

    Tiap pasar bernilai 100 x (logloss pasar - logloss bot): positif kalau
    tebakan bot lebih dekat ke hasil. Garis naik = lebih tepat dari pasar.
    """
    MAX = 160

    def __init__(self, state=None):
        s = state or {}
        self.n, self.step = s.get("n", 0), s.get("step", 1)
        self.total, self.sq = s.get("total", 0.0), s.get("sq", 0.0)
        self.pts = list(s.get("pts", []))  # skor setiap `step` pasar

    def state(self):
        return {"n": self.n, "step": self.step, "total": round(self.total, 4),
                "sq": round(self.sq, 4), "pts": self.pts}

    def add(self, v):
        self.n += 1
        self.total += v
        self.sq += v * v
        if self.n % self.step == 0:
            self.pts.append(round(self.total, 2))
        if len(self.pts) > self.MAX:
            self.pts = self.pts[1::2]
            self.step *= 2

    @property
    def t(self):
        """Kekuatan bukti; sama dengan tstat() dari semua nilainya."""
        if self.n < 2:
            return 0.0
        m = self.total / self.n
        var = (self.sq - self.n * m * m) / (self.n - 1)
        return m / math.sqrt(var / self.n) if var > 0 else 0.0
