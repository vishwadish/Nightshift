"""Chronological walk-forward evaluation of candidate rule sets on the historical universe.

A token belongs to the week it graduated, and all of its trades count there: one token never sits on both sides of
a split, and a later window never sees a token from an earlier one. The development and hold-out dates are frozen in
tools/research/hist.py (the hold-out is looked at once, after the candidate is frozen). Each candidate runs as a portfolio with the real-money
profile's limits (3 slots, 2 per playbook, 3% a trade, one trade per token a day, a 5% daily loss limit, and its own
rolling pause if it has one); the pre-registered criteria then read its trades and days.
"""
from __future__ import annotations

import statistics
from collections import defaultdict

from .clock import day as _day



def portfolio(signals: list[dict], rules, start: float = 100.0, slots: int = 3, per_book: int = 2, size_pct: float = 3.0,
              daily_loss_pct: float = 5.0) -> tuple[list[dict], dict]:
    """signals: every candidate entry with its precomputed exit ({t, token, book, net, exit_t, week}), any order.
    -> (trades taken, {day: P&L $}). Closed equity only (the backtest knows no live marks)."""
    eq, open_, taken, days = start, [], [], defaultdict(float)
    day_start, day, traded, paused_until, pnls = start, None, set(), 0.0, []
    for s in sorted(signals, key=lambda x: x["t"]):
        t = s["t"]
        for o in [o for o in open_ if o["exit_t"] <= t]:     # close what has ended by now
            open_.remove(o)
            pnl = o["usd"] * o["net"] / 100
            eq += pnl
            days[_day(o["exit_t"])] += pnl
            pnls.append(pnl)
            if rules.rolling and len(pnls) >= rules.rolling[0]:
                if -sum(pnls[-rules.rolling[0]:]) > rules.rolling[1] / 100 * eq:
                    paused_until = o["exit_t"] + rules.rolling[2] * 60
        d = _day(t)                                        # New York days, fixed
        if d != day:
            day, day_start, traded = d, eq, set()
        if (t < paused_until or eq < day_start * (1 - daily_loss_pct / 100) or len(open_) >= slots
                or sum(o["book"] == s["book"] for o in open_) >= per_book
                or (s["token"], d) in traded or any(o["token"] == s["token"] for o in open_)):
            continue
        usd = eq * size_pct / 100
        traded.add((s["token"], d))
        o = dict(s, usd=usd, day=d)
        open_.append(o)
        taken.append(o)
    for o in open_:
        pnl = o["usd"] * o["net"] / 100
        days[_day(o["exit_t"])] += pnl
    return taken, dict(days)


def metrics(trades: list[dict], days: dict, start: float = 100.0) -> dict:
    """The pre-registered checks, from the trades a candidate took."""
    if not trades:
        return {"trades": 0}
    nets = [t["net"] for t in trades]
    usd = [t["usd"] * t["net"] / 100 for t in trades]
    half = sorted(trades, key=lambda t: t["t"])
    mid = len(half) // 2
    by_token = defaultdict(float)
    for t, u in zip(trades, usd):
        by_token[t["token"]] += u
    curve, peak, dd = start, start, 0.0
    for d in sorted(days):
        curve += days[d]
        peak = max(peak, curve)
        dd = max(dd, (peak - curve) / peak * 100)
    weeks = defaultdict(list)
    for t in trades:
        weeks[t["week"]].append(t["net"])
    top3 = sorted(nets)[-3:]
    profit = sum(usd)
    return {
        "trades": len(trades), "tokens": len({t["token"] for t in trades}), "days": len({t["day"] for t in trades}),
        "avg": round(statistics.mean(nets), 2), "median": round(statistics.median(nets), 2),
        "won": round(sum(n > 0 for n in nets) / len(nets) * 100),
        "pnl_usd": round(profit, 2),
        "halves": [round(statistics.mean(t["net"] for t in half[:mid]), 2) if mid else None,
                   round(statistics.mean(t["net"] for t in half[mid:]), 2)],
        "weeks_positive": f"{sum(statistics.mean(v) > 0 for v in weeks.values())} of {len(weeks)}",
        "worst_day_pct": round(min(days.values()) / start * 100, 2) if days else 0.0,
        "max_dd_pct": round(dd, 2),
        "avg_without_top3": round(statistics.mean(sorted(nets)[:-3]), 2) if len(nets) > 3 else None,
        "top_token_share": round(max(by_token.values()) / profit, 2) if profit > 0 else None,
        "exits": dict(sorted(((w, sum(t["why"] == w for t in trades)) for w in {t["why"] for t in trades}), key=lambda kv: -kv[1])),
    }


def passes(m: dict) -> list[tuple[str, bool]]:
    """The pre-registered promotion criteria that a backtest can check (logs/research/PREREGISTERED-2026-10-29.md)."""
    if not m.get("trades"):
        return [("any trades", False)]
    wp, wn = (int(x) for x in m["weeks_positive"].split(" of "))
    return [("100+ trades in distinct tokens", m["tokens"] >= 100), ("20+ days", m["days"] >= 20),
            ("positive in both halves", all(h is not None and h > 0 for h in m["halves"])),
            ("positive in most weeks", wp > wn / 2), ("worst day no worse than -5%", m["worst_day_pct"] >= -5),
            ("positive without the best 3", (m["avg_without_top3"] or -1) > 0),
            ("no token over a third of the profit", m["top_token_share"] is not None and m["top_token_share"] <= 1 / 3)]


def paired(a: list[dict], b: list[dict]) -> dict:
    """Candidate a against baseline b on the token-days both traded: the mean difference in net % a trade."""
    ka = {(t["token"], t["day"]): t["net"] for t in a}
    kb = {(t["token"], t["day"]): t["net"] for t in b}
    both = sorted(set(ka) & set(kb))
    if not both:
        return {"pairs": 0}
    diff = [ka[k] - kb[k] for k in both]
    return {"pairs": len(both), "mean_diff": round(statistics.mean(diff), 2),
            "only_candidate": len(set(ka) - set(kb)), "only_baseline": len(set(kb) - set(ka))}


def select_forward(by_week: dict[str, dict[str, list[float]]], train_weeks: int = 4) -> dict:
    """The selection itself, out of sample: each week, use the candidate that did best over the previous train_weeks
    weeks, and score it on that week. by_week: {week: {candidate: [net % of each trade]}}."""
    weeks = sorted(by_week)
    picked, scores = [], []
    for k in range(train_weeks, len(weeks)):
        past = weeks[k - train_weeks:k]
        best, best_avg = None, None
        names = {n for w in past for n in by_week[w]}
        for n in names:
            v = [x for w in past for x in by_week[w].get(n, [])]
            if len(v) >= 10:
                avg = statistics.mean(v)
                if best_avg is None or avg > best_avg:
                    best, best_avg = n, avg
        if best is None:
            continue
        test = by_week[weeks[k]].get(best, [])
        picked.append((weeks[k], best, round(statistics.mean(test), 2) if test else None, len(test)))
        scores += test
    return {"weeks": picked, "avg": round(statistics.mean(scores), 2) if scores else None, "trades": len(scores)}
