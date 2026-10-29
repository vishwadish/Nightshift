"""What happens after a volume spike, and what at the moment of the flag tells the runners from the dumps.

  .venv/bin/python tools/research/scenarios.py [split HH:MM]    # -> logs/research/scenarios.json + .md

Every spike the scanner flags (one per token per hour), labelled by its next 4 hours on the tape's 15 s prices:
  rug     liquidity more than halved before the price reached +50%
  runner  +50% before -30%            pop    +15% before -30%, never +50%
  dump    -30% before +15%            drift  none of these within 4 h
Then each feature at the flag, in three equal buckets, with the share of runners / dumps and what selling in steps
(missed_spikes.steps) and the +15% target (missed_spikes.tp15) made: morning and later separately, so a pattern that
only shows up once is visible as such.
"""
import asyncio
import glob
import json
import math
import re
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from missed_spikes import steps, tp15  # noqa: E402
from nightshift.config import load_config  # noqa: E402
from nightshift.replay import load_rug_cache, load_tape, replay_one  # noqa: E402

SPLIT = sys.argv[1] if len(sys.argv) > 1 else "14:35"


def label(path, liq0):
    p0 = path[0][1]
    for t, p, liq in path:
        if liq < liq0 * 0.5 and p < p0 * 1.5:
            return "rug"
        if p >= p0 * 1.5:
            return "runner"
        if p <= p0 * 0.7:
            break
    hit15 = next((i for i, (t, p, _) in enumerate(path) if p >= p0 * 1.15), None)
    hit70 = next((i for i, (t, p, _) in enumerate(path) if p <= p0 * 0.7), None)
    if hit15 is not None and (hit70 is None or hit15 < hit70):
        return "pop"
    if hit70 is not None:
        return "dump"
    return "drift"


def vol10(series, t):
    """Realised volatility, % per 10 min, from 1-min log returns over the 15 min before t (None if too little data)."""
    pts = [p for tt, p, _ in series if t - 900 <= tt <= t]
    if len(pts) < 20:
        return None
    step = max(len(pts) // 15, 1)
    xs = pts[::step]
    r = [math.log(b / a) for a, b in zip(xs, xs[1:]) if a > 0 and b > 0]
    return statistics.pstdev(r) * math.sqrt(10) * 100 if len(r) > 5 else None


def main():
    tapes = sorted(glob.glob(str(ROOT / "logs/dryrun/tape-2026*.jsonl")))
    rug = load_rug_cache(tapes, ROOT / "logs/research/rugcheck-extra.json")
    polls = []
    for t in tapes:
        polls += load_tape(t)
    polls.sort(key=lambda x: x[0])
    t0 = polls[0][0]
    day = time.strftime("%Y-%m-%d", time.localtime(t0))
    cut = time.mktime(time.strptime(f"{day} {SPLIT}", "%Y-%m-%d %H:%M"))
    series, snap_at = defaultdict(list), {}
    for t, snaps in polls:
        for s in snaps:
            series[s.mint].append((t, s.price, s.liquidity_usd))
            snap_at[(s.mint, t)] = s
    cfg = load_config(ROOT / "config/live.toml", {"run": {"start_balance": 100, "feed": "live"}})
    _, ev = asyncio.run(replay_one(cfg, polls, rug))
    rows, last = [], {}
    for e in ev:
        if e["e"] != "flag":
            continue
        m, t = e["mint"], t0 + e["t"]
        if t - last.get(m, -1e9) < 3600:
            continue
        last[m] = t
        path = [x for x in series[m] if t <= x[0] <= t + 4 * 3600]
        s = snap_at.get((m, path[0][0])) if path else None
        if len(path) < 4 or s is None:
            continue
        before = [x for x in series[m] if t - 300 <= x[0] <= t]
        r = rug.get(m) or {}
        spike = re.search(r"spike ([\d.]+)", e.get("reason") or "")
        rows.append({
            "t": t, "half": "am" if t < cut else "pm", "sym": e.get("sym"), "label": label(path, path[0][2]),
            "steps": steps([(a, b) for a, b, _ in path], path[0][1])[0], "tp15": tp15([(a, b) for a, b, _ in path], path[0][1])[0],
            "best": (max(p for _, p, _ in path) / path[0][1] - 1) * 100,
            "f": {"spike": float(spike.group(1)) if spike else None, "liq_k": s.liquidity_usd / 1000,
                  "buy_share": s.buys_5m / max(s.buys_5m + s.sells_5m, 1), "txns_5m": s.buys_5m + s.sells_5m,
                  "age_h": s.age_min / 60, "organic": s.organic_score,
                  "run_up_5m": (path[0][1] / before[0][1] - 1) * 100 if before else None,
                  "vol10": vol10(series[m], t), "vol5m_vs_liq": s.vol_5m / max(s.liquidity_usd, 1),
                  "insiders": r.get("insider_pct"), "top10": r.get("top10_pct"), "holders": r.get("holders"),
                  "rc_score": r.get("rugcheck_score")}})
    (ROOT / "logs/research/scenarios.json").write_text(json.dumps(rows))
    out = []

    def say(s=""):
        out.append(s)
        print(s)

    n = len(rows)
    say(f"{n} spikes ({sum(r['half'] == 'am' for r in rows)} before {SPLIT}, {sum(r['half'] == 'pm' for r in rows)} after) · next 4 h\n")
    for lab in ("runner", "pop", "drift", "dump", "rug"):
        xs = [r for r in rows if r["label"] == lab]
        if xs:
            say(f"  {lab:7} {len(xs):4} ({len(xs) / n:4.0%})  steps {statistics.mean(r['steps'] for r in xs):+7.1f}%  "
                f"tp15 {statistics.mean(r['tp15'] for r in xs):+6.1f}%  e.g. {', '.join(r['sym'] for r in xs[:5])}")
    say("\nEach feature at the flag, in thirds (low / mid / high). Per half: n, runners, dumps+rugs, steps %, tp15 %")
    for k in rows[0]["f"]:
        vals = sorted(r["f"][k] for r in rows if r["f"][k] is not None)
        if len(vals) < 15:
            continue
        cuts = [vals[len(vals) // 3], vals[2 * len(vals) // 3]]
        say(f"\n  {k}  (cuts at {cuts[0]:.3g} / {cuts[1]:.3g}; {n - len(vals)} unknown)")
        for i, name in enumerate(("low", "mid", "high")):
            line = f"    {name:4}"
            for half in ("am", "pm"):
                xs = [r for r in rows if r["half"] == half and r["f"][k] is not None
                      and (i == 0 and r["f"][k] < cuts[0] or i == 1 and cuts[0] <= r["f"][k] < cuts[1] or i == 2 and r["f"][k] >= cuts[1])]
                if not xs:
                    line += f" | {half}: none"
                    continue
                run = sum(r["label"] == "runner" for r in xs) / len(xs)
                bad = sum(r["label"] in ("dump", "rug") for r in xs) / len(xs)
                line += (f" | {half} n={len(xs):3} run {run:4.0%} dump {bad:4.0%} steps {statistics.mean(r['steps'] for r in xs):+6.1f}"
                         f" tp15 {statistics.mean(r['tp15'] for r in xs):+6.1f}")
            say(line)
    (ROOT / "logs/research/scenarios.md").write_text("```\n" + "\n".join(out) + "\n```\n")


if __name__ == "__main__":
    main()
