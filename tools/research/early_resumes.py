"""How often the daily loss limit lifted the same day (the bug fixed on 7 Nov 2026), and what was bought meanwhile.

The limit said "no new entries until tomorrow" but was recomputed from marked equity on every check, so it lifted as soon
as open positions recovered, and the engine logged "a new day" on the same day. This reads every lane's logs: a window
opens at a same-day resume after a daily-loss halt and closes at local midnight or the next account halt. Trades entered
inside a window are matched to their exits by id.

    .venv/bin/python tools/research/early_resumes.py [logs/dryrun] [--since "2026-10-29 20:00"]
"""
import argparse
import json
import re
import time
from collections import defaultdict
from pathlib import Path

HEAD = re.compile(r'^\{"e":"(halt|resume|enter|exit)"')
NAME = re.compile(r"^(?P<lane>.+)-(?P<stamp>\d{8}-\d{6})\.jsonl$")


def day(ts: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def scan(log_dir: Path, since: float) -> dict:
    out = defaultdict(lambda: {"windows": 0, "minutes": 0.0, "entered": 0, "closed": 0, "pnl": 0.0, "open": 0, "days": set()})
    by_lane = defaultdict(list)
    for f in log_dir.glob("*.jsonl"):
        m = NAME.match(f.name)
        if m and not f.name.startswith(("tape-", "jtape-")):
            by_lane[m["lane"]].append((m["stamp"], f))
    for lane, files in by_lane.items():
        carried = set()                       # bought in a window, still open when its log ended: sold in a later one
        for stamp, f in sorted(files):
            t0 = time.mktime(time.strptime(stamp, "%Y%m%d-%H%M%S"))
            halt_day, window_from, inside = None, None, {}
            with f.open() as fh:
                for line in fh:
                    m = HEAD.match(line)
                    if not m:
                        continue
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    ts = t0 + e["t"]
                    if window_from is not None and (day(ts) != day(window_from) or (m[1] == "halt" and e.get("account"))):
                        end = min(ts, time.mktime(time.strptime(day(window_from), "%Y-%m-%d")) + 86400)
                        out[lane]["minutes"] += (end - window_from) / 60
                        window_from = None
                    if m[1] == "halt" and e.get("account") and str(e.get("reason", "")).startswith("daily loss limit"):
                        halt_day = day(ts)
                    elif m[1] == "resume" and e.get("account") and halt_day == day(ts):
                        if ts >= since:
                            window_from = ts
                            out[lane]["windows"] += 1
                            out[lane]["days"].add(halt_day)
                    elif m[1] == "enter" and window_from is not None:
                        inside[e.get("id")] = e.get("mint")
                        out[lane]["entered"] += 1
                    elif m[1] == "exit" and (e.get("id") in inside or e.get("mint") in carried):
                        if inside.pop(e.get("id"), None) is None:
                            carried.discard(e.get("mint"))
                        out[lane]["closed"] += 1
                        out[lane]["pnl"] += e.get("pnl_usd") or 0.0
            carried |= set(inside.values())
        out[lane]["open"] += len(carried)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("log_dir", nargs="?", default="logs/dryrun")
    ap.add_argument("--since", default="2026-10-29 20:00", help="local time; the gate's count starts 29 Oct 20:00")
    a = ap.parse_args()
    since = time.mktime(time.strptime(a.since, "%Y-%m-%d %H:%M"))
    res = scan(Path(a.log_dir), since)
    print(f"same-day resumes after a daily-loss halt, from {a.since}")
    print(f"{'lane':15s} {'windows':>7s} {'days':>4s} {'minutes':>7s} {'bought':>6s} {'closed':>6s} {'P&L':>8s} {'open':>4s}")
    for lane in sorted(res):
        r = res[lane]
        if r["windows"]:
            print(f"{lane:15s} {r['windows']:7d} {len(r['days']):4d} {r['minutes']:7.0f} {r['entered']:6d} {r['closed']:6d} "
                  f"{r['pnl']:+8.2f} {r['open']:4d}  {', '.join(sorted(r['days']))}")
    if not any(r["windows"] for r in res.values()):
        print("none")


if __name__ == "__main__":
    main()
