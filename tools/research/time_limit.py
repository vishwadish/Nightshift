"""The router's time limits (wild 240 min, quick 45 min): what if they were longer, or off?

  .venv/bin/python tools/research/time_limit.py      # writes logs/research/time_limit.md

Replays every recorded tape as one stretch (positions carry across restarts) through the real engine with the
playbooks in config/playbooks.toml, changing only exec.time_stop_min per playbook. Paper fills with pool-size costs.
Caveat: a token the recorder stopped watching keeps its last price until the end of the tape, so very long holds
are marked at a stale price; the candle check in hold_and_launch.py doesn't have that problem.
"""
import json
import sys
import tomllib
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wild_ladder as w  # noqa: E402

BOOKS = tomllib.loads((w.ROOT / "config/playbooks.toml").read_text())["playbook"]
OFF = 100_000
RUNS = {   # name: (wild limit, quick limit)
    "as now: wild 4 h, quick 45 m": (240, 45),
    "wild 6 h": (360, 45), "wild 8 h": (480, 45), "wild 12 h": (720, 45), "wild no limit": (OFF, 45),
    "quick 90 m": (240, 90), "quick 4 h": (240, 240), "quick no limit": (240, OFF),
    "both no limit": (OFF, OFF),
}
_polls = None


def run(name):
    global _polls
    from nightshift.config import parse_set
    if _polls is None:
        h = w.halves()
        _polls = sorted(h["am"] + h["pm"], key=lambda x: x[0])
    lim = dict(zip(("wild", "quick"), RUNS[name]))
    over = parse_set(["exec.max_concurrent=10"])
    over.setdefault("run", {}).update(start_balance=100, feed="live")
    cfg = w.load_config(w.ROOT / "config/live.toml", over)
    cfg.playbook = [{**b, "set": b["set"] + [f"exec.time_stop_min={lim[b['name']]}"]} for b in BOOKS]
    r = w.replay(cfg, [_polls], w.RUG)
    by = {}
    for e in r["trade_list"]:
        b = e.get("entry_reason", "").split(":")[0]
        d = by.setdefault(b, {"n": 0, "usd": 0.0, "time": 0})
        d["n"] += 1
        d["usd"] = round(d["usd"] + e["pnl_usd"], 2)
        d["time"] += e["reason"].startswith("time stop")
    return {"name": name, "pnl": r["pnl_usd"], "n": r["trades"], "wins": r["wins"], "dd": r["worst_session_dd_pct"],
            "by": by, "trades": [(e["sym"], round(e["pnl_pct"], 1), round(e["held_min"]), e["reason"].split(" (")[0])
                                 for e in r["trade_list"]]}


if __name__ == "__main__":
    with ProcessPoolExecutor(2) as pool:
        res = list(pool.map(run, RUNS))
    lines = [f"{len(w.TAPES)} tapes as one stretch · router playbooks · paper fills, pool-size costs · $ per $100"]
    for r in res:
        by = " · ".join(f"{k} {v['n']}t ${v['usd']:+.2f} ({v['time']} time stops)" for k, v in sorted(r["by"].items()))
        lines.append(f"{r['name']:30} {r['pnl']:+7.2f}  {r['n']:3} trades {r['wins']:3} wins  worst drawdown {r['dd']:.1f}%  | {by}")
    print("\n".join(lines))
    (w.ROOT / "logs/research/time_limit.md").write_text("```\n" + "\n".join(lines) + "\n```\n")
    (w.ROOT / "logs/research/time_limit.json").write_text(json.dumps(res))
