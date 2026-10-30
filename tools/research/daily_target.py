"""A daily profit target (the user's idea, 30 Oct): trade until the day is up 15%, stop, start the next day from the new
balance. Does stopping at a target make money, and what bet size and edge would it take?

Exploration, not evidence for any gate. Thirty-day paths resampled from four sets of real trade results: the development
history (never the hold-out, which is used up), everything the paper `router` lane did live, last night's router alone,
and the real-money trades. It's generous to the plan: trades are independent (real ones cluster, so real bad days are
worse), they run one after another, and a bigger balance never moves the price.

    .venv/bin/python tools/research/daily_target.py
"""
from __future__ import annotations

import glob
import json
import random
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tools/research")]

import hist                                            # noqa: E402
from nightshift.research import sim, walkforward as wf  # noqa: E402

DAYS, PER_DAY, PATHS = 30, 25, 5000
TARGET = 0.15
PLAN_END = 100 * (1 + TARGET) ** DAYS


def exits(pattern: str) -> list[dict]:
    out = []
    for path in sorted(glob.glob(str(ROOT / pattern))):
        for line in open(path, errors="ignore"):
            if '"e":"exit"' in line:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    pass
    return out


def history() -> list[float]:
    """The development baseline at median costs, as the portfolio took them (the hold-out's dates aren't loaded)."""
    t0 = min(g["t"] for g in hist.graduations())
    data, _ = hist.load(t0, hist.DEV_END)
    rules = sim.Rules("profile")
    sigs, _ = hist.priced(data, "median", rules)
    taken, _ = wf.portfolio(sigs, rules)
    return [t["net"] for t in taken]


def path(rets, size, target, loss_limit, rng, per_day=PER_DAY):
    eq, hit, down, low = 100.0, 0, 0, 100.0
    for _ in range(DAYS):
        start = eq
        for r in rng.choices(rets, k=per_day):
            eq *= 1 + size * r
            if target and eq >= start * (1 + target):
                hit += 1
                break
            if loss_limit and eq <= start * (1 - loss_limit):
                break
        down += eq < start
        low = min(low, eq)
    return eq, hit, down, low


def run(rets, size, target=TARGET, loss_limit=0.0, seed=30, per_day=PER_DAY):
    rng = random.Random(seed)
    rs = [path(rets, size, target, loss_limit, rng, per_day) for _ in range(PATHS)]
    ends = [r[0] for r in rs]
    return {"hit": sum(r[1] for r in rs) / (PATHS * DAYS) * 100, "down": sum(r[2] for r in rs) / (PATHS * DAYS) * 100,
            "median": statistics.median(ends), "mean": statistics.mean(ends), "up": sum(e > 100 for e in ends) / PATHS * 100,
            "half": sum(r[3] <= 50 for r in rs) / PATHS * 100, "plan": sum(e >= PLAN_END for e in ends) / PATHS * 100}


