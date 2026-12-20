"""Dua-Sisi: hold UP and DOWN of the same market together, so that a pair, which
always pays $1 (1 + 0, or 0.5 + 0.5 on a 50-50), costs less than that. Two ways,
one per account (paper only: no order is ever sent):

- TAKER buys both sides at once at the asks, only when ask UP + ask DOWN + both
  taker fees is at most ``pair_max`` (default 99¢: at least 1¢ per pair). Each leg
  is an order like any other: it reaches the book after the latency and fills
  against the book of that moment, up to the price it saw, so a leg can come back
  short. A short leg is bought later only at a pair cost of at most ``repair_max``.
  Polymarket's matching engine itself pairs crossing orders on the two sides (mint
  and merge), so asks summing under $1 are rare and brief: this account mostly
  shows how far from $1 the market is.
- MAKER rests a bid on each side, together at most ``bid_sum`` (default 97¢).
  Makers pay no fee. A bid fills only from real Polymarket trades that reach its
  price, behind the size already queued there (the model Polybid uses). One side
  filling alone is the risk: the other bid is then kept at a price that still makes
  the pair pay; the gap is bought at the ask as soon as the pair then still costs
  at most ``bid_sum``, and in the last minute at most ``repair_max``. Otherwise the
  unpaired shares ride to the result.
"""
from __future__ import annotations

import math
from collections import deque

from .fees import taker_fee_per_share
from .kejar import DOWN, EPS, SIDE, UP, Account, new_round
from .polybid import level_queue, wib

PAIR_STRATEGIES = ("taker", "maker")
PAIR_STATS = {"chances": 0, "legs": 0, "legs_short": 0, "repairs": 0, "orders": 0, "fills": 0, "cancels": 0,
              "pair_sh": 0.0, "unpaired_sh": 0.0, "pnl_pairs": 0.0, "pnl_unpaired": 0.0, "lopsided": 0,
              "scan_n": 0, "scan_sum": 0.0, "scan_min": None, "scan_hits": 0, "bid_n": 0, "bid_sum": 0.0}
MAX_ORDERS_KEPT = 40


def floor_tick(price: float, tick: float) -> float:
    return round(math.floor(price / tick + 1e-6) * tick, 4)


def floor2(shares: float) -> float:
    """Shares as an order takes them: two decimals, rounded down."""
    return math.floor(shares * 100 + 1e-6) / 100


def scan_pairs(asks_up, asks_dn, rate: float, exponent: float, pair_max: float, limit: float) -> dict:
    """Walk both ask ladders together, cheapest first, taking pairs while one more
    pair, fees included, costs at most ``pair_max``. ``first`` is the cheapest pair
    on offer, whether or not it pays."""
    up = [[p, q] for p, q in sorted(asks_up) if q > EPS]
    dn = [[p, q] for p, q in sorted(asks_dn) if q > EPS]

    def fee(p: float) -> float:
        return taker_fee_per_share(p, rate, exponent)

    first = None
    if up and dn:
        pu, pd = up[0][0], dn[0][0]
        first = {"ask_up": pu, "ask_dn": pd, "fee": fee(pu) + fee(pd), "total": pu + pd + fee(pu) + fee(pd)}
    n = cost = 0.0
    cap_up = cap_dn = None
    i = j = 0
    while n < limit - EPS and i < len(up) and j < len(dn):
        pu, pd = up[i][0], dn[j][0]
        unit = pu + pd + fee(pu) + fee(pd)
        if unit > pair_max + EPS:
            break
        q = min(up[i][1], dn[j][1], limit - n)
        n += q
        cost += q * unit
        cap_up, cap_dn = pu, pd
        up[i][1] -= q
        dn[j][1] -= q
        i += up[i][1] <= EPS
        j += dn[j][1] <= EPS
    return {"n": n, "cost": cost, "cap_up": cap_up, "cap_dn": cap_dn, "first": first}


