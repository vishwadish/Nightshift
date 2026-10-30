"""Wilder tokens (volatility cap 14% -> 40% or none, stops up to 30%) and selling in steps, on every recorded tape.

  .venv/bin/python tools/research/wild_ladder.py [split HH:MM]    # writes logs/research/wild_ladder.json

Every combination is replayed on the morning (before the split) and the afternoon/evening (after it) separately, so a
setting that only won in one half shows up as luck. Paper fills with the measured costs (~0.9% pool fee a side).
"""
import glob
import itertools
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nightshift.config import load_config  # noqa: E402
from nightshift.replay import load_rug_cache, load_tape  # noqa: E402
from nightshift.replay import replay as _replay  # noqa: E402


def replay(cfg, tapes, rug):
    """Exploratory: these scripts read tapes from before 29 Oct, whose safety reports have no time, so they may use a
    report from after a decision. Nothing they print counts toward a gate (that needs point-in-time data)."""
    return _replay(cfg, tapes, rug, point_in_time=False)

TAPES = sorted(glob.glob(str(ROOT / "logs/dryrun/tape-2026*.jsonl")))
EXTRA = ROOT / "logs/research/rugcheck-extra.json"
OUT = ROOT / "logs/research/wild_ladder.json"
SPLIT = sys.argv[1] if len(sys.argv) > 1 else "14:35"

EXITS = {   # name: exec overrides
    "tp15_45m": {"take_profit_pct": 15, "ladder": [], "time_stop_min": 45},                        # the live rules
    "yours_45m": {"take_profit_pct": 0, "take_profit_r": 99, "ladder": [[50, 0.33], [95, 0.5]], "time_stop_min": 45},
    "yours_2h": {"take_profit_pct": 0, "take_profit_r": 99, "ladder": [[50, 0.33], [95, 0.5]], "time_stop_min": 120},
    "yours_4h": {"take_profit_pct": 0, "take_profit_r": 99, "ladder": [[50, 0.33], [95, 0.5]], "time_stop_min": 240},
    "early_2h": {"take_profit_pct": 0, "take_profit_r": 99, "ladder": [[25, 0.33], [50, 0.5]], "time_stop_min": 120},
    "half30_2h": {"take_profit_pct": 0, "take_profit_r": 99, "ladder": [[30, 0.5]], "time_stop_min": 120},
    "half15_2h": {"take_profit_pct": 0, "take_profit_r": 99, "ladder": [[15, 0.5]], "time_stop_min": 120},
}
GRID = {"max_vol": [14, 20, 25, 30, 40, 0], "stop_max": [22, 30], "run_up": [3, 6, 10], "exit": list(EXITS),
        "size": ["risk1", "flat10"]}


def overrides(p: dict) -> dict:
    ex = {"tp1_r": 0, "stop_max_pct": p["stop_max"], **EXITS[p["exit"]]}
    sizer = {"mode": "fixed_pct", "fixed_pct": 10, "max_position_pct": 10} if p["size"] == "flat10" else {}
    return {"run": {"start_balance": 100, "feed": "live"}, "exec": ex, "sizer": sizer,
            "scanner": {"max_entry_vol_pct": p["max_vol"], "max_run_up_pct": p["run_up"]}}


_halves = None


def halves():
    polls = []
    for t in TAPES:
        polls += load_tape(t)
    polls.sort(key=lambda x: x[0])
    day = time.strftime("%Y-%m-%d", time.localtime(polls[0][0]))
    cut = time.mktime(time.strptime(f"{day} {SPLIT}", "%Y-%m-%d %H:%M"))
    return {"am": [x for x in polls if x[0] < cut], "pm": [x for x in polls if x[0] >= cut]}


def run(p: dict) -> dict:
    global _halves
    if _halves is None:
        _halves = halves()
    cfg = load_config(ROOT / "config/live.toml", overrides(p))
    out = {"p": p}
    for half, polls in _halves.items():
        r = replay(cfg, [polls], RUG)
        out[half] = {"pnl": r["pnl_usd"], "n": r["trades"], "w": r["wins"], "dd": r["worst_session_dd_pct"],
                     "trades": [{"sym": e["sym"], "mint": e["mint"], "t": e["t"], "pct": round(e["pnl_pct"], 1),
                                 "usd": round(e["pnl_usd"], 2), "why": e["reason"].split(" (")[0],
                                 "held": round(e["held_min"])} for e in r["trade_list"]]}
    return out


RUG = load_rug_cache(TAPES, EXTRA if EXTRA.exists() else None)

if __name__ == "__main__":
    combos = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
    print(f"{len(TAPES)} tapes · {len(RUG)} tokens with RugCheck data · split {SPLIT} · {len(combos)} combinations",
          flush=True)
    with ProcessPoolExecutor(6) as pool:
        res = list(pool.map(run, combos, chunksize=4))
    OUT.write_text(json.dumps({"split": SPLIT, "tapes": [Path(t).name for t in TAPES], "results": res}))
    print("done", len(res), OUT, flush=True)
