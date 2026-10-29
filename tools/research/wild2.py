"""Second pass on 28 Oct: selling in steps catches the runners only if a slot is free and the rug check lets them in.

  .venv/bin/python tools/research/wild2.py      # writes logs/research/wild2.json, then prints the comparison

The first pass (wild_ladder.py) showed the runners (+120% to +410%) were stopped by the rug check (insiders, top-10
share, holders, RugCheck score) and by "3 positions already open": positions held for hours under the steps exit
filled every slot. So this frees slots (a no-follow-through exit, more slots) and tries a looser rug check.
"""
import itertools
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wild_ladder as w  # noqa: E402

STEPS = {"take_profit_pct": 0, "take_profit_r": 99, "ladder": [[50, 0.33], [95, 0.5]], "time_stop_min": 240}
EXITS = {
    "tp15_45m": {"take_profit_pct": 15, "ladder": [], "time_stop_min": 45},
    "steps_4h": STEPS,
    "steps_free20": {**STEPS, "flat_time_stop_min": 20, "flat_min_r": 0.2},   # up < 0.2R (+6% on a 30% stop) at 20 min: out
    "steps_free10": {**STEPS, "flat_time_stop_min": 10, "flat_min_r": 0.2},
}
RUGS = {
    "strict": {},
    "looser": {"max_insider_pct": 15, "max_top10_pct": 35, "min_holders": 200, "max_rugcheck_score": 80},
}
GRID = {"max_vol": [14, 25, 0], "exit": list(EXITS), "slots": [3, 5], "rug": list(RUGS), "size": ["flat10", "risk1"],
        "run_up": [3, 10]}


def overrides(p):
    o = w.overrides({"max_vol": p["max_vol"], "stop_max": 30, "run_up": p["run_up"], "exit": "tp15_45m", "size": p["size"]})
    o["exec"].update(EXITS[p["exit"]], max_concurrent=p["slots"])
    o["rug"] = RUGS[p["rug"]]
    return o


def run(p):
    if w._halves is None:
        w._halves = w.halves()
    cfg = w.load_config(w.ROOT / "config/live.toml", overrides(p))
    out = {"p": p}
    for half, polls in w._halves.items():
        r = w.replay(cfg, [polls], w.RUG)
        out[half] = {"pnl": r["pnl_usd"], "n": r["trades"], "w": r["wins"], "dd": r["worst_session_dd_pct"],
                     "worst": r["worst_trade_usd"], "best": r["best_trade_usd"],
                     "trades": [{"sym": e["sym"], "t": e["t"], "pct": round(e["pnl_pct"], 1), "usd": round(e["pnl_usd"], 2),
                                 "why": e["reason"].split(" (")[0], "held": round(e["held_min"])} for e in r["trade_list"]]}
    return out


def tot(r):
    return r["am"]["pnl"] + r["pm"]["pnl"]


def show(name, r):
    a, b = r["am"], r["pm"]
    return (f"{name:44} morning {a['pnl']:+6.2f} ({a['n']:2}t {a['w']:2}w) | later {b['pnl']:+6.2f} ({b['n']:2}t {b['w']:2}w)"
            f" | total {tot(r):+6.2f} | best/worst trade ${max(a['best'], b['best']):+.2f}/${min(a['worst'], b['worst']):+.2f}")


if __name__ == "__main__":
    out = w.ROOT / "logs/research/wild2.json"
    if "--report" not in sys.argv:
        combos = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
        print(f"{len(combos)} combinations", flush=True)
        with ProcessPoolExecutor(6) as pool:
            res = list(pool.map(run, combos, chunksize=2))
        out.write_text(json.dumps(res))
    res = json.loads(out.read_text())
    key = lambda r: " ".join(f"{k}={v}" for k, v in r["p"].items())
    print("\nEACH SETTING, averaged over the others (total $ per $100 over both halves · share positive in both)")
    for k in GRID:
        for v in GRID[k]:
            rs = [r for r in res if r["p"][k] == v]
            print(f"  {k:7} {str(v):13} {sum(map(tot, rs)) / len(rs):+6.2f}   "
                  f"{sum(1 for r in rs if r['am']['pnl'] > 0 and r['pm']['pnl'] > 0) / len(rs):4.0%}")
    print("\nTOP 12 by the worse half (positive in both)")
    rob = sorted((r for r in res if r["am"]["pnl"] > 0 and r["pm"]["pnl"] > 0), key=lambda r: -min(r["am"]["pnl"], r["pm"]["pnl"]))
    for r in rob[:12]:
        print(show("", r) + "\n    " + key(r))
    print("\nBEST TOTAL (hindsight)")
    b = max(res, key=tot)
    print(show("", b) + "\n    " + key(b))
    for h in ("am", "pm"):
        for t in b[h]["trades"]:
            print(f"      {h} {t['sym']:12} {t['pct']:+7.1f}%  ${t['usd']:+6.2f}  {t['why']} after {t['held']}m")
