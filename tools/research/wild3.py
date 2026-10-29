"""Third pass on 28 Oct: selling in steps with a FAST entry: buy on the first spike, no 8-minute volatility wait.

  .venv/bin/python tools/research/wild3.py      # writes logs/research/wild3.json, then prints the comparison

missed_spikes.py: bought at the first flag, steps made +0.5%/trade on all 186 spikes (+15% take-profit: -2.7%), carried
by 9 runners. In the real replays the bot waits ~8 min to measure volatility and starts trailing at +1R, and the steps
exit lost. This puts the fast entry into the real engine (rug check, slots, costs, a poll of latency all included).
"""
import itertools
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wild_ladder as w  # noqa: E402

STEPS = [[50, 0.33], [95, 0.5]]
EXITS = {
    "tp15": {"take_profit_pct": 15, "ladder": [], "time_stop_min": 45, "trail_after_r": 1.0},
    "steps": {"take_profit_pct": 0, "take_profit_r": 99, "ladder": STEPS, "time_stop_min": 240},
    "steps_free20": {"take_profit_pct": 0, "take_profit_r": 99, "ladder": STEPS, "time_stop_min": 240,
                     "flat_time_stop_min": 20, "flat_min_r": 0.2},
}
GRID = {"stop": [20, 30], "trail_from": ["1R", "step1"], "exit": list(EXITS), "run_up": [3, 10, 0], "vol_cap": [14, 0],
        "rug": ["strict", "looser"], "size": ["flat10"]}
RUGS = {"strict": {}, "looser": {"max_insider_pct": 15, "max_top10_pct": 35, "min_holders": 200, "max_rugcheck_score": 80}}


def overrides(p):
    ex = {"stop_mode": "fixed", "stop_pct": p["stop"], "stop_max_pct": p["stop"], "tp1_r": 0, "trail_vol_mult": 0,
          "trail_pct": 30, "max_concurrent": 5, **EXITS[p["exit"]]}
    if p["trail_from"] == "step1":                 # no trailing stop until the first step (+50%)
        ex["trail_after_r"] = 50 / p["stop"]
    sizer = {"mode": "fixed_pct", "fixed_pct": 10, "max_position_pct": 10} if p["size"] == "flat10" else {}
    return {"run": {"start_balance": 100, "feed": "live"}, "exec": ex, "sizer": sizer, "rug": RUGS[p["rug"]],
            "scanner": {"require_vol": False, "max_entry_vol_pct": p["vol_cap"], "max_run_up_pct": p["run_up"]}}


def run(p):
    if w._halves is None:
        w._halves = w.halves()
    cfg = w.load_config(w.ROOT / "config/live.toml", overrides(p))
    out = {"p": p}
    for half, polls in w._halves.items():
        r = w.replay(cfg, [polls], w.RUG)
        out[half] = {"pnl": r["pnl_usd"], "n": r["trades"], "w": r["wins"], "worst": r["worst_trade_usd"],
                     "best": r["best_trade_usd"],
                     "trades": [{"sym": e["sym"], "pct": round(e["pnl_pct"], 1), "usd": round(e["pnl_usd"], 2),
                                 "why": e["reason"].split(" (")[0], "held": round(e["held_min"])} for e in r["trade_list"]]}
    return out


def tot(r):
    return r["am"]["pnl"] + r["pm"]["pnl"]


def show(r):
    a, b = r["am"], r["pm"]
    return (f"morning {a['pnl']:+6.2f} ({a['n']:2}t {a['w']:2}w) | later {b['pnl']:+6.2f} ({b['n']:2}t {b['w']:2}w) | "
            f"total {tot(r):+6.2f} | best/worst trade ${max(a['best'], b['best']):+.2f}/${min(a['worst'], b['worst']):+.2f}\n    "
            + " ".join(f"{k}={v}" for k, v in r["p"].items()))


if __name__ == "__main__":
    out = w.ROOT / "logs/research/wild3.json"
    if "--report" not in sys.argv:
        combos = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
        print(f"{len(combos)} combinations", flush=True)
        with ProcessPoolExecutor(6) as pool:
            res = list(pool.map(run, combos, chunksize=2))
        out.write_text(json.dumps(res))
    res = json.loads(out.read_text())
    print("\nEACH SETTING, averaged over the others (total $ per $100 · share positive in both halves)")
    for k in GRID:
        for v in GRID[k]:
            rs = [r for r in res if r["p"][k] == v]
            print(f"  {k:10} {str(v):13} {sum(map(tot, rs)) / len(rs):+6.2f}   "
                  f"{sum(1 for r in rs if r['am']['pnl'] > 0 and r['pm']['pnl'] > 0) / len(rs):4.0%}")
    print("\nTOP 10 by the worse half")
    for r in sorted(res, key=lambda r: -min(r["am"]["pnl"], r["pm"]["pnl"]))[:10]:
        print(show(r))
    b = max(res, key=tot)
    print("\nBEST TOTAL (hindsight)\n" + show(b))
    for h in ("am", "pm"):
        for t in b[h]["trades"]:
            print(f"      {h} {t['sym']:12} {t['pct']:+7.1f}%  ${t['usd']:+6.2f}  {t['why']} after {t['held']}m")
