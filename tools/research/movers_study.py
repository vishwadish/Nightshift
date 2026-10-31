#!/usr/bin/env python3
"""Did coins on the Solana top-movers signal keep rising? 30 days of hourly prices, the pre-registered signal, no look-ahead.

  .venv/bin/python tools/research/movers_study.py [--out logs/research/2026-10-30-top-movers-study.md]

Each hour, using only prices known at that hour, it ranks the list by 24h change and applies the signal exactly as fixed in
logs/research/PREREGISTERED-2026-10-30-top-movers.md: top 30, at least $50k of volume, at least +20%, one episode per 24 hours
off the signal. Entry is the next hour's price. No threshold here was chosen from these results, and none may be: this is
context, and it doesn't count toward that document's test, which is judged only on episodes after its count starts.

Costs about one credit per coin, once: answers are kept in logs/research/movers-history/.

It can't escape survivorship: the coins are today's top 250, so anything that collapsed and fell off the list isn't here, which
flatters every number. Hourly prices can't show the first 30 minutes, and there's no liquidity history, so costs are a flat figure.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT))

from nightshift.feeds.coingecko import find_key                      # noqa: E402
from nightshift.feeds.http import RateLimitedClient                  # noqa: E402
from nightshift.movers.coingecko import PRO, parse_markets, parse_platforms    # noqa: E402

CACHE = ROOT / "logs" / "research" / "movers-history"
TOP_N, MIN_VOL, MIN_GAIN, REARM_H = 30, 50_000.0, 20.0, 24
HORIZONS = (1, 4, 24)
# A $3 trade in a pool over $133k, in the paper-fill model: 0.33% a leg, and $0.03 of network fee a leg is 2% of $3 in all.
COST_PCT = 2.66
BIG_COST_PCT = 0.76                                                  # the same at $100: network fees stop mattering so much


async def fetch(http, path: str, name: str):
    f = CACHE / f"{name}.json"
    if f.exists():
        return json.loads(f.read_text())
    doc = await http.get_json(PRO + path, retries=3)
    if doc is not None:
        CACHE.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(doc, separators=(",", ":")))
    return doc


def hourly(rows) -> dict[int, float]:
    """[[ms, value], ...] -> {hour: the last value in that hour}."""
    out = {}
    for ms, v in rows or []:
        if v:
            out[int(ms // 3_600_000)] = float(v)
    return out


def episodes(prices: dict[str, dict[int, float]], vols: dict[str, dict[int, float]]) -> list[dict]:
    """The signal, hour by hour, reading nothing later than that hour. What came after is only read from an episode's own entry."""
    hours = sorted({h for p in prices.values() for h in p})
    last_signal: dict[str, int] = {}
    out = []
    for h in hours:
        gains = []
        for c, p in prices.items():
            now, then = p.get(h), p.get(h - 24)
            if now and then and vols[c].get(h, 0) >= MIN_VOL:
                gains.append(((now / then - 1) * 100, c))
        gains.sort(reverse=True)
        for rank, (g, c) in enumerate(gains[:TOP_N], 1):
            if g < MIN_GAIN:
                break
            prev = last_signal.get(c)
            last_signal[c] = h
            if prev is not None and h - prev < REARM_H:
                continue
            out.append({"coin": c, "h": h, "gain": g, "rank": rank})
    return out


def forward(eps: list[dict], prices: dict[str, dict[int, float]]) -> None:
    for e in eps:
        p, entry_h = prices[e["coin"]], e["h"] + 1
        entry = p.get(entry_h)
        e["entry"] = entry
        e["marks"] = {}
        if not entry:
            continue
        for k in HORIZONS:
            there = p.get(entry_h + k)
            if not there:
                continue
            path = [p[x] for x in range(entry_h, entry_h + k + 1) if x in p]
            others = [q[entry_h + k] / q[entry_h] - 1 for q in prices.values() if q.get(entry_h) and q.get(entry_h + k)]
            gross = (there / entry - 1) * 100
            e["marks"][k] = {"gross": gross, "excess": gross - statistics.median(others) * 100, "best": (max(path) / entry - 1) * 100, "worst": (min(path) / entry - 1) * 100}


