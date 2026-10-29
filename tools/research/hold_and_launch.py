"""Two questions on 1-minute GeckoTerminal candles (fetched by gt_fetch.py):

  .venv/bin/python tools/research/hold_and_launch.py      # -> logs/research/hold_and_launch.md / .json

1. The wild rules' 240-minute limit. Every trade that used the wild rules (real money and the paper copies) is
   replayed from its real entry price with the same stop, steps and trailing stop, and the limit at 4 h, 6 h, 8 h,
   12 h or none (up to ~16 h of candles).
2. Buying at launch. Every token the tapes first saw within 10 minutes of its pool going live (a random sample:
   GeckoTerminal's new-pools list, whatever happened to them after) is bought 1, 2 or 5 minutes after its pool was
   created, with LP-locked pools (pump.fun graduations: LP burned) apart from the rest, and exited by the wild rules,
   the quick rules or by just holding.

Fills: the candle price plus pool fee (1.1% a side under $133k, as the paper model) and $0.03 network fee per swap,
plus extra launch slippage on entries (2%, and a 5% stress). Inside one candle a stop is assumed to hit before a
target. Candles only exist for minutes with trades; a pool whose trading stopped before our entry is a total loss (no
buyers); a pool GeckoTerminal has no candles for at all is left out and counted.
"""
import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DIR = ROOT / "logs/research/launch"
OUT = ROOT / "logs/research/hold_and_launch"
FEE, NET, USD = 0.011, 0.03, 10.0


def candles(name):
    f = DIR / "ohlcv" / f"{name}.json"
    if not f.exists():
        return None
    return [(r[0], r[1], r[2], r[3], r[4]) for r in json.loads(f.read_text())["rows"]]


def sim(rows, t_entry, entry_mid, rules, limit_min, slip=0.0):
    """One $10 trade on candles from t_entry. Returns (pnl_usd, reason, held_min, path_end)."""
    entry = entry_mid * (1 + slip)                     # what we pay per token
    qty = (USD * (1 - FEE) - NET) / entry
    cash, cost_left = 0.0, USD
    stop = entry * (1 - rules["stop"] / 100)
    high, trailing, steps = entry_mid, False, 0
    ladder = rules.get("ladder") or []
    tp = rules.get("tp")

    def sell(q, px):
        return q * px * (1 - FEE) - NET

    last = None
    for ts, o, h, lo, c in rows:
        if ts < t_entry:
            continue
        held = (ts - t_entry) / 60
        last = (ts, c)
        if limit_min and held >= limit_min:
            return cash + sell(qty, o) - USD, f"time {limit_min:g}m", held
        if o <= stop or lo <= stop:
            px = min(o, stop)
            return cash + sell(qty, px) - USD, "breakeven stop" if steps else "stop", held
        if trailing and lo <= high * (1 - rules["trail"] / 100):
            px = min(o, high * (1 - rules["trail"] / 100))
            return cash + sell(qty, px) - USD, "trailing stop", held
        if tp and h >= entry * (1 + tp / 100):
            return cash + sell(qty, max(o, entry * (1 + tp / 100))) - USD, "take-profit", held
        while steps < len(ladder) and h >= entry * (1 + ladder[steps][0] / 100):
            q = qty * ladder[steps][1]
            cash += sell(q, entry * (1 + ladder[steps][0] / 100))
            qty -= q
            steps += 1
            stop = max(stop, entry * 1.02)
        high = max(high, h)
        if rules.get("trail_after") and high >= entry * (1 + rules["trail_after"] / 100):
            trailing = True
    if last is None:
        return None
    return cash + sell(qty, last[1]) - USD, "data ended", (last[0] - t_entry) / 60


WILD = {"stop": 30, "ladder": [[50, 0.33], [95, 0.5]], "trail": 30, "trail_after": 50.1}
QUICK = {"stop": 30, "tp": 15, "trail": 30}
HOLD = {"stop": 100}                                   # no stop, no target: just the clock


def stats(res):
    res = [r for r in res if r]
    if not res:
        return {"n": 0}
    pn = [r[0] for r in res]
    return {"n": len(pn), "wins": sum(p > 0 for p in pn), "total": round(sum(pn), 2), "avg": round(statistics.mean(pn), 3),
            "median": round(statistics.median(pn), 2), "worst": round(min(pn), 2), "best": round(max(pn), 2),
            "halved": sum(p <= -USD / 2 for p in pn), "doubled": sum(p >= USD for p in pn),
            "top3": round(sum(sorted(pn)[-3:]), 2)}


