"""The entry filters in the console's line "volume spikes >= 2x that haven't run +3% yet": do they cost profit?

  .venv/bin/python tools/research/run_up.py [split YYYY-mm-dd HH:MM]      # writes logs/research/run_up.md

scanner.max_run_up_pct skips a spike when the price already rose more than that in the last 5 minutes (wild: 3%,
quick: 10%); scanner.min_vol_spike is how far 5-minute volume must be above the hour's average (2x). Replays every
recorded tape as one stretch through the real engine with the router playbooks, changing only those, before and
after the split separately (a setting that wins in one half only is luck). Paper fills with pool-size costs.
"""
import json
import sys
import time
import tomllib
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wild_ladder as w  # noqa: E402

BOOKS = tomllib.loads((w.ROOT / "config/playbooks.toml").read_text())["playbook"]
SPLIT = " ".join(sys.argv[1:]) or "2026-10-29 06:00"
RUNS = {   # name: (wild run-up %, quick run-up %, spike x); 0 = no run-up limit
    "as now: wild 3%, quick 10%, spike 2x": (3, 10, 2.0),
    "wild 6%": (6, 10, 2.0), "wild 10%": (10, 10, 2.0), "wild 20%": (20, 10, 2.0), "wild no limit": (0, 10, 2.0),
    "quick 20%": (3, 20, 2.0), "quick no limit": (3, 0, 2.0),
    "both no limit": (0, 0, 2.0),
    "spike 1.5x": (3, 10, 1.5), "spike 3x": (3, 10, 3.0),
}
_halves = None


def run(name):
    global _halves
    from nightshift.config import parse_set
    if _halves is None:
        h = w.halves()
        polls = sorted(h["am"] + h["pm"], key=lambda x: x[0])
        cut = time.mktime(time.strptime(SPLIT, "%Y-%m-%d %H:%M"))
        _halves = {"before": [x for x in polls if x[0] < cut], "after": [x for x in polls if x[0] >= cut]}
    wild, quick, spike = RUNS[name]
    over = parse_set(["exec.max_concurrent=10", f"scanner.min_vol_spike={spike}"])
    over.setdefault("run", {}).update(start_balance=100, feed="live")
    cfg = w.load_config(w.ROOT / "config/live.toml", over)
    lim = {"wild": wild, "quick": quick}
    cfg.playbook = [{**b, "set": b["set"] + [f"scanner.max_run_up_pct={lim[b['name']]}"]} for b in BOOKS]
    out = {"name": name}
    for half, polls in _halves.items():
        r = w.replay(cfg, [polls], w.RUG)
        out[half] = {"pnl": r["pnl_usd"], "n": r["trades"], "w": r["wins"],
                     "best": max((e["pnl_usd"] for e in r["trade_list"]), default=0.0)}
    return out


if __name__ == "__main__":
    with ProcessPoolExecutor(2) as pool:
        res = list(pool.map(run, RUNS))
    lines = [f"{len(w.TAPES)} tapes, split at {SPLIT} · router playbooks · paper fills, pool-size costs · $ per $100"]
    for r in res:
        a, b = r["before"], r["after"]
        lines.append(f"{r['name']:38} before {a['pnl']:+7.2f} ({a['n']:2}t {a['w']:2}w) | after {b['pnl']:+7.2f} "
                     f"({b['n']:2}t {b['w']:2}w) | total {a['pnl'] + b['pnl']:+7.2f} | best trade "
                     f"{max(a['best'], b['best']):+.2f}")
    print("\n".join(lines))
    (w.ROOT / "logs/research/run_up.md").write_text("```\n" + "\n".join(lines) + "\n```\n")
    (w.ROOT / "logs/research/run_up.json").write_text(json.dumps(res))
