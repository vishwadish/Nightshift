"""One wallet, rules per token: does routing small pools to the fast rules beat any single rule set?

  .venv/bin/python tools/research/router.py [split HH:MM]      # writes logs/research/router.md

Replays the day's tapes (paper fills with pool-size costs, dex_fee_tiers) for each single rule set and for routers
that send each flagged token to one playbook by its pool size or volume-to-liquidity. Morning and later separately.
"""
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wild_ladder as w  # noqa: E402

FAST = ["scanner.require_vol=false", "rug.max_insider_pct=12", "exec.stop_mode=fixed", "exec.stop_pct=30",
        "exec.stop_max_pct=30", "exec.trail_pct=30", "exec.trail_vol_mult=0", "sizer.mode=fixed_pct",
        "sizer.fixed_pct=10", "sizer.max_position_pct=10"]
STEPS = ["exec.take_profit_pct=0", "exec.take_profit_r=99", "exec.ladder=[[50,0.33],[95,0.5]]", "exec.trail_after_r=1.67",
         "exec.time_stop_min=240"]
TP15 = ["scanner.max_entry_vol_pct=0", "scanner.max_run_up_pct=10"]
LIVE: list = []
RUNS = {   # name: (base overrides, playbooks or None)
    "live rules": ([], None),
    "fast + steps (all tokens)": (FAST + STEPS + ["exec.max_concurrent=5"], None),
    "fast + tp15 (all tokens)": (FAST + TP15 + ["exec.max_concurrent=5"], None),
    "router: <$133k fast+steps, rest live": (["exec.max_concurrent=5"], [
        {"name": "wild", "match": {"max_liq": 133000}, "set": FAST + STEPS + ["exec.max_concurrent=3"]},
        {"name": "steady", "match": {}, "set": LIVE + ["exec.max_concurrent=3"]}]),
    "router: <$133k fast+tp15, rest live": (["exec.max_concurrent=5"], [
        {"name": "wild", "match": {"max_liq": 133000}, "set": FAST + TP15 + ["exec.max_concurrent=3"]},
        {"name": "steady", "match": {}, "set": LIVE + ["exec.max_concurrent=3"]}]),
    "router: <$250k fast+steps, rest live": (["exec.max_concurrent=5"], [
        {"name": "wild", "match": {"max_liq": 250000}, "set": FAST + STEPS + ["exec.max_concurrent=3"]},
        {"name": "steady", "match": {}, "set": LIVE + ["exec.max_concurrent=3"]}]),
    "router: busy pools fast+steps, rest live": (["exec.max_concurrent=5"], [
        {"name": "wild", "match": {"min_flow": 0.1}, "set": FAST + STEPS + ["exec.max_concurrent=3"]},
        {"name": "steady", "match": {}, "set": LIVE + ["exec.max_concurrent=3"]}]),
    "router: <$133k fast+steps, rest skipped": (["exec.max_concurrent=5"], [
        {"name": "wild", "match": {"max_liq": 133000}, "set": FAST + STEPS + ["exec.max_concurrent=5"]}]),
}


def run(name):
    from nightshift.config import parse_set
    base, books = RUNS[name]
    if w._halves is None:
        w._halves = w.halves()
    over = parse_set(base)
    over.setdefault("run", {}).update(start_balance=100, feed="live")
    cfg = w.load_config(w.ROOT / "config/live.toml", over)
    cfg.playbook = books or []
    out = {"name": name}
    for half, polls in w._halves.items():
        r = w.replay(cfg, [polls], w.RUG)
        out[half] = {"pnl": r["pnl_usd"], "n": r["trades"], "w": r["wins"],
                     "by_book": {}, "trades": [(e["sym"], round(e["pnl_pct"], 1), e.get("entry_reason", "").split(":")[0])
                                               for e in r["trade_list"]]}
        for e in r["trade_list"]:
            b = e.get("entry_reason", "").split(":")[0] if books else "-"
            d = out[half]["by_book"].setdefault(b, [0, 0.0])
            d[0] += 1
            d[1] += e["pnl_usd"]
    return out


if __name__ == "__main__":
    with ProcessPoolExecutor(4) as pool:
        res = list(pool.map(run, RUNS))
    lines = [f"split {w.SPLIT} · paper fills with pool-size costs · $ per $100"]
    for r in res:
        a, b = r["am"], r["pm"]
        books = " · ".join(f"{k}: {n}t ${v:+.2f}" for k, (n, v) in
                           sorted({k: [a["by_book"].get(k, [0, 0])[0] + b["by_book"].get(k, [0, 0])[0],
                                       a["by_book"].get(k, [0, 0])[1] + b["by_book"].get(k, [0, 0])[1]]
                                   for k in set(a["by_book"]) | set(b["by_book"])}.items()) if k != "-")
        lines.append(f"{r['name']:42} morning {a['pnl']:+6.2f} ({a['n']:2}t {a['w']:2}w) | later {b['pnl']:+6.2f} "
                     f"({b['n']:2}t {b['w']:2}w) | total {a['pnl'] + b['pnl']:+6.2f}" + (f"\n{'':44}{books}" if books else ""))
    print("\n".join(lines))
    (w.ROOT / "logs/research/router.md").write_text("```\n" + "\n".join(lines) + "\n```\n")
    (w.ROOT / "logs/research/router.json").write_text(json.dumps(res))
