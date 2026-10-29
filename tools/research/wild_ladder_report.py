"""Read logs/research/wild_ladder.json: what wilder tokens, 30% stops and selling in steps would have done.

  .venv/bin/python tools/research/wild_ladder_report.py      # also writes logs/research/wild_ladder.md
"""
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
D = json.loads((ROOT / "logs/research/wild_ladder.json").read_text())
R = D["results"]
LIVE = {"max_vol": 14, "stop_max": 22, "run_up": 3, "exit": "tp15_45m", "size": "risk1"}
lines = []


def say(s=""):
    lines.append(s)
    print(s)


def tot(r):
    return r["am"]["pnl"] + r["pm"]["pnl"]


def row(name, r):
    a, b = r["am"], r["pm"]
    return (f"{name:34} morning {a['pnl']:+6.2f} ({a['n']:2}t {a['w']:2}w) | later {b['pnl']:+6.2f} ({b['n']:2}t {b['w']:2}w)"
            f" | total {tot(r):+6.2f} | worst dip {min(a['dd'], b['dd']):.1f}%")


def find(**p):
    want = {**LIVE, **p}
    return next(r for r in R if r["p"] == want)


def label(p):
    return " ".join(f"{k}={v}" for k, v in p.items() if LIVE.get(k) != v) or "live rules"


say(f"{len(R)} combinations · tapes {D['tapes'][0][5:18]} .. {D['tapes'][-1][5:18]} · split at {D['split']}")
say("$ per $100 · fills include ~0.9% pool fee a side · 'worst dip' = the deepest fall from a high in either half\n")

say("THE LIVE RULES AND YOUR IDEA")
base = find()
say(row("live rules (vol 14%, stop 22%)", base))
for mv in (25, 30, 40, 0):
    for ex in ("tp15_45m", "yours_2h", "yours_4h"):
        for sz in ("risk1", "flat10"):
            say(row(f"vol {mv or 'any'}% stop 30% {ex} {sz}", find(max_vol=mv, stop_max=30, exit=ex, size=sz)))
say()

say("ONE SETTING AT A TIME (average over every other setting)")
for k in ("max_vol", "stop_max", "run_up", "exit", "size"):
    groups = defaultdict(list)
    for r in R:
        groups[r["p"][k]].append(r)
    for v, rs in groups.items():
        am = sum(r["am"]["pnl"] for r in rs) / len(rs)
        pm = sum(r["pm"]["pnl"] for r in rs) / len(rs)
        both = sum(1 for r in rs if r["am"]["pnl"] > 0 and r["pm"]["pnl"] > 0) / len(rs)
        n = sum(r["am"]["n"] + r["pm"]["n"] for r in rs) / len(rs)
        say(f"  {k:9} {str(v):10} morning {am:+6.2f}  later {pm:+6.2f}  both halves positive {both:4.0%}  trades {n:4.1f}")
    say()

say("BEST CASE (picked with hindsight: not something to expect going forward)")
best = max(R, key=tot)
say(row("best total", best) + "\n    " + label(best["p"]))
ba, bp = max(R, key=lambda r: r["am"]["pnl"]), max(R, key=lambda r: r["pm"]["pnl"])
say(row("best morning -> its later half", ba) + "\n    " + label(ba["p"]))
say(row("best later half -> its morning", bp) + "\n    " + label(bp["p"]))
for h in ("am", "pm"):
    for t in best[h]["trades"]:
        say(f"      {time.strftime('%H:%M', time.localtime(t['t']))} {t['sym']:12} {t['pct']:+7.1f}%  ${t['usd']:+6.2f}  "
            f"{t['why']} after {t['held']}m")
say()

say("ROBUST: positive in both halves, ranked by the worse half")
rob = sorted((r for r in R if r["am"]["pnl"] > 0 and r["pm"]["pnl"] > 0), key=lambda r: -min(r["am"]["pnl"], r["pm"]["pnl"]))
say(f"  {len(rob)} of {len(R)} combinations")
for r in rob[:10]:
    say(row("", r) + "\n    " + label(r["p"]))
say()

say("WHAT THE LOOSER RULES WOULD HAVE ADDED (any volatility, 30% stops, chase to 10%, your steps over 4 h, $10 a trade)")
loose = find(max_vol=0, stop_max=30, run_up=10, exit="yours_4h", size="flat10")
have = {(t["mint"], round(t["t"] / 600)) for h in ("am", "pm") for t in base[h]["trades"]}
extra = [t for h in ("am", "pm") for t in loose[h]["trades"] if (t["mint"], round(t["t"] / 600)) not in have]
for t in sorted(extra, key=lambda t: t["t"]):
    say(f"  {time.strftime('%H:%M', time.localtime(t['t']))} {t['sym']:12} {t['pct']:+7.1f}%  ${t['usd']:+6.2f}  {t['why']} after {t['held']}m")
w = [t for t in extra if t["usd"] > 0]
say(f"  {len(extra)} extra trades: {len(w)} won ${sum(t['usd'] for t in w):+.2f}, {len(extra) - len(w)} lost "
    f"${sum(t['usd'] for t in extra if t['usd'] <= 0):+.2f}")
say()

say("SNARKS in any combination")
snarks = [(r, t) for r in R for h in ("am", "pm") for t in r[h]["trades"] if t["sym"] == "$SNARKS"]
if not snarks:
    say("  never bought by any combination")
seen = set()
for r, t in snarks:
    k = (t["t"], t["why"], t["pct"])
    if k in seen:
        continue
    seen.add(k)
    say(f"  {time.strftime('%H:%M', time.localtime(t['t']))} {t['pct']:+7.1f}% {t['why']} after {t['held']}m · e.g. {label(r['p'])}")

(ROOT / "logs/research/wild_ladder.md").write_text("```\n" + "\n".join(lines) + "\n```\n")
