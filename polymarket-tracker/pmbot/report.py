"""Journal -> dashboard data (used by `export`, `serve` and `report`), and journal restore."""

from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from pmtracker.store import Store

from .live import JOURNAL

FILL_COLS = ("ts", "slug", "side", "shares", "cost", "fee", "limit_price", "p", "p_low", "z", "move_bps", "seconds_left")
SETTLE_COLS = ("ts", "slug", "winner", "cost", "payout", "pnl", "equity")
ALIVE_SEC = 30


def iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if ts else None


def snapshot(store: Store, mode: str = "paper", bankroll: float = 1000.0, now: float | None = None) -> dict:
    """Every dataset the dashboards show, as lists of rows."""
    store.db.executescript(JOURNAL)
    now = now or time.time()
    fills = store.db.execute("SELECT * FROM bot_fills WHERE mode=? ORDER BY ts", (mode,)).fetchall()
    sets = store.db.execute("SELECT * FROM bot_settlements WHERE mode=? ORDER BY ts", (mode,)).fetchall()
    hb = store.db.execute("SELECT * FROM bot_status WHERE mode=?", (mode,)).fetchone()
    settled = {s["slug"] for s in sets}
    sides = defaultdict(set)
    for f in fills:
        sides[f["slug"]].add(f["side"])

    pnls = np.array([s["pnl"] for s in sets]) if sets else np.array([])
    cost = float(sum(s["cost"] for s in sets))
    ci_low = ci_high = None
    if len(pnls) >= 5:
        rng = np.random.default_rng(0)
        boot = np.array([rng.choice(pnls, len(pnls)).sum() for _ in range(5000)])
        ci_low, ci_high = round(float(np.quantile(boot, 0.05)), 2), round(float(np.quantile(boot, 0.95)), 2)
    equity = sets[-1]["equity"] if sets else bankroll
    open_cost = float(sum(f["cost"] + f["fee"] for f in fills if f["slug"] not in settled))

    age = now - hb["ts"] if hb else None
    status = [{
        "updated_at": iso(now),
        "last_heartbeat": iso(hb["ts"]) if hb else None,
        "heartbeat_age_sec": round(age) if age is not None else None,
        "state": "HIDUP" if age is not None and age <= ALIVE_SEC else "MATI",
        "market": hb["slug"] if hb else None,
        "seconds_left": round(hb["seconds_left"]) if hb and hb["seconds_left"] is not None else None,
        "lead": hb["lead"] if hb else None,
        "move_bps": round(hb["move_bps"], 1) if hb and hb["move_bps"] is not None else None,
        "p_low": round(hb["p_low"], 4) if hb and hb["p_low"] is not None else None,
        "reason": hb["reason"] if hb else None,
    }]
    summary = [{
        "start_equity": bankroll,
        "equity": round(equity, 2),
        "pnl": round(float(pnls.sum()) if len(pnls) else 0.0, 2),
        "roi_pct": round(100 * float(pnls.sum()) / cost, 2) if cost else None,
        "markets_settled": len(sets),
        "markets_won": int((pnls > 0).sum()) if len(pnls) else 0,
        "win_rate_pct": round(100 * float((pnls > 0).mean()), 1) if len(pnls) else None,
        "orders": len(fills),
        "capital_turned": round(cost, 2),
        "open_positions": len({f["slug"] for f in fills} - settled),
        "open_cost": round(open_cost, 2),
        "ci90_low": ci_low,
        "ci90_high": ci_high,
        "first_trade": iso(fills[0]["ts"]) if fills else None,
        "last_trade": iso(fills[-1]["ts"]) if fills else None,
    }]
    equity_rows = [{"time": iso(sets[0]["ts"] - 300) if sets else iso(now), "equity": bankroll, "pnl": 0.0}]
    equity_rows += [{"time": iso(s["ts"]), "equity": round(s["equity"], 2), "pnl": round(s["pnl"], 2)} for s in sets]
    markets = [{"time": iso(s["ts"]), "market": s["slug"], "bought": "/".join(sorted(sides[s["slug"]])),
                "winner": s["winner"], "cost": round(s["cost"], 2), "payout": round(s["payout"], 2),
                "pnl": round(s["pnl"], 2), "equity": round(s["equity"], 2), "ts": s["ts"]} for s in sets]
    orders = [{"time": iso(f["ts"]), "market": f["slug"], "side": f["side"], "shares": round(f["shares"], 2),
               "avg_price": round(f["cost"] / f["shares"], 4), "cost": round(f["cost"], 2), "fee": round(f["fee"], 4),
               "limit_price": f["limit_price"], "p": round(f["p"], 4), "p_low": round(f["p_low"], 4),
               "edge_cents": round(100 * (f["p_low"] - (f["cost"] + f["fee"]) / f["shares"]), 2),
               "seconds_left": round(f["seconds_left"], 1), "move_bps": round(f["move_bps"], 2),
               "z": round(f["z"], 3), "status": "selesai" if f["slug"] in settled else "terbuka", "ts": f["ts"]}
              for f in fills]
    days = defaultdict(lambda: {"markets": 0, "won": 0, "cost": 0.0, "pnl": 0.0})
    for s in sets:
        d = days[iso(s["ts"])[:10]]
        d["markets"] += 1
        d["won"] += s["pnl"] > 0
        d["cost"] += s["cost"]
        d["pnl"] += s["pnl"]
    daily = [{"day": k, "markets": v["markets"], "won": v["won"], "pnl": round(v["pnl"], 2),
              "roi_pct": round(100 * v["pnl"] / v["cost"], 2) if v["cost"] else None} for k, v in sorted(days.items())]
    return {"status": status, "summary": summary, "equity": equity_rows, "markets": markets,
            "orders": orders, "daily": daily}


def export(store: Store, out_dir: str | Path, mode: str = "paper", bankroll: float = 1000.0) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    snap = snapshot(store, mode, bankroll)
    for name, rows in snap.items():
        (out / f"{name}.json").write_text(json.dumps(rows, ensure_ascii=False))
    return {k: len(v) for k, v in snap.items()}


def restore(store: Store, in_dir: str | Path, mode: str = "paper") -> tuple[int, int]:
    """Rebuild an empty journal from exported orders.json + markets.json (after a machine reset)."""
    store.db.executescript(JOURNAL)
    if store.db.execute("SELECT count(*) FROM bot_fills WHERE mode=?", (mode,)).fetchone()[0]:
        return 0, 0  # never overwrite a live journal
    src = Path(in_dir)
    orders = json.loads((src / "orders.json").read_text())
    markets = json.loads((src / "markets.json").read_text())
    with store.db:
        store.db.executemany(
            "INSERT INTO bot_fills (mode, ts, slug, side, shares, cost, fee, limit_price, p, p_low, z, move_bps, "
            "seconds_left) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(mode, o["ts"], o["market"], o["side"], o["shares"], o["cost"], o["fee"], o["limit_price"], o["p"],
              o["p_low"], o["z"], o["move_bps"], o["seconds_left"]) for o in orders])
        store.db.executemany(
            "INSERT OR REPLACE INTO bot_settlements VALUES (?,?,?,?,?,?,?,?)",
            [(m["market"], mode, m["ts"], m["winner"], m["cost"], m["payout"], m["pnl"], m["equity"]) for m in markets])
    return len(orders), len(markets)