def q1(u):
    out, rows_out = {}, []
    limits = [240, 360, 480, 720, 0]
    for x in u["trades"]:
        ps = sorted(u["pairs"].get(x["mint"]) or [], key=lambda p: -(p["liq"] or 0))
        rows = candles(f"trade-{ps[0]['pair']}-{int(x['t_entry'])}") if ps else None
        if not rows or not x["entry"]:
            continue
        # our real fill already includes fees; back out the mid so sim() can charge them the same way
        mid = x["entry"]
        r = {"sym": x["sym"], "lane": x["lane"], "actual_pct": round(x["pnl_pct"], 1), "actual_reason": x["reason"],
             "held": round(x["held"]), "end_h": round((rows[-1][0] - x["t_entry"]) / 3600, 1)}
        for L in limits:
            s = sim(rows, x["t_entry"], mid, WILD, L)
            r[L] = (round(s[0] / USD * 100, 1), s[1], round(s[2])) if s else None
        after = [c for ts, o, h, lo, c in rows if ts >= x["t_exit"]]
        if after and x["reason"].startswith("time stop"):
            px0 = after[0]
            r["after_exit"] = {"max_pct": round(max(h for ts, o, h, lo, c in rows if ts >= x["t_exit"]) / px0 * 100 - 100),
                               "min_pct": round(min(lo for ts, o, h, lo, c in rows if ts >= x["t_exit"]) / px0 * 100 - 100),
                               "end_pct": round(after[-1] / px0 * 100 - 100),
                               "hours": round((rows[-1][0] - x["t_exit"]) / 3600, 1)}
        rows_out.append(r)
    for L in limits:
        out[L] = stats([(r[L][0] / 100 * USD,) if r[L] else None for r in rows_out])
    return out, rows_out


def q2(u):
    locks = json.loads((DIR / "locks.json").read_text()) if (DIR / "locks.json").exists() else {}
    groups = defaultdict(list)
    for m, r in u["young"].items():
        created = r["t"] - r["age"] * 60
        ps = u["pairs"].get(m) or []
        if not ps:
            groups["no pair on DexScreener any more"].append(None)
            continue
        p = min(ps, key=lambda p: abs(p["created"] - created))
        lk = locks.get(p["pair"]) or {}
        locked = float(lk.get("locked") or 0)
        if m.endswith("pump") and p["dex"] == "pumpswap":
            g = "pump.fun graduation (LP burned)"
        elif locked >= 90:
            g = "other launch, LP locked"
        else:
            g = "other launch, LP not locked"
        groups[g].append({"mint": m, "sym": r["sym"], "pool": p["pair"], "created": p["created"], "liq": r["liq"],
                          "locked": locked, "dex": p["dex"], "rows": f"launch-{p['pair']}"})
    rulesets = {"wild rules (4 h)": (WILD, 240), "quick rules (+15%, 45 m)": (QUICK, 45), "hold 1 h": (HOLD, 60),
                "hold 4 h": (HOLD, 240), "hold to ~16 h": (HOLD, 0)}
    out = {}
    for g, toks in groups.items():
        toks = [t for t in toks if t]
        have = [(t, candles(t["rows"])) for t in toks]
        have = [(t, rows) for t, rows in have if rows]       # [] = GeckoTerminal has no candles at all: unknown, left out
        out[g] = {"tokens": len(toks), "with_candles": len(have),
                  "no_candles": sum(1 for t in toks if candles(t["rows"]) == [])}
        for delay in (1, 2, 5):
            for slip in (0.02, 0.05):
                for name, (rules, L) in rulesets.items():
                    res = []
                    for t, rows in have:
                        t_in = t["created"] + delay * 60
                        at = [r for r in rows if r[0] >= t_in - 59]
                        if not at:
                            res.append((-USD, "no trades after launch", 0))   # nobody traded it: a total loss
                            continue
                        res.append(sim(at, at[0][0], at[0][1], rules, L, slip))
                    out[g][f"{delay}m {slip:.0%} {name}"] = stats(res)
    return out, {g: len([t for t in v if t]) for g, v in groups.items()}


if __name__ == "__main__":
    u = json.loads((DIR / "universe.json").read_text())
    a, rows = q1(u)
    b, counts = q2(u)
    OUT.with_suffix(".json").write_text(json.dumps({"q1": a, "q1_trades": rows, "q2": b, "counts": counts}, indent=1))
    lines = ["1. wild rules, the time limit (per $10 trade, from the real entry price)"]
    for L, s in a.items():
        lines.append(f"  limit {('%dh' % (L // 60)) if L else 'none':5}: {s}")
    for r in rows:
        lines.append(f"  {r['sym']:12} {r['lane']:11} actual {r['actual_pct']:+6.1f}% ({r['actual_reason'][:16]}, {r['held']}m) | "
                     + " | ".join(f"{('%dh' % (L // 60)) if L else 'none'} {r[L][0]:+6.1f}%" if r[L] else "-" for L in (240, 480, 720, 0))
                     + (f" | after our exit: max {r['after_exit']['max_pct']:+}% min {r['after_exit']['min_pct']:+}% "
                        f"end {r['after_exit']['end_pct']:+}% ({r['after_exit']['hours']}h)" if r.get("after_exit") else ""))
    lines.append("")
    lines.append("2. buying at launch")
    for g, d in b.items():
        lines.append(f"  {g}: {d['tokens']} tokens, {d['with_candles']} with candles")
        for k, s in d.items():
            if isinstance(s, dict) and s.get("n"):
                lines.append(f"    {k:34} n {s['n']:3} wins {s['wins']:3} total ${s['total']:+8.2f} avg ${s['avg']:+6.2f} "
                             f"median ${s['median']:+6.2f} halved {s['halved']:3} doubled {s['doubled']:3} top3 ${s['top3']:+7.2f}")
    OUT.with_suffix(".md").write_text("```\n" + "\n".join(lines) + "\n```\n")
    print("\n".join(lines))
