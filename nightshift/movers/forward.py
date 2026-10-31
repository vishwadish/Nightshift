"""What a move left after detection: returns, best and worst from entry, after costs.

Four different numbers get confused, and they're kept apart here:
  shown        the 24h gain CoinGecko displays (the most it showed during the episode)
  at detection the 24h gain when we first saw it: already gone
  remaining    what was still there from entry: the best it reached, and where it ended
  net          what a $3 trade would have kept, after pool fees, price impact on both legs, and the network fee
"""
from __future__ import annotations

import statistics

from .. import amm
from ..agents.executor import dex_fee

HORIZONS = (("5m", 300), ("15m", 900), ("30m", 1800), ("1h", 3600), ("4h", 14400), ("24h", 86400))


def start(detect_t: float, delay_s: float) -> dict:
    return {"detect_t": detect_t, "entry_at": detect_t + delay_s, "entry_t": None, "entry_p": None, "entry_liq": None, "index0": None,
            "high": None, "low": None, "last_t": None, "last_p": None, "max_gap_s": 0.0, "points": 0, "marks": {}, "done": False}


def net_pct(size_usd: float, entry_mid: float, entry_liq: float, exit_mid: float, exit_liq: float, ec) -> float:
    """A round trip through the paper-fill pool model, at the pool's liquidity at each end."""
    buy = amm.buy(size_usd, entry_mid, entry_liq, dex_fee(ec, entry_liq), ec.network_fee_usd)
    sell = amm.sell(buy.qty, exit_mid, exit_liq, dex_fee(ec, exit_liq), ec.network_fee_usd)
    return (sell.usd / size_usd - 1) * 100


def update(fw: dict, t: float, price: float, liq: float, ec, size_usd: float, index: float | None = None, horizons=HORIZONS) -> None:
    """One price. The first at or after entry_at is the entry; later ones fill each horizon's mark as it comes due. A mark
    that's late (the process was down, or the pool went missing) says so, and doesn't count in the averages."""
    if fw["done"] or not price or price <= 0:
        return
    if fw["last_t"] is not None:
        fw["max_gap_s"] = max(fw["max_gap_s"], t - fw["last_t"])
    fw["last_t"], fw["last_p"] = t, price
    fw["points"] += 1
    if fw["entry_t"] is None:
        if t < fw["entry_at"]:
            return
        fw.update(entry_t=t, entry_p=price, entry_liq=liq, high=price, low=price, index0=index)
    fw["high"], fw["low"] = max(fw["high"], price), min(fw["low"], price)
    for label, secs in horizons:
        if label in fw["marks"] or t < fw["entry_t"] + secs:
            continue
        late = t - (fw["entry_t"] + secs)
        gross = (price / fw["entry_p"] - 1) * 100
        moved = index is not None and fw["index0"] and index != fw["index0"]     # the list is polled every 15 min
        fw["marks"][label] = {"t": t, "late_s": round(late), "stale": late > max(min(120.0, secs), secs * 0.25), "price": price,
                              "gross_pct": round(gross, 3), "net_pct": round(net_pct(size_usd, fw["entry_p"], fw["entry_liq"], price, liq, ec), 3) if liq and fw["entry_liq"] else None,
                              "mfe_pct": round((fw["high"] / fw["entry_p"] - 1) * 100, 3), "mae_pct": round((fw["low"] / fw["entry_p"] - 1) * 100, 3),
                              "excess_pct": round(gross - (index / fw["index0"] - 1) * 100, 3) if moved else None}
    fw["done"] = horizons[-1][0] in fw["marks"]


def expire(fw: dict, now: float, grace_s: float = 3600.0) -> bool:
    """Past 24 hours with no last mark (its pool is gone): stop following it. True if that's what happened."""
    limit = (fw["entry_t"] or fw["entry_at"]) + 86400 + grace_s
    if not fw["done"] and now >= limit:
        fw["done"], fw["vanished"] = True, True
        return True
    return False


def breakdown(ep: dict) -> dict:
    """The four numbers for one episode, and what Nightshift's own feed had missed when it first saw the coin."""
    chg, price, fw, seen = ep.get("chg_24h"), ep.get("price"), ep.get("forward") or {}, ep.get("nightshift") or {}
    marks, out = fw.get("marks") or {}, {"shown_24h_pct": ep.get("peak_chg", chg), "at_detection_pct": chg}
    last = marks.get("24h") or next((marks[k] for k, _ in reversed(HORIZONS) if k in marks), None)
    if fw.get("entry_p") and fw.get("high"):
        out["remaining_best_pct"] = round((fw["high"] / fw["entry_p"] - 1) * 100, 2)
    if last:
        out.update(remaining_end_pct=last["gross_pct"], after_costs_pct=last["net_pct"], measured_to=next(k for k, _ in reversed(HORIZONS) if k in marks))
    if seen.get("first_t") and seen.get("first_p") and chg is not None and price:
        start_price = price / (1 + chg / 100)                  # 24 hours before detection
        hours = (ep["t"] - seen["first_t"]) / 3600
        out["nightshift_lead_h"] = round(hours, 2)
        out["gone_when_nightshift_saw_it_pct"] = round((seen["first_p"] / start_price - 1) * 100, 2) if hours <= 24 else None
    return out


def summarize(eps: list[dict], label: str) -> dict:
    """One group at one horizon. Late marks are counted and left out; so are pools that vanished, which is why those are shown."""
    marks = [(e.get("forward") or {}).get("marks", {}).get(label) for e in eps]
    ok = [m for m in marks if m and not m["stale"]]
    nets = [m["net_pct"] for m in ok if m["net_pct"] is not None]
    out = {"n": len(ok), "stale": sum(1 for m in marks if m and m["stale"]), "vanished": sum(1 for e in eps if (e.get("forward") or {}).get("vanished"))}
    if not nets:
        return out
    excess = [m["excess_pct"] for m in ok if m["excess_pct"] is not None]
    sd = statistics.stdev(nets) if len(nets) > 1 else None
    out.update(mean_net=round(statistics.fmean(nets), 2), median_net=round(statistics.median(nets), 2),
               mean_gross=round(statistics.fmean(m["gross_pct"] for m in ok), 2), hit_pct=round(sum(x > 0 for x in nets) / len(nets) * 100),
               ci95=round(1.96 * sd / len(nets) ** 0.5, 2) if sd is not None else None,
               mean_excess=round(statistics.fmean(excess), 2) if excess else None,
               mean_mfe=round(statistics.fmean(m["mfe_pct"] for m in ok), 2), mean_mae=round(statistics.fmean(m["mae_pct"] for m in ok), 2))
    return out