def best_prices(own, other) -> tuple[float | None, float | None]:
    """(best bid, best ask) of one outcome, its own book and the mirror of the other's
    (a bid for DOWN at 52¢ is an offer to sell UP at 48¢ through Polymarket's mint)."""
    bids = [x for x in (own.best_bid(), None if other.best_ask() is None else round(1 - other.best_ask(), 4))
            if x is not None]
    asks = [x for x in (own.best_ask(), None if other.best_bid() is None else round(1 - other.best_bid(), 4))
            if x is not None]
    return (max(bids) if bids else None), (min(asks) if asks else None)


class PairAccount(Account):
    """One virtual account that buys pairs (strategy ``taker`` or ``maker``)."""

    def __init__(self, engine, cfg, state):
        super().__init__(engine, cfg, state)
        self.scan: dict | None = None  # the cheapest pair at the asks now
        self.quote: dict | None = None  # maker: the bids wanted now
        self._seen: deque = deque(maxlen=4000)
        self._seen_set: set = set()
        self._sample_at = self._bid_at = -1
        stats = state["stats"]
        for k, v in PAIR_STATS.items():
            stats.setdefault(k, v)
        for r in state["rounds"].values():
            r["legs"] = []  # orders on their way are lost with the process
            for o in r.get("orders", []):
                if o["status"] == "terbuka":
                    o["status"], o["closed_at"] = "batal", None
            self._prune(r)

    # -- money --

    def reserved(self, r: dict | None) -> float:
        """Cash held by open bids, as Polymarket holds it."""
        if not r:
            return 0.0
        return sum((o["shares"] - o["filled"]) * o["price"] for o in r.get("orders", []) if o["status"] == "terbuka")

    def free_cash(self, r: dict | None) -> float:
        return self.s["cash"] - self.reserved(r)

    def limit(self) -> float:
        """The most a pair may cost: the taker's or the maker's line."""
        return self.cfg.pair_max if self.cfg.strategy == "taker" else self.cfg.bid_sum

    def resting(self) -> bool:
        w = self.e.window
        r = self.s["rounds"].get(str(int(w["start_ts"]))) if w else None
        return bool(r and any(o["status"] == "terbuka" for o in r.get("orders", [])))

    def check_broke(self, now: float) -> None:
        """Broke once the cash no longer buys five pairs (the usual market minimum)."""
        s = self.s
        waiting = any(r["spent"] > 0 for r in s["rounds"].values())
        if not s["broke_at"] and not waiting and s["cash"] < 5.0 * self.limit():
            s["broke_at"] = now
            hours = (now - s["started"]) / 3600
            self.log(now, "kalah", f"MODAL HABIS: saldo ${s['cash']:.2f}, bertahan {hours:.1f} jam")

    # -- every tick --

    def _new_round(self, w: dict) -> dict:
        r = new_round(w)
        r.update(legs=[], orders=[], cost_up=0.0, cost_dn=0.0, repairs=0, chances=0, next_id=1, repair_at=0.0,
                 lop_logged=False)
        return r

    def step(self, c) -> None:
        cfg, s = self.cfg, self.s
        key = str(int(c.start))
        r = s["rounds"].get(key)
        if r is None and self.e.boot <= c.start + 5 and c.now < c.end and int(c.start) not in s["done"]:
            r = s["rounds"][key] = self._new_round(c.w)
        if r is None:
            self.badge, self.note = "tunggu", "menunggu ronde baru (bot menyala di tengah ronde)"
            return
        if r["status"] != "open":
            return
        self._expire_cancels(r, c.now)
        self._run_legs(r, c)
        self.scan = self._scan(c, r)
        if s["broke_at"] and cfg.stop_when_broke:
            self._cancel_all(r, c.now)
            self.badge, self.note = "habis", "modal habis: tidak beli lagi"
            return
        if c.left < cfg.stop_last_s:
            self._cancel_all(r, c.now)
            self._badge(c, r, last=True)
            return
        up_tok, dn_tok = c.w["up_token"], c.w["down_token"]
        if not (self.e.book_ok(up_tok, c.now) and self.e.book_ok(dn_tok, c.now)):
            self._cancel_all(r, c.now)
            self.badge, self.note = "book", "order book UP/DOWN belum siap"
            return
        if cfg.start_left_s > 0 and c.left > cfg.start_left_s:
            self.badge, self.note = "mulai", f"mulai di sisa {cfg.start_left_s:g} detik"
            return
        if cfg.strategy == "taker":
            self._taker(c, r)
        else:
            self._maker(c, r)
        self._badge(c, r)

    def _badge(self, c, r: dict, last: bool = False) -> None:
        gap = r["up_sh"] - r["dn_sh"]
        pairs = min(r["up_sh"], r["dn_sh"])
        sure = pairs - r["spent"]
        if last:
            self.badge = "akhir"
            self.note = f"detik terakhir: tahan {pairs:g} pasang"
            if abs(gap) > EPS:
                self.note += f" + {abs(gap):g} {SIDE[UP if gap > 0 else DOWN]} tanpa pasangan"
        elif r["legs"]:
            self.badge, self.note = "kirim", "order di jalan ke Polymarket"
        elif abs(gap) >= self._minimum(c) - EPS:
            heavy = UP if gap > 0 else DOWN
            self.badge = "timpang"
            self.note = f"{SIDE[heavy]} lebih {abs(gap):g} saham: cari {SIDE[1 - heavy]} untuk melengkapi"
        elif self.cfg.strategy == "maker" and self.quote and self.quote.get("up") and self.quote.get("dn"):
            q = self.quote
            self.badge = "pasang"
            self.note = f"bid UP {q['up'] * 100:.0f}¢ + DOWN {q['dn'] * 100:.0f}¢ = {(q['up'] + q['dn']) * 100:.0f}¢"
            if pairs > EPS:
                self.note += f" · {pairs:g} pasang ${sure:+.2f}"
        elif pairs > EPS:
            self.badge, self.note = "pasangan", f"{pairs:g} pasang terkunci, untung pasti ${sure:+.2f}"
        elif self.scan and self.scan.get("first"):
            f = self.scan["first"]
            self.badge = "cari"
            self.note = (f"UP {f['ask_up'] * 100:.0f}¢ + DOWN {f['ask_dn'] * 100:.0f}¢ + fee "
                         f"{f['fee'] * 100:.1f}¢ = {f['total'] * 100:.1f}¢ (butuh ≤ {self.cfg.pair_max * 100:.0f}¢)")
        else:
            self.badge, self.note = "cari", "menunggu ask UP dan DOWN"

    def _scan(self, c, r: dict) -> dict:
        rate, exp = self.e.fee_terms(c.w)
        room = max(0.0, self.cfg.round_max_shares - max(r["up_sh"], r["dn_sh"]))
        res = scan_pairs(self.e.available_asks(c.w["up_token"], c.now), self.e.available_asks(c.w["down_token"], c.now),
                         rate, exp, self.cfg.pair_max, min(self.cfg.pair_shares, room))
        first = res["first"]
        if first and int(c.now) != self._sample_at:  # one sample a second for the averages
            self._sample_at = int(c.now)
            st = self.s["stats"]
            st["scan_n"] += 1
            st["scan_sum"] += first["total"]
            st["scan_min"] = first["total"] if st["scan_min"] is None else min(st["scan_min"], first["total"])
            st["scan_hits"] += int(first["total"] <= self.cfg.pair_max + EPS)
        return res

    # -- taker --

    def _minimum(self, c) -> float:
        return float(c.w.get("min_size") or 5.0)

    def _taker(self, c, r: dict) -> None:
        cfg, s, now = self.cfg, self.s, c.now
        if r["legs"]:
            return
        gap = r["up_sh"] - r["dn_sh"]
        minimum = self._minimum(c)
        if abs(gap) >= minimum - EPS:
            if now >= r["repair_at"] + 1.0:
                self._repair(c, r, cfg.repair_max)
            return
        res = self.scan
        n = math.floor(res["n"] + EPS)
        if n < minimum:
            return
        unit_cost = res["cost"] / res["n"]  # the average of more shares: a safe ceiling for fewer
        if (n + abs(gap)) * unit_cost > s["cash"] + EPS:
            n = math.floor(s["cash"] / unit_cost - abs(gap))
            if n < minimum:
                return self._skip(r, "saldo", now, UP, f"saldo ${s['cash']:.2f} kurang untuk {minimum:g} pasang")
        # a gap under the market minimum cannot be bought alone: it rides with this pair
        extra = {UP: floor2(max(0.0, -gap)), DOWN: floor2(max(0.0, gap))}
        for side, cap in ((UP, res["cap_up"]), (DOWN, res["cap_dn"])):
            r["legs"].append({"side": side, "shares": float(n) + extra[side], "cap": cap, "t": now, "src": "taker"})
        r["chances"] += 1
        s["stats"]["chances"] += 1
        self.log(now, "peluang", f"PELUANG {wib(r['start'])}: UP ≤{res['cap_up'] * 100:.0f}¢ + DOWN "
                                 f"≤{res['cap_dn'] * 100:.0f}¢, ±{unit_cost * 100:.1f}¢ per pasang dengan fee: "
                                 f"beli {n:g} pasang")

    def _repair(self, c, r: dict, limit: float) -> bool:
        """Send a buy of the missing side when the pair it completes costs at most
        ``limit`` (fees included). True when a buy was sent."""
        gap = r["up_sh"] - r["dn_sh"]
        minimum = self._minimum(c)
        if abs(gap) < minimum - EPS:
            return False
        short = DOWN if gap > 0 else UP
        heavy_sh = r["up_sh"] if gap > 0 else r["dn_sh"]
        heavy_cost = r["cost_up"] if gap > 0 else r["cost_dn"]
        budget = limit - heavy_cost / heavy_sh
        rate, exp = self.e.fee_terms(c.w)
        token = c.w["up_token"] if short == UP else c.w["down_token"]
        usable = [p for p, _ in self.e.available_asks(token, c.now)
                  if p + taker_fee_per_share(p, rate, exp) <= budget + EPS]
        r["repair_at"] = c.now
        if not usable:
            return False
        want = floor2(abs(gap))
        r["legs"].append({"side": short, "shares": float(want), "cap": max(usable), "t": c.now, "src": "perbaikan"})
        r["repairs"] += 1
        self.s["stats"]["repairs"] += 1
        self.log(c.now, "perbaiki", f"LENGKAPI {wib(r['start'])}: beli {want:g} {SIDE[short]} ≤{max(usable) * 100:.0f}¢ "
                                    f"supaya pasangan ≤ {limit * 100:.0f}¢")
        return True

    def _run_legs(self, r: dict, c) -> None:
        if not r["legs"]:
            return
        due = [leg for leg in r["legs"] if c.now - leg["t"] >= self.e.latency() - EPS]
        if not due:
            return
        r["legs"] = [leg for leg in r["legs"] if leg not in due]
        for leg in due:
            token = c.w["up_token"] if leg["side"] == UP else c.w["down_token"]
            fill = self.e.fill(token, leg["shares"], leg["cap"], c.now)
            got = fill["got"] if fill else 0.0
            self.s["stats"]["legs"] += 1
            if got < leg["shares"] - EPS:
                self.s["stats"]["legs_short"] += 1
            if got <= EPS:
                why = "order book tidak siap" if fill is None else f"ask sudah di atas {leg['cap'] * 100:.0f}¢"
                self.log(c.now, "lewati", f"{SIDE[leg['side']]} {wib(r['start'])} tidak terisi: {why} saat "
                                          f"order tiba")
                continue
            self._bought(r, c, leg["side"], token, fill, leg["src"], leg["shares"], leg["t"])
        self._note_lopsided(r, c.now)

    def _bought(self, r: dict, c, side: int, token: str, fill: dict, src: str, want: float, t_sig: float) -> None:
        s, now = self.s, c.now
        got, total = fill["got"], fill["cost"] + fill["fee"]
        if total > s["cash"] + EPS:
            return self._skip(r, "saldo", now, side, f"butuh ${total:.2f}, saldo ${s['cash']:.2f}")
        self.e.take(token, fill["levels"], now)
        s["cash"] -= total
        if s["cash"] < s["cash_min"]:
            s["cash_min"], s["cash_min_ts"] = s["cash"], now
        partial = got < want - EPS
        r["buys"].append({"t": now, "left": round(r["end"] - t_sig, 1), "side": side, "want": want, "got": got,
                          "avg": fill["avg"], "ask": fill.get("ask"), "cost": fill["cost"], "fee": fill["fee"],
                          "partial": partial, "retry": False, "src": src, "lat": round(now - t_sig, 2)})
        self._add(r, side, got, total, fill["fee"])
        r["partial"] += int(partial)
        s["stats"]["buys"] += 1
        s["stats"]["partial_buys"] += int(partial)
        s["stats"]["src"][src] = s["stats"]["src"].get(src, 0) + 1
        self.log(now, "beli", f"BELI {wib(r['start'])} {SIDE[side]} {got:g} saham @ {fill['avg'] * 100:.1f}¢ biaya "
                              f"${total:.2f} (fee ${fill['fee']:.3f}){' [sebagian]' if partial else ''} · "
                              f"UP {r['up_sh']:g} / DOWN {r['dn_sh']:g}")

    def _add(self, r: dict, side: int, shares: float, cost: float, fee: float) -> None:
        r["up_sh" if side == UP else "dn_sh"] += shares
        r["cost_up" if side == UP else "cost_dn"] += cost
        r["spent"] += cost
        r["fees"] += fee

    def _note_lopsided(self, r: dict, now: float) -> None:
        gap = r["up_sh"] - r["dn_sh"]
        if abs(gap) <= EPS:
            if r["lop_logged"]:
                pairs = min(r["up_sh"], r["dn_sh"])
                self.log(now, "pasangan", f"SEIMBANG {wib(r['start'])}: {pairs:g} pasang, untung pasti "
                                          f"${pairs - r['spent']:+.2f}")
            r["lop_logged"] = False
        elif not r["lop_logged"]:
            r["lop_logged"] = True
            heavy = UP if gap > 0 else DOWN
            self.log(now, "timpang", f"TIMPANG {wib(r['start'])}: {SIDE[heavy]} lebih {abs(gap):g} saham "
                                     f"(UP {r['up_sh']:g} / DOWN {r['dn_sh']:g})")

    # -- maker --

    def _maker(self, c, r: dict) -> None:
        cfg, now = self.cfg, c.now
        w = c.w
        tick = float(w.get("tick") or 0.01)
        minimum = self._minimum(c)
        up_book, dn_book = self.e.books[w["up_token"]], self.e.books[w["down_token"]]
        bb, ba = best_prices(up_book, dn_book)
        if bb is None or ba is None:
            self.quote = None
            self._cancel_all(r, now)
            return
        mid = (bb + ba) / 2
        half = (1.0 - cfg.bid_sum) / 2
        gap = r["up_sh"] - r["dn_sh"]
        want: dict = {UP: None, DOWN: None}
        if r["legs"]:  # a buy on its way: nothing else until it is in
            self.quote = None
            self._cancel_all(r, now)
            return
        if c.left <= cfg.maker_stop_left_s:
            self.quote = None
            self._cancel_all(r, now)
            if abs(gap) >= minimum - EPS and now >= r["repair_at"] + 1.0:
                self._repair(c, r, cfg.repair_max)
            return
        if abs(gap) >= minimum - EPS:
            heavy = UP if gap > 0 else DOWN
            short = 1 - heavy
            if now >= r["repair_at"] + 1.0 and self._repair(c, r, cfg.bid_sum):
                self._cancel_all(r, now)  # the ask completes the pair: no bid needed as well
                self.quote = None
                return
            heavy_cost = r["cost_up"] if heavy == UP else r["cost_dn"]
            heavy_sh = r["up_sh"] if heavy == UP else r["dn_sh"]
            fair = mid if short == UP else 1.0 - mid
            price = min(floor_tick(fair - half, tick), floor_tick(cfg.bid_sum - heavy_cost / heavy_sh, tick))
            want[short] = (price, floor2(abs(gap)))
        else:
            room = cfg.round_max_shares - max(r["up_sh"], r["dn_sh"])
            size = float(math.floor(min(cfg.maker_shares, room) + EPS))
            if size >= minimum - EPS:
                # a gap under the market minimum is added to the bid of the side it lacks
                want[UP] = (floor_tick(mid - half, tick), size + floor2(max(0.0, -gap)))
                want[DOWN] = (floor_tick(1.0 - mid - half, tick), size + floor2(max(0.0, gap)))
        quote = {}
        for side in (UP, DOWN):
            own, other = (up_book, dn_book) if side == UP else (dn_book, up_book)
            target = want[side]
            if target is not None:
                _, ask = best_prices(own, other)
                price = target[0]
                if ask is not None and price >= ask - EPS:  # post-only: never cross the spread
                    price = floor_tick(ask - tick, tick)
                price = min(price, 0.99)
                target = (price, target[1]) if price >= tick - EPS and target[1] >= minimum - EPS else None
            quote["up" if side == UP else "dn"] = target[0] if target else None
            self._sync(c, r, side, target, tick)
        self.quote = quote
        st = self.s["stats"]
        if quote.get("up") and quote.get("dn") and int(now) != self._bid_at:
            self._bid_at = int(now)
            st["bid_n"] += 1
            st["bid_sum"] += quote["up"] + quote["dn"]

    def _open(self, r: dict, side: int) -> list:
        return [o for o in r["orders"] if o["side"] == side and o["status"] == "terbuka" and o["cancel_at"] is None]

    def _sync(self, c, r: dict, side: int, target, tick: float) -> None:
        """Keep one bid on ``side`` at ``target`` (price, shares), or none."""
        now, cfg = c.now, self.cfg
        current = self._open(r, side)
        if target is None:
            for o in current:
                self._cancel(o, now)
            return
        price, shares = target
        if current:
            o = current[0]
            moved = abs(o["price"] - price) >= cfg.requote_ticks * tick - EPS
            # a bid that partly filled keeps its place in the queue, unless it is now too
            # big (more than the pair needs) or far too small
            remaining = o["shares"] - o["filled"]
            resized = remaining > shares + EPS or shares - remaining >= self._minimum(c) - EPS
            if (moved or resized) and now - o["placed_at"] >= cfg.requote_s - EPS:
                self._cancel(o, now)
            return  # the new bid goes in once the old one is out
        if any(o["side"] == side and o["status"] == "terbuka" for o in r["orders"]):
            return  # a cancel still on its way
        free = self.free_cash(r)
        if price * shares > free + EPS:
            shares = float(math.floor(free / price + EPS))
            if shares < self._minimum(c) - EPS:
                return self._skip(r, "saldo", now, side, f"saldo bebas ${free:.2f} kurang untuk bid baru")
        w = c.w
        token = w["up_token"] if side == UP else w["down_token"]
        other = w["down_token"] if side == UP else w["up_token"]
        queue = level_queue(self.e.book(token), self.e.book(other), price)
        r["orders"].append({"id": r["next_id"], "side": side, "token": token, "price": price, "shares": shares,
                            "filled": 0.0, "queue_ahead": queue, "queue_start": queue, "placed_at": now,
                            "active_at": now + cfg_latency(self), "cancel_at": None, "status": "terbuka",
                            "closed_at": None})
        r["next_id"] += 1
        self.s["stats"]["orders"] += 1

    def _cancel(self, o: dict, now: float) -> None:
        """A cancel takes the latency to reach Polymarket: trades meanwhile still fill."""
        if o["status"] == "terbuka" and o["cancel_at"] is None:
            o["cancel_at"] = now + cfg_latency(self)
            self.s["stats"]["cancels"] += 1

    def _cancel_all(self, r: dict, now: float) -> None:
        for o in r.get("orders", []):
            self._cancel(o, now)

    def _expire_cancels(self, r: dict, now: float) -> None:
        changed = False
        for o in r.get("orders", []):
            if o["status"] == "terbuka" and o["cancel_at"] is not None and now >= o["cancel_at"] - EPS:
                o["status"], o["closed_at"] = "batal", now
                changed = True
        if changed:
            self._prune(r)

    def _prune(self, r: dict) -> None:
        """Keep bids that filled or are still open; forget the rest (they are counted)."""
        orders = r.get("orders")
        if orders is None:
            return
        keep = [o for o in orders if o["status"] == "terbuka" or o["filled"] > EPS]
        r["orders"] = keep[-MAX_ORDERS_KEPT:]

    def on_trade(self, token: str, price: float, size: float, side: str, now: float, key=None,
                 trade_ts: float | None = None) -> float:
        """A real Polymarket trade (``side`` is the taker's). Returns the shares it
        filled of this account's bids."""
        w = self.e.window
        if not w or token not in (w["up_token"], w["down_token"]):
            return 0.0
        r = self.s["rounds"].get(str(int(w["start_ts"])))
        when = now if trade_ts is None else trade_ts
        if not r or r["status"] != "open" or when >= w["end_ts"] or not r.get("orders"):
            return 0.0
        q_up = round(float(price) if token == w["up_token"] else 1.0 - float(price), 4)
        dedupe = (key or f"{when:.3f}", q_up, round(float(size), 4))
        if dedupe in self._seen_set:
            return 0.0
        if len(self._seen) == self._seen.maxlen:
            self._seen_set.discard(self._seen[0])
        self._seen.append(dedupe)
        self._seen_set.add(dedupe)
        left_size, total = float(size), 0.0
        for o in sorted(r["orders"], key=lambda o: -o["price"]):
            if o["status"] != "terbuka" or left_size <= EPS:
                continue
            if when < o["active_at"] or (o["cancel_at"] is not None and when >= o["cancel_at"]):
                continue
            if token == o["token"]:
                q, taker = float(price), side
            else:
                q, taker = round(1.0 - float(price), 4), ("SELL" if side == "BUY" else "BUY")
            if taker != "SELL" or q > o["price"] + EPS:
                continue
            remaining = o["shares"] - o["filled"]
            if q < o["price"] - EPS:  # sold below our price: our level went first
                filled = remaining
                o["queue_ahead"] = 0.0
            else:
                ahead = o["queue_ahead"]
                if left_size <= ahead:
                    o["queue_ahead"] = ahead - left_size
                    left_size = 0.0
                    continue
                o["queue_ahead"] = 0.0
                filled = min(remaining, left_size - ahead)
                left_size -= ahead + filled
            filled = min(filled, max(0.0, self.s["cash"] / o["price"]))
            if filled <= EPS:
                continue
            self._maker_fill(r, o, filled, now)
            total += filled
        if total > EPS:
            self._note_lopsided(r, now)
        return total

    def _maker_fill(self, r: dict, o: dict, filled: float, now: float) -> None:
        s = self.s
        cost = filled * o["price"]  # makers pay no fee
        s["cash"] -= cost
        if s["cash"] < s["cash_min"]:
            s["cash_min"], s["cash_min_ts"] = s["cash"], now
        o["filled"] += filled
        if o["filled"] >= o["shares"] - EPS:
            o["status"], o["closed_at"] = "terisi", now
        r["buys"].append({"t": now, "left": round(r["end"] - now, 1), "side": o["side"], "want": o["shares"],
                          "got": filled, "avg": o["price"], "ask": None, "cost": cost, "fee": 0.0,
                          "partial": o["filled"] < o["shares"] - EPS, "retry": False, "src": "maker", "lat": 0.0})
        self._add(r, o["side"], filled, cost, 0.0)
        s["stats"]["buys"] += 1
        s["stats"]["fills"] += 1
        s["stats"]["src"]["maker"] = s["stats"]["src"].get("maker", 0) + 1
        self.log(now, "beli", f"TERISI {wib(r['start'])} bid {SIDE[o['side']]} {filled:g} saham @ "
                              f"{o['price'] * 100:.0f}¢ (${cost:.2f}, tanpa fee) · UP {r['up_sh']:g} / "
                              f"DOWN {r['dn_sh']:g}")

    def on_book_change(self, token: str) -> None:
        """Cancellations ahead of a bid move it up the queue."""
        w = self.e.window
        if not w or token not in (w["up_token"], w["down_token"]):
            return
        r = self.s["rounds"].get(str(int(w["start_ts"])))
        for o in (r or {}).get("orders", []):
            if o["status"] != "terbuka":
                continue
            other = w["down_token"] if o["token"] == w["up_token"] else w["up_token"]
            o["queue_ahead"] = min(o["queue_ahead"], level_queue(self.e.book(o["token"]), self.e.book(other),
                                                                 o["price"]))

    # -- the end --

    def close_round(self, r: dict) -> None:
        for o in r.get("orders", []):
            if o["status"] == "terbuka":
                o["status"], o["closed_at"] = "batal", r["end"]
        self._prune(r)
        r["legs"] = []
        super().close_round(r)

    def settle(self, r: dict, payout_up, now: float, expired: bool) -> None:
        pairs = min(r["up_sh"], r["dn_sh"])
        gap = abs(r["up_sh"] - r["dn_sh"])
        avg_up = r["cost_up"] / r["up_sh"] if r["up_sh"] > EPS else 0.0
        avg_dn = r["cost_dn"] / r["dn_sh"] if r["dn_sh"] > EPS else 0.0
        super().settle(r, payout_up, now, expired)
        if not r["buys"] or r["win_src"] == "kedaluwarsa":
            return
        st = self.s["stats"]
        pair_pnl = pairs * (1.0 - avg_up - avg_dn)
        st["pair_sh"] += pairs
        st["unpaired_sh"] += gap
        st["pnl_pairs"] += pair_pnl
        st["pnl_unpaired"] += r["pnl"] - pair_pnl
        st["lopsided"] += int(gap > EPS)

    # -- for the dashboards --

    def view(self, now: float) -> dict:
        v = super().view(now)
        c, cfg, st = self.e.ctx, self.cfg, self.s["stats"]
        r = self.s["rounds"].get(str(int(c.start))) if c else None
        rnd = None
        if r and "orders" in r:
            pairs = min(r["up_sh"], r["dn_sh"])
            rnd = {"up_sh": r["up_sh"], "dn_sh": r["dn_sh"], "pairs": pairs, "gap": r["up_sh"] - r["dn_sh"],
                   "spent": r["spent"], "fees": r["fees"], "sure": pairs - r["spent"],
                   "if_up": r["up_sh"] - r["spent"], "if_down": r["dn_sh"] - r["spent"],
                   "avg_up": r["cost_up"] / r["up_sh"] if r["up_sh"] > EPS else None,
                   "avg_dn": r["cost_dn"] / r["dn_sh"] if r["dn_sh"] > EPS else None,
                   "pair_cost": (r["spent"] / pairs if pairs > EPS and abs(r["up_sh"] - r["dn_sh"]) <= EPS else None),
                   "legs": len(r["legs"]), "repairs": r["repairs"], "chances": r["chances"], "status": r["status"],
                   "orders": [{"side": o["side"], "price": o["price"], "shares": o["shares"], "filled": o["filled"],
                               "queue": o["queue_ahead"], "live": now >= o["active_at"],
                               "cancelling": o["cancel_at"] is not None}
                              for o in r["orders"] if o["status"] == "terbuka"],
                   "buys": [{k: b.get(k) for k in ("t", "left", "side", "got", "avg", "cost", "fee", "src")}
                            for b in r["buys"][-6:]]}
        first = (self.scan or {}).get("first")
        v["pair"] = {
            "strategy": cfg.strategy, "pair_max": cfg.pair_max, "bid_sum": cfg.bid_sum, "repair_max": cfg.repair_max,
            "scan": first, "quote": self.quote, "round": rnd, "reserved": self.reserved(r),
            "stats": {k: st.get(k) for k in PAIR_STATS} | {
                "scan_avg": st["scan_sum"] / st["scan_n"] if st["scan_n"] else None,
                "bid_avg": st["bid_sum"] / st["bid_n"] if st["bid_n"] else None},
        }
        return v


def cfg_latency(acct: PairAccount) -> float:
    """How long a maker order or a cancel takes to reach the book (no taker delay)."""
    return acct.e.cfg.latency_s
