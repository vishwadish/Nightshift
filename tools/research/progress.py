"""Every lane since the gate start: trades, deaths, P&L, weekly P&L; real_next in depth. Reads logs only.
Run: PYTHONPATH=. .venv/bin/python tools/research/progress.py"""
import json, time, statistics
from collections import defaultdict
from pathlib import Path
from nightshift.scorecard import read_lane, stats, GATE_2910
from nightshift.experiments import _session_start
from nightshift.research import clock

NOISE = ('"e":"mark"', '"e":"tick"')
GATED = ["real_next", "exp_regime", "exp_confirm", "exp_spike3", "exp_rolling", "exp_nolaunch"]
RESEARCH = ["main", "fast_steps", "fast_tp15", "router", "router_jup", "router_launch", "router_snipers", "night_only", "night_wild"]


def events(files, since, kinds):
    out = []
    for f in sorted(files, key=str):
        t0 = _session_start(Path(f))
        if t0 is None:
            continue
        with open(f, encoding="utf-8", errors="replace") as h:
            for line in h:
                if any(k in line for k in NOISE) or not any(f'"{k}"' in line for k in kinds):
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                when = t0 + e.get("t", 0.0)
                if e.get("e") in kinds and when >= since:
                    e["_when"] = when
                    out.append(e)
    return out


def main():
    now = time.time()
    print(f"now {clock.day(now)}  gate start {clock.day(GATE_2910)}  days since {(now - GATE_2910) / 86400:.1f}\n")
    print(f"{'lane':16}{'trades':>7}{'tokens':>7}{'deaths':>7}{'pnl$':>9}{'avg$':>8}{'win%':>6}  weekly P&L")
    for lane in GATED + RESEARCH:
        files = list(Path("logs/dryrun").glob(f"{lane}-*.jsonl"))
        L = read_lane(files, GATE_2910)
        s = stats(L)
        deaths = len(events(files, GATE_2910, ("episode",)))
        weeks = defaultdict(float)
        for tr in L["trades"]:
            weeks[clock.week(tr["t"])] += tr["pnl"]
        wk = " ".join(f"{k[-3:]}:{v:+.1f}" for k, v in sorted(weeks.items()))
        print(f"{lane:16}{s['n']:>7}{s['tokens']:>7}{deaths:>7}{s['pnl']:>9.2f}{(s['avg'] or 0):>8.3f}{(s['win_pct'] or 0):>6.0f}  {wk}")

    print("\n== real_next in depth ==")
    files = list(Path("logs/dryrun").glob("real_next-*.jsonl"))
    ex = events(files, GATE_2910, ("exit",))
    halts = events(files, GATE_2910, ("halt",))
    for h in halts:
        print(f"HALT {time.strftime('%Y-%m-%d %H:%M', time.localtime(h['_when']))}: {h.get('reason')}")

    def show(title, key):
        d = defaultdict(list)
        for e in ex:
            d[key(e)].append(e.get("pnl_usd") or 0.0)
        print(f"-- {title}")
        for k, v in sorted(d.items(), key=lambda kv: -len(kv[1])):
            print(f"   {str(k):30} n={len(v):>3}  sum={sum(v):+7.2f}  avg={sum(v) / len(v):+.3f}  win={sum(x > 0 for x in v) / len(v) * 100:.0f}%")

    show("by exit reason", lambda e: e.get("reason"))
    show("by playbook", lambda e: e.get("playbook"))
    pcts = [e["pnl_pct"] for e in ex if e.get("pnl_pct") is not None]
    if pcts:
        print(f"pnl% per trade: mean {statistics.mean(pcts):+.2f}  median {statistics.median(pcts):+.2f}")
    tr = read_lane(files, GATE_2910)["trades"]
    if len(tr) > 1:
        mid = (tr[0]["t"] + tr[-1]["t"]) / 2
        print(f"halves: first {sum(t['pnl'] for t in tr if t['t'] <= mid):+.2f}  second {sum(t['pnl'] for t in tr if t['t'] > mid):+.2f}")
        wins = [t["pnl"] for t in tr if t["pnl"] > 0]
        print(f"to turn positive it needs {abs(sum(t['pnl'] for t in tr)):.2f}; mean win {statistics.mean(wins):.2f}, best {max(wins):.2f}")


if __name__ == "__main__":
    main()
