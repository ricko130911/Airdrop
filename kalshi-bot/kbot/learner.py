"""Mesin belajar online: regresi logistik Bayesian (filter Kalman).

Titik awalnya PERSIS harga pasar. Bobot hanya bergeser menjauhi pasar kalau
hasil nyata membuktikan pasar salah. Jadi bot tidak pernah mengaku lebih pintar
dari pasar tanpa bukti.
"""
import math

from .model import logit, sigmoid

NAMES = ["pasar", "model-pasar", "momentum", "bias", "beda*waktu"]
PRIOR_W = [1.0, 0.0, 0.0, 0.0, 0.0]
PRIOR_SD = [0.10, 0.25, 0.10, 0.05, 0.20]


def features(p_market, p_model, momentum, t_left):
    lm = logit(p_market)
    d = max(-2.0, min(2.0, logit(p_model) - lm))
    m = max(-3.0, min(3.0, momentum))
    return [lm, d, m, 1.0, d * (t_left / 900.0)]


class Learner:
    def __init__(self, state=None):
        n = len(PRIOR_W)
        self.w = list(PRIOR_W)
        self.P = [[PRIOR_SD[i] ** 2 if i == j else 0.0 for j in range(n)]
                  for i in range(n)]
        self.n = 0
        if state and len(state["w"]) == n:
            self.w, self.P, self.n = state["w"], state["P"], state["n"]

    def state(self):
        return {"w": self.w, "P": self.P, "n": self.n}

    def _px(self, x):
        return [sum(a * b for a, b in zip(row, x)) for row in self.P]

    def predict(self, x):
        """(peluang UP, simpangan baku logit = seberapa ragu bobotnya)."""
        z = sum(a * b for a, b in zip(self.w, x))
        var = sum(a * b for a, b in zip(x, self._px(x)))
        return sigmoid(z), math.sqrt(max(var, 0.0))

    def learn_market(self, xs, y):
        """Satu pasar selesai. xs = semua fitur yang dicatat di pasar itu.

        Tiap pasar hanya punya SATU hasil, jadi total bobotnya 1 berapa pun
        jumlah catatannya.
        """
        if not xs:
            return
        share = 1.0 / len(xs)
        n = len(self.w)
        # Lupa pelan-pelan (tak lebih lebar dari prior) agar ikut perubahan pasar.
        for i in range(n):
            add = PRIOR_SD[i] ** 2 * 2e-4
            self.P[i][i] = min(PRIOR_SD[i] ** 2, self.P[i][i] + add)
        for x in xs:
            p, _ = self.predict(x)
            h = max(p * (1 - p), 1e-4) * share
            px = self._px(x)
            s = 1 + h * sum(a * b for a, b in zip(x, px))
            g = share * (y - p) / s
            for i in range(n):
                self.w[i] += px[i] * g
            for i in range(n):
                for j in range(n):
                    self.P[i][j] -= h * px[i] * px[j] / s
        self.n += 1