def boot(rows: list[tuple[str, float]], n: int = 4000, seed: int = 7) -> tuple[float, float]:
    """95% interval of the mean, resampling whole days: movers on one day move together, so they aren't separate evidence."""
    by_day = defaultdict(list)
    for day, x in rows:
        by_day[day].append(x)
    days, rng, means = list(by_day), random.Random(seed), []
    for _ in range(n):
        xs = [x for d in rng.choices(days, k=len(days)) for x in by_day[d]]
        means.append(statistics.fmean(xs))
    means.sort()
    return means[int(n * 0.025)], means[int(n * 0.975)]


def day(h: int) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(h * 3600))


def stats(eps: list[dict], k: int) -> dict | None:
    rows = [e for e in eps if k in e["marks"]]
    if len(rows) < 5:
        return None
    gross = [e["marks"][k]["gross"] for e in rows]
    excess = [e["marks"][k]["excess"] for e in rows]
    rows_sorted = sorted(rows, key=lambda e: e["h"])
    half = len(rows_sorted) // 2
    return {"n": len(rows), "coins": len({e["coin"] for e in rows}), "days": len({day(e["h"]) for e in rows}), "gross": statistics.fmean(gross), "median": statistics.median(gross),
            "up": sum(x > 0 for x in gross) / len(gross) * 100, "excess": statistics.fmean(excess), "ci": boot([(day(e["h"]), e["marks"][k]["gross"]) for e in rows]),
            "excess_ci": boot([(day(e["h"]), e["marks"][k]["excess"]) for e in rows]),
            "first": statistics.fmean(e["marks"][k]["gross"] for e in rows_sorted[:half]), "second": statistics.fmean(e["marks"][k]["gross"] for e in rows_sorted[half:]),
            "no_top3": statistics.fmean(sorted(gross)[:-3]), "best": statistics.fmean(e["marks"][k]["best"] for e in rows), "worst": statistics.fmean(e["marks"][k]["worst"] for e in rows)}