def main() -> None:
    sets = {"history, 90 days": history(),
            "router lane, all live": [e["pnl_pct"] for e in exits("logs/dryrun/router-*.jsonl")],
            "router lane, last night": [e["pnl_pct"] for e in exits("logs/dryrun/router-20261029-194142.jsonl")],
            "real money": [e["pnl_pct"] for e in exits("logs/live-real-*.jsonl")]}
    print("## The trades\n\n| set | trades | avg | median | won | worst | best |\n|---|---:|---:|---:|---:|---:|---:|")
    for name, v in sets.items():
        print(f"| {name} | {len(v)} | {statistics.mean(v):+.2f}% | {statistics.median(v):+.2f}% | "
              f"{sum(x > 0 for x in v) / len(v) * 100:.0f}% | {min(v):+.1f}% | {max(v):+.1f}% |")

    print(f"\n## Stop at +15%, next day from the new balance ({DAYS} days, {PER_DAY} trades a day available, {PATHS} paths)\n")
    print("| trades from | bet | days at +15% | losing days | median after 30 days | ends above $100 | fell to $50 at some point | "
          f"reached ${PLAN_END:,.0f} |\n|---|---:|---:|---:|---:|---:|---:|---:|")
    for name, v in sets.items():
        rets = [x / 100 for x in v]
        for size in (0.03, 0.10, 0.25, 0.50):
            r = run(rets, size)
            print(f"| {name} | {size:.0%} | {r['hit']:.0f}% | {r['down']:.0f}% | ${r['median']:,.2f} | {r['up']:.0f}% | {r['half']:.0f}% | {r['plan']:.1f}% |")

    print("\n## Does the stop itself help? The same trades without it (10% bet)\n")
    print("| trades from | with stop: median | with stop: average | no stop: median | no stop: average |\n|---|---:|---:|---:|---:|")
    for name, v in sets.items():
        rets = [x / 100 for x in v]
        a, b = run(rets, 0.10), run(rets, 0.10, target=0.0)
        print(f"| {name} | ${a['median']:,.2f} | ${a['mean']:,.2f} | ${b['median']:,.2f} | ${b['mean']:,.2f} |")

    print("\n## With today's 5% daily loss limit as well\n")
    print("| trades from | bet | days at +15% | median after 30 days | fell to $50 at some point |\n|---|---:|---:|---:|---:|")
    for name, v in sets.items():
        rets = [x / 100 for x in v]
        for size in (0.10, 0.50):
            r = run(rets, size, loss_limit=0.05)
            print(f"| {name} | {size:.0%} | {r['hit']:.0f}% | ${r['median']:,.2f} | {r['half']:.0f}% |")

    print("\n## How often a day reaches +5% (where the floor would arm), and +15%\n")
    print("| trades from | bet | trades a day | days at +5% | days at +15% |\n|---|---:|---:|---:|---:|")
    for name, v in sets.items():
        rets = [x / 100 for x in v]
        for size, per_day in ((0.03, 8), (0.03, 25), (0.10, 25)):
            print(f"| {name} | {size:.0%} | {per_day} | {run(rets, size, target=0.05, per_day=per_day)['hit']:.1f}% | "
                  f"{run(rets, size, per_day=per_day)['hit']:.1f}% |")

    print("\n## What the plan would need\n")
    for size in (0.03, 0.10, 0.25, 0.50):
        need = (1.15 ** (1 / PER_DAY) - 1) / size * 100
        print(f"- at a {size:.0%} bet: {need:+.1f}% on the average trade, all {PER_DAY} a day")

    liq = {"wild": [], "quick": []}
    for path_ in sorted(glob.glob(str(ROOT / "logs/dryrun/router-*.jsonl"))):
        for line in open(path_, errors="ignore"):
            if '"e":"enter"' in line:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("playbook") in liq and e.get("liq"):
                    liq[e["playbook"]].append(e["liq"])
    med = {k: statistics.median(v) for k, v in liq.items() if v}
    print(f"\n## How far it scales\n\nMedian pool the router lane bought into: wild ${med.get('wild', 0):,.0f} ({len(liq['wild'])} buys), "
          f"quick ${med.get('quick', 0):,.0f} ({len(liq['quick'])} buys).\n")
    print("| balance | reached on day | 10% bet | your buy pays over the price, wild pool | quick pool |\n|---:|---:|---:|---:|---:|")
    for bal in (1_000, 10_000, 100_000, 1_000_000):
        day, eq = 0, 100.0
        while eq < bal:
            eq *= 1 + TARGET
            day += 1
        x = bal * 0.10
        print(f"| ${bal:,} | {day} | ${x:,.0f} | {x / (med.get('wild', 1) / 2) * 100:.1f}% | {x / (med.get('quick', 1) / 2) * 100:.1f}% |")
    print(f"\nThe plan on paper: ${100 * 1.15 ** 7:,.0f} after a week, ${PLAN_END:,.0f} after 30 days, ${100 * 1.15 ** 90:,.0f} after 90.")


if __name__ == "__main__":
    main()
