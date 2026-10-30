"""Closed profit per day, lane by lane, for the morning report: how often a lane reaches the +15% ceiling, and what the
+5% / +2% daily floor would have done (logs/research/PREREGISTERED-2026-10-30-day-floor.md).

The floor is scored from the trades a lane already logs, so no lane changes: closed profit is followed fill by fill
through each New York day, and a trade bought after the floor would have fired is a trade it would have blocked.
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from .experiments import COMPARE, _session_start, runs_from
from .research import clock

ARM_PCT, FLOOR_PCT, CEILING_PCT = 5.0, 2.0, 15.0
COUNT_START = clock.at(2026, 10, 31)               # the first whole day after the floor was written down
NOISE = ('"e":"mark"', '"e":"tick"')              # nearly every line of a log, and none of them matter here


def read_lane(files) -> tuple[list, list, dict]:
    """Across a lane's sessions: every fill as (time, cash, closed balance before it), every buy as (time, trade), and each
    finished trade's whole profit {trade: $}. Sessions before 30 Oct restarted at $100, so fills are read from each session's own steps."""
    fills, buys, done = [], [], {}
    for f in sorted(files):
        t0, before = _session_start(Path(f)), None
        if t0 is None:
            continue
        try:
            handle = open(f, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                if any(k in line for k in NOISE):
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue                       # a line still being written
                kind, when = e.get("e"), t0 + e.get("t", 0.0)
                if kind == "start":
                    before = e.get("balance")
                elif kind == "equity":
                    if before is not None and e.get("balance") is not None:
                        fills.append((when, e["balance"] - before, before))
                    before = e.get("balance", before)
                elif kind == "enter":
                    buys.append((when, (e.get("mint"), e.get("id"))))
                elif kind == "exit":
                    done[(e.get("mint"), e.get("id"))] = e.get("pnl_usd", 0.0)
    return fills, buys, done


def score(fills: list, buys: list, done: dict, since: float = 0.0) -> dict:
    days = defaultdict(list)
    for when, cash, before in sorted(fills):
        if when >= since:
            days[clock.day(when)].append((when, cash, before))
    out = {"days": len(days), "ceiling": 0, "minus": 0, "armed": 0, "fired": [], "open": 0}
    for day, rows in sorted(days.items()):
        base, pnl, armed, fired, top, low = rows[0][2], 0.0, False, None, 0.0, 0.0
        for when, cash, _ in rows:
            pnl += cash
            top, low = max(top, pnl), min(low, pnl)
            armed = armed or pnl >= base * ARM_PCT / 100
            if armed and fired is None and pnl <= base * FLOOR_PCT / 100:
                fired = when
        out["ceiling"] += top >= base * CEILING_PCT / 100
        out["minus"] += low <= -base * CEILING_PCT / 100
        out["armed"] += armed
        if fired is not None:
            later = [k for when, k in buys if when > fired and clock.day(when) == day]
            finished = [done[k] for k in later if k in done]
            out["open"] += len(later) - len(finished)
            out["fired"].append({"day": day, "blocked": len(later), "pnl": round(sum(finished), 2)})
    return out


def section(log_dir: Path, since: float = COUNT_START, compare: Path = COMPARE) -> list[str]:
    rows = []
    for rid, _ in runs_from(compare):
        s = score(*read_lane(Path(log_dir).glob(f"{rid}-*.jsonl")), since=since)
        if s["days"]:
            blocked = sum(x["blocked"] for x in s["fired"])
            rows.append(f"| {rid} | {s['days']} | {s['ceiling']} | {s['minus']} | {s['armed']} | {len(s['fired'])} | {blocked} | "
                        f"{sum(x['pnl'] for x in s['fired']):+.2f}" + (f" ({s['open']} still open)" if s["open"] else "") + " |")
    head = ["### Daily limits", "",
            f"Closed profit day by day, from {clock.day(since)}. Real money stops opening positions at +{CEILING_PCT:g}% in a day: a ceiling, "
            f"never a target. The +{ARM_PCT:g}% / +{FLOOR_PCT:g}% floor is only being tested, and `router` is the lane that counts "
            "(logs/research/PREREGISTERED-2026-10-30-day-floor.md). \"Their profit\" is what the trades bought after the floor would "
            "have fired went on to make, so a negative number means the floor would have saved money.", ""]
    if not rows:
        return head + ["No closed trades in that time yet."]
    return head + [f"| lane | days | reached +{CEILING_PCT:g}% | fell to -{CEILING_PCT:g}% | reached +{ARM_PCT:g}% | floor fired | "
                   "trades after it | their profit |", "|---|---:|---:|---:|---:|---:|---:|---:|", *rows]