def report(eps: list[dict], universe: int, first_h: int, last_h: int, credits: int | None) -> str:
    lines = ["# Solana top movers: 30-day event study (30 Oct 2026)", "",
             "**Exploratory, and it doesn't count toward any test.** It applies the signal fixed in `PREREGISTERED-2026-10-30-top-movers.md`, with no threshold chosen from these results: "
             f"top {TOP_N}, at least ${MIN_VOL:,.0f} of volume, at least +{MIN_GAIN:g}% in 24h, one episode per {REARM_H} hours off the signal. Entry is the next hour's price.", "",
             f"Today's top {universe} `solana-ecosystem` coins, {day(first_h)} to {day(last_h)}, hourly: {len(eps)} episodes in {len({e['coin'] for e in eps})} coins." + (f" Cost {credits} credits." if credits is not None else ""), "",
             "## After the signal", "",
             f"Gross is before costs. Costs are a flat {COST_PCT}% for a $3 trade (the paper-fill model, pools over $133k), or {BIG_COST_PCT}% at $100. Excess is against the median of all {universe} coins over the same hours.", "",
             f"| Horizon | n | Coins | Days | Mean gross | 95% (by day) | Median | Up | Mean excess | 95% (by day) | After ${3} costs | After $100 costs | 1st half | 2nd half | Without best 3 | Avg best | Avg worst |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for k in HORIZONS:
        s = stats(eps, k)
        if s:
            lines.append(f"| {k}h | {s['n']} | {s['coins']} | {s['days']} | {s['gross']:+.2f}% | {s['ci'][0]:+.2f} to {s['ci'][1]:+.2f} | {s['median']:+.2f}% | {s['up']:.0f}% | {s['excess']:+.2f}% | {s['excess_ci'][0]:+.2f} to {s['excess_ci'][1]:+.2f} | "
                         f"{s['gross'] - COST_PCT:+.2f}% | {s['gross'] - BIG_COST_PCT:+.2f}% | {s['first']:+.2f}% | {s['second']:+.2f}% | {s['no_top3']:+.2f}% | {s['best']:+.1f}% | {s['worst']:+.1f}% |")
    lines += ["", "## By the size of the gain when it was detected", "", "Descriptive only: this isn't a search for a better threshold, and none may be taken from it. Mean gross, with the number of episodes.", "",
              "| 24h gain at detection | n | 1h | 4h | 24h | 24h median | 24h up |", "|---|---:|---:|---:|---:|---:|---:|"]
    for lo, hi in ((20, 30), (30, 50), (50, 100), (100, 1e9)):
        group = [e for e in eps if lo <= e["gain"] < hi]
        cells = []
        for k in HORIZONS:
            rows = [e["marks"][k]["gross"] for e in group if k in e["marks"]]
            cells.append(f"{statistics.fmean(rows):+.2f}%" if rows else "–")
        rows = [e["marks"][24]["gross"] for e in group if 24 in e["marks"]]
        lines.append(f"| +{lo}% to " + ("+∞" if hi > 1e8 else f"+{hi}%") + f" | {len(group)} | {cells[0]} | {cells[1]} | {cells[2]} | " + (f"{statistics.median(rows):+.2f}% | {sum(x > 0 for x in rows) / len(rows) * 100:.0f}% |" if rows else "– | – |"))
    top = sorted((e for e in eps if 24 in e["marks"]), key=lambda e: e["marks"][24]["gross"])
    lines += ["", "## Best and worst at 24 hours", "", "| Coin | Detected | Gain at detection | 24h later | Best | Worst |", "|---|---|---:|---:|---:|---:|"]
    for e in top[-5:][::-1] + top[:5]:
        m = e["marks"][24]
        lines.append(f"| {e['coin']} | {time.strftime('%m-%d %H:00', time.localtime(e['h'] * 3600))} | {e['gain']:+.0f}% | {m['gross']:+.1f}% | {m['best']:+.1f}% | {m['worst']:+.1f}% |")
    lines += ["", "## What this can't tell you", "",
              f"- **Survivorship flatters every number.** These are the coins in the top {universe} today. Anything that collapsed and fell off the list isn't here, and coins that rose into it recently are.",
              "- It's one month of one market, and movers on the same day move together. That's why the intervals resample whole days.",
              "- Hourly prices: no 5, 15 or 30-minute result, and an entry up to an hour later than a real one. Moves inside the hour are missed, so the best and worst figures understate the swings.",
              "- No history of liquidity or of the safety checks, so costs are a flat estimate and no rule is applied: this is the raw signal, not what Nightshift's rules would have bought.", ""]
    return "\n".join(lines)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "logs" / "research" / "2026-10-30-top-movers-study.md"))
    args = ap.parse_args()
    http = RateLimitedClient(60, timeout=30.0, headers={"x-cg-pro-api-key": find_key()})
    before = (await http.get_json(PRO + "/key")).get("current_total_monthly_calls")
    coins = parse_markets(await fetch(http, "/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=250&page=1&category=solana-ecosystem", "_list"))
    plat = parse_platforms(await fetch(http, "/coins/list?include_platform=true", "_platforms"))
    ids = [c["id"] for c in coins if plat.get(c["id"], {}).get("solana")]
    print(f"{len(coins)} coins on the list, {len(ids)} with a Solana address")
    prices, vols = {}, {}
    for i, cid in enumerate(ids, 1):
        try:
            doc = await fetch(http, f"/coins/{cid}/market_chart?vs_currency=usd&days=30", cid)
        except Exception as e:
            print(f"{cid}: {type(e).__name__}")
            continue
        p = hourly((doc or {}).get("prices"))
        if len(p) > 48:
            prices[cid], vols[cid] = p, hourly((doc or {}).get("total_volumes"))
        if i % 50 == 0:
            print(f"{i}/{len(ids)}", flush=True)
    eps = episodes(prices, vols)
    forward(eps, prices)
    after = (await http.get_json(PRO + "/key")).get("current_total_monthly_calls")
    hours = [h for p in prices.values() for h in p]
    text = report(eps, len(prices), min(hours), max(hours), after - before)
    Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    asyncio.run(main())
