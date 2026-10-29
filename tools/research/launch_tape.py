"""Buying at launch, from the 15-second tapes plus today's DexScreener price (no GeckoTerminal calls needed).

  .venv/bin/python tools/research/launch_tape.py      # needs logs/research/launch/universe.json and now.json

Every token the tapes first saw within 10 minutes of its pool going live (GeckoTerminal's new-pools list: a random
sample of launches, whatever became of them) is bought at the first price the tape has for it (1-4 minutes after
launch, median 2), $10, pool fee 1.1% a side + $0.03 + 2% launch slippage on the buy. Every buy and sell goes
through the bot's pool model at the pool's liquidity at that moment, so a drained pool's silly price (a "100,000x"
with $50 left in it) pays only what's left in it. Then:
  hold          sold at today's DexScreener price for the same pool (2-28 hours later)
  quick rules   30% stop, +15% target, 45-minute limit, on the tape's 15-second prices
  stop only     30% stop on the tape, else today's price
A trade the tape stopped recording before its rules decided is marked "undecided" and valued at today's price.
"""
import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path
import glob

ROOT = Path(__file__).resolve().parents[2]
DIR = ROOT / "logs/research/launch"
FEE, NET, USD, SLIP = 0.011, 0.03, 10.0, float(sys.argv[1]) if len(sys.argv) > 1 else 0.02


sys.path.insert(0, str(ROOT))
from nightshift import amm  # noqa: E402


def pnl(entry_mid, entry_liq, exit_mid, exit_liq):
    qty = amm.buy(USD, entry_mid * (1 + SLIP), entry_liq, FEE * 100, NET).qty
    return amm.sell(qty, exit_mid, exit_liq, FEE * 100, NET).usd - USD if exit_mid > 0 and exit_liq > 0 else -USD


u = json.loads((DIR / "universe.json").read_text())
now = json.loads((DIR / "now.json").read_text())
path = defaultdict(list)
for f in sorted(glob.glob(str(ROOT / "logs/dryrun/tape-2026*.jsonl"))):
    for line in open(f):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r["mint"] in u["young"]:
            path[r["mint"]].append((r["t"], r["p"], r["liq"]))

groups = defaultdict(list)
for m, r in u["young"].items():
    created = r["t"] - r["age"] * 60
    ps = u["pairs"].get(m) or []
    pool = min(ps, key=lambda p: abs(p["created"] - created)) if ps else None
    if not pool:
        g = "gone from DexScreener"
    elif m.endswith("pump") and pool["dex"] == "pumpswap":
        g = "pump.fun graduation (LP burned)"
    elif pool["dex"] == "meteora":
        g = "Meteora pool"
    elif pool["dex"] == "pumpswap":
        g = "PumpSwap pool, not pump.fun"
    else:
        g = "Raydium / Orca pool"
    pts = sorted(path[m])
    if not pts:
        continue
    t0, p0, l0 = pts[0]
    nw = next((x for x in now["pairs"].get(m, []) if pool and x["pair"] == pool["pair"]), None)
    nowp, nowl = (nw["price"], nw["liq"] or 0) if nw else (0.0, 0.0)
    hold = pnl(p0, l0, nowp, nowl)
    # quick rules on the tape
    entry = p0 * (1 + SLIP)
    quick, how = None, "undecided"
    for t, p, liq in pts[1:]:
        if p <= entry * 0.70 or liq < l0 * 0.70:            # the stop, or the bot's liquidity-pulled exit
            quick, how = pnl(p0, l0, p, liq), "stop"
            break
        if p >= entry * 1.15:
            quick, how = pnl(p0, l0, p, liq), "target"
            break
        if t - t0 >= 45 * 60:
            quick, how = pnl(p0, l0, p, liq), "time"
            break
    stop_only = next((pnl(p0, l0, p, liq) for t, p, liq in pts[1:] if p <= entry * 0.70 or liq < l0 * 0.70), None)
    groups[g].append({"sym": r["sym"], "hold": hold, "quick": quick if quick is not None else hold, "how": how,
                      "stop_only": stop_only if stop_only is not None else hold, "x_now": nowp / p0 if p0 else 0,
                      "rec_min": (pts[-1][0] - t0) / 60, "hours": (now["t"] - t0) / 3600})

hours = (max(x[0] for p in path.values() for x in p) - min(x[0] for p in path.values() for x in p)) / 3600
lines = [f"buying at the tape's first price (median 2 min after launch), $10 each, {SLIP:.0%} launch slippage, {hours:.0f} h of tapes"]
for g, xs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
    n = len(xs)
    xn = [x["x_now"] for x in xs]
    lines.append(f"\n{g}: {n} tokens · now vs our entry: median {statistics.median(xn) * 100 - 100:+.0f}% · down 90%+: "
                 f"{sum(v < 0.1 for v in xn)} ({sum(v < 0.1 for v in xn) / n:.0%}) · up 2x+: {sum(v >= 2 for v in xn)} · up 10x+: "
                 f"{sum(v >= 10 for v in xn)} · held {statistics.median(x['hours'] for x in xs):.0f} h (median)")
    for k, label in (("hold", "hold to now"), ("stop_only", "30% stop, else hold"), ("quick", "quick rules")):
        v = [x[k] for x in xs]
        best = sorted(v)[-3:]
        lines.append(f"  {label:20} total ${sum(v):+8.2f} on ${USD * n:,.0f} · avg ${statistics.mean(v):+5.2f} a trade · wins "
                     f"{sum(p > 0 for p in v):3}/{n} · best 3 ${sum(best):+.2f} · without them ${sum(v) - sum(best):+.2f}")
    hw = defaultdict(int)
    for x in xs:
        hw[x["how"]] += 1
    lines.append("  quick rules decided by: " + ", ".join(f"{k} {v}" for k, v in sorted(hw.items())))
print("\n".join(lines))
(ROOT / "logs/research/launch_tape.md").write_text("```\n" + "\n".join(lines) + "\n```\n")
