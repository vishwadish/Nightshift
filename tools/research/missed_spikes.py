"""Every volume spike the scanner flagged, bought anyway at the flag price: what selling in steps would have made.

  .venv/bin/python tools/research/missed_spikes.py     # writes logs/research/missed_spikes.md

No entry rules except one buy per token per hour: skipped, blocked and chased spikes all count, so this is the
upper end of "what we missed". Exits are simulated on the tape's 15 s prices with ~1.9% round-trip costs:
  steps   sell 1/3 at +50%, 1/2 of the rest at +95%; after the first step the stop is breakeven; the rest trails
          30% off its high; 30% stop before that; 4 h limit                         (the idea of 28 Oct, 19:40)
  tp15    sell all at +15%, 22% stop, 45 min limit                                   (the live rules' exits)
"""
import asyncio
import glob
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nightshift.config import load_config  # noqa: E402
from nightshift.replay import load_rug_cache, load_tape, replay_one  # noqa: E402

COST = 1.9          # % round trip (0.95% a side, measured on a $121k pump.fun pool)


def steps(path, p0):
    """path: [(t, price)] from the buy on. -> (% after costs, why, minutes held)."""
    held, cash, stop, high, step = 1.0, 0.0, p0 * 0.70, p0, 0
    for t, p in path:
        high = max(high, p)
        if step == 0 and p >= p0 * 1.50:
            cash += held / 3 * p / p0; held -= held / 3; step, stop = 1, p0 * 1.02
        if step == 1 and p >= p0 * 1.95:
            cash += held / 2 * p / p0; held /= 2; step = 2
        if step and p <= max(stop, high * 0.70):
            return (cash + held * p / p0 - 1) * 100 - COST, "trailing/breakeven" if step else "stop", (t - path[0][0]) / 60
        if not step and p <= stop:
            return (held * p / p0 - 1) * 100 - COST, "stop 30%", (t - path[0][0]) / 60
        if t - path[0][0] >= 4 * 3600:
            break
    t, p = path[-1]
    return (cash + held * p / p0 - 1) * 100 - COST, "time/tape end", (t - path[0][0]) / 60


def tp15(path, p0):
    for t, p in path:
        if p >= p0 * 1.15:
            return 15 - COST, "+15%", (t - path[0][0]) / 60
        if p <= p0 * 0.78:
            return (p / p0 - 1) * 100 - COST, "stop 22%", (t - path[0][0]) / 60
        if t - path[0][0] >= 45 * 60:
            return (p / p0 - 1) * 100 - COST, "45 min", (t - path[0][0]) / 60
    t, p = path[-1]
    return (p / p0 - 1) * 100 - COST, "tape end", (t - path[0][0]) / 60


def main():
    tapes = sorted(glob.glob(str(ROOT / "logs/dryrun/tape-2026*.jsonl")))
    rug = load_rug_cache(tapes, ROOT / "logs/research/rugcheck-extra.json")
    polls = []
    for t in tapes:
        polls += load_tape(t)
    polls.sort(key=lambda x: x[0])
    t0 = polls[0][0]
    series = defaultdict(list)
    for t, snaps in polls:
        for s in snaps:
            series[s.mint].append((t, s.price))
    cfg = load_config(ROOT / "config/live.toml", {"run": {"start_balance": 100, "feed": "live"}})
    _, ev = asyncio.run(replay_one(cfg, polls, rug))
    why = {}                                   # (mint, flag time) -> why the live rules didn't buy
    flags = []
    for i, e in enumerate(ev):
        if e["e"] == "flag":
            flags.append(e)
        elif e["e"] in ("skip", "block", "filter") and flags and flags[-1].get("mint") == e.get("mint"):
            why[(e["mint"], flags[-1]["t"])] = e.get("reason") or e["e"]
        elif e["e"] == "enter" and flags and flags[-1].get("mint") == e.get("mint"):
            why[(e["mint"], flags[-1]["t"])] = "BOUGHT by the live rules"
    rows, last = [], {}
    for f in flags:
        m, t = f["mint"], t0 + f["t"]
        if t - last.get(m, -1e9) < 3600:
            continue
        last[m] = t
        path = [(tt, p) for tt, p in series[m] if tt >= t]
        if len(path) < 4:
            continue
        p0 = path[0][1]
        hi = max(p for tt, p in path if tt - t <= 4 * 3600)
        rows.append({"t": t, "sym": f.get("sym"), "why": why.get((m, f["t"]), "?"), "best": (hi / p0 - 1) * 100,
                     "steps": steps(path, p0), "tp15": tp15(path, p0)})
    out = []

    def say(s=""):
        out.append(s)
        print(s)

    say(f"{len(rows)} spikes flagged (one per token per hour) on {len(tapes)} tapes, {time.strftime('%H:%M', time.localtime(t0))}"
        f" .. {time.strftime('%H:%M', time.localtime(polls[-1][0]))} · bought at the flag price whatever the rules said\n")
    for name in ("steps", "tp15"):
        r = [x[name][0] for x in rows]
        say(f"{name:6} avg {sum(r) / len(r):+6.2f}% a trade · {sum(1 for v in r if v > 0)}/{len(r)} won · "
            f"total on $10 each ${sum(r) / 10:+.2f}")
    hit = [x for x in rows if x["best"] >= 50]
    say(f"\nreached +50% within 4 h: {len(hit)} of {len(rows)} · +95%: {sum(1 for x in rows if x['best'] >= 95)}"
        f" · +15%: {sum(1 for x in rows if x['best'] >= 15)}")
    say("\nby why the live rules didn't buy:")
    groups = defaultdict(list)
    for x in rows:
        k = x["why"].split(" (")[0].split(":")[0]
        k = "too volatile" if k.startswith("too volatile") else k[:48]
        groups[k].append(x)
    for k, xs in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        s = sum(x["steps"][0] for x in xs) / len(xs)
        q = sum(x["tp15"][0] for x in xs) / len(xs)
        say(f"  {k:50} n={len(xs):3}  steps {s:+6.2f}%  tp15 {q:+6.2f}%  reached +50%: {sum(1 for x in xs if x['best'] >= 50)}")
    say("\nevery spike that reached +50% (best case: the ones a $10 buy with steps would have turned into most money)")
    for x in sorted(hit, key=lambda x: -x["best"]):
        say(f"  {time.strftime('%H:%M', time.localtime(x['t']))} {x['sym']:12} best {x['best']:+7.1f}% · steps {x['steps'][0]:+7.1f}% "
            f"({x['steps'][1]}, {x['steps'][2]:.0f}m) · tp15 {x['tp15'][0]:+6.1f}% · {x['why'][:60]}")
    (ROOT / "logs/research/missed_spikes.md").write_text("```\n" + "\n".join(out) + "\n```\n")


if __name__ == "__main__":
    main()
