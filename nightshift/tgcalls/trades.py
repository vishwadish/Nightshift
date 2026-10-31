"""A trade's result at each latency and cost, and the pre-registered pass-or-fail test. It works from the prices this experiment saved, and nothing else."""
from __future__ import annotations

import json
import statistics
import time
from pathlib import Path

from ..movers.forward import net_pct

GAP_S = 300.0                                      # no reading for this long: this experiment's own data has a hole, and the trade can't be scored
NULLS = 3                                          # this many readings in a row with no pool: it's gone
VANISHED = -95.0                                   # as the paper model treats a vanished pool


class PathLog:
    """Each token's price readings, one file per token, appended as they come. A row with no price means we asked and there was no pool, which is different
    from not having asked at all."""

    def __init__(self, folder: Path):
        self.dir = Path(folder)

    def add(self, mint: str, t: float, price: float | None, liq: float | None) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        with open(self.dir / f"{mint}.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps([round(t, 1), price, None if liq is None else round(liq)]) + "\n")

    def read(self, mint: str) -> list[list]:
        try:
            lines = (self.dir / f"{mint}.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue                           # a line cut off by a crash
        return out


def simulate(path: list[list], t_from: float, rules: dict, wait_s: float = 120.0) -> dict:
    """The trade from the first price at or after t_from, under the exit rules, in the engine's order: liquidity pulled, stop, target, time. Status: "closed", or why it
    has no result: "no_entry" (no price within wait_s), "open" (still running), "data_gap" (a hole in our own readings)."""
    rows = [r for r in path if r[0] >= t_from]
    start = next((i for i, r in enumerate(rows) if r[1] is not None), None)
    if start is None:
        return {"status": "no_entry" if rows else "open"}
    entry_t, entry_p, entry_liq = rows[start]
    if entry_t - t_from > wait_s or entry_p <= 0:
        return {"status": "no_entry", "first_t": entry_t}
    stop_p, target_p, end_t = entry_p * (1 - rules["stop_pct"] / 100), entry_p * (1 + rules["target_pct"] / 100), entry_t + rules["limit_min"] * 60
    high, low, nulls, prev = entry_p, entry_p, 0, entry_t

    def done(t, p, reason, gross=None):
        g = (p / entry_p - 1) * 100 if gross is None else gross
        return {"status": "closed", "entry_t": entry_t, "entry_p": entry_p, "entry_liq": entry_liq, "exit_t": t, "exit_p": p, "reason": reason, "gross_pct": round(g, 3),
                "mfe_pct": round((high / entry_p - 1) * 100, 3), "mae_pct": round((min(low, p) / entry_p - 1) * 100, 3), "delay_s": round(entry_t - t_from, 1)}
    for t, p, liq in rows[start + 1:]:
        if t - prev > GAP_S:
            return {"status": "data_gap", "entry_t": entry_t, "gap_s": t - prev}
        prev = t
        if p is None:
            nulls += 1
            if nulls >= NULLS:
                return done(t, entry_p * (1 + VANISHED / 100), "pool vanished", VANISHED)
            continue
        nulls = 0
        high, low = max(high, p), min(low, p)
        if entry_liq and liq is not None and liq < entry_liq * (1 - rules["pull_pct"] / 100):
            return done(t, p, "liquidity pulled")
        if p <= stop_p:
            return done(t, p, "stop")
        if p >= target_p:
            return done(t, p, "target")
        if t >= end_t:
            return done(t, p, "time")
    return {"status": "open", "entry_t": entry_t}


def costs(route: dict | None, c, liq: float | None = None, ec=None) -> dict | None:
    """(normal, bad) round-trip cost, %. Jupiter's quote at the decision; without one, the paper-fill pool model if it was given the means, and that's marked. None = can't be costed."""
    net = c.network_fee_usd * 2 / c.size_usd * 100
    quoted = (route or {}).get("roundtrip_cost_pct")
    source = "quote"
    if quoted is None or not (route or {}).get("route"):
        if ec is None or not liq:
            return None
        quoted, source = max(-net_pct(c.size_usd, 1.0, liq, 1.0, liq, ec) - net, 0.0), "model"
    return {"normal": round(quoted + net, 3), "bad": round(c.bad_cost_multiplier * quoted + net + c.bad_cost_extra_pct, 3), "source": source}


def board(rows: list[dict], size_usd: float = 3.0) -> dict:
    """One lane, one latency, one cost. rows: {"t", "net_pct", "mint"}. Drawdown is in % of the lane's $100, trading $3 a time."""
    rows = sorted(rows, key=lambda r: r["t"])
    if not rows:
        return {"n": 0}
    nets = [r["net_pct"] for r in rows]
    half = len(rows) // 2
    weeks: dict[str, float] = {}
    cum = peak = dd = 0.0
    for r in rows:
        week = time.strftime("%G-W%V", time.gmtime(r["t"]))
        weeks[week] = weeks.get(week, 0.0) + r["net_pct"] * size_usd / 100
        cum += r["net_pct"] * size_usd / 100
        peak, dd = max(peak, cum), max(dd, peak - cum)
    gains = sum(x for x in nets if x > 0)
    best = max(nets)
    return {"n": len(rows), "coins": len({r["mint"] for r in rows}), "mean": round(statistics.fmean(nets), 3), "median": round(statistics.median(nets), 3), "up_pct": round(sum(x > 0 for x in nets) / len(nets) * 100),
            "total_usd": round(sum(nets) * size_usd / 100, 2), "max_dd_pct": round(dd, 2), "largest_share_pct": round(best / gains * 100, 1) if gains > 0 and best > 0 else None,
            "without_best": round(statistics.fmean(sorted(nets)[:-1]), 3) if len(nets) > 1 else None, "first_half": round(statistics.fmean(nets[:half]), 3) if half else None,
            "second_half": round(statistics.fmean(nets[half:]), 3) if half else None, "weeks": {k: round(v, 2) for k, v in sorted(weeks.items())},
            "weeks_up_pct": round(sum(v > 0 for v in weeks.values()) / len(weeks) * 100)}


MIN_DAYS, MIN_CALLS, MIN_TRADES = 28, 100, 30


def test_lane(boards: dict, started_at: float | None, now: float, scoreable_calls: int, latencies: list[int]) -> list[tuple[str, bool | None, str]]:
    """The pre-registered test, for one lane. boards: {(latency, "normal" | "bad"): board}. A criterion with too little data is None: it hasn't passed."""
    days = (now - started_at) / 86400 if started_at else 0.0
    out = [(f"At least {MIN_DAYS} days", days >= MIN_DAYS, f"{days:.1f} days"), (f"At least {MIN_CALLS} scoreable first-time calls", scoreable_calls >= MIN_CALLS, str(scoreable_calls))]
    for lat in latencies:
        n, b = boards.get((lat, "normal")) or {"n": 0}, boards.get((lat, "bad")) or {"n": 0}
        name = f"{lat // 60}-minute delay"
        out.append((f"{name}: at least {MIN_TRADES} scored trades", n["n"] >= MIN_TRADES, str(n["n"])))
        if not n["n"]:
            continue

        def check(label, value, ok):
            out.append((f"{name}: {label}", None if value is None else ok(value), "–" if value is None else f"{value:+g}"))
        check("mean above zero at normal cost", n.get("mean"), lambda v: v > 0)
        check("mean above zero at bad-case cost", b.get("mean"), lambda v: v > 0)
        check("median above zero at normal cost", n.get("median"), lambda v: v > 0)
        check("first half above zero", n.get("first_half"), lambda v: v > 0)
        check("second half above zero", n.get("second_half"), lambda v: v > 0)
        check("drawdown at most 15%", n.get("max_dd_pct"), lambda v: v <= 15)
        check("no trade over half the profit", n.get("largest_share_pct"), lambda v: v <= 50)
        check("over half the weeks up", n.get("weeks_up_pct"), lambda v: v > 50)
        check("mean above zero without the largest winner", n.get("without_best"), lambda v: v > 0)
    return out
