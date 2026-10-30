"""Replay recorded live market tapes (`run --tape ...`) through the engine, with paper fills.

  python -m nightshift replay tape.jsonl [more.jsonl ...] --set exec.tp1_r=1.5 --set risk.breadth_min_up=0.45

Tune on real market data instead of guessing. Safety data comes from RugCheck caches: live runs save
<tape>.rugcheck.json next to their tape, and --fetch-rugcheck fills in tokens the tape saw but nobody
checked. A token with no safety data fails the rug check, as it would live.

Caveats, so results aren't over-read: fills use the pool model with measured fees (~0.9%/side on
pump.fun pools), not live quotes, and the worst fills (gaps through a stop) decide this strategy's results;
a tape is one stretch of one market, so a setting that wins on a few hours can lose on the next.
Safety data is point in time from 29 Oct: tapes recorded since then keep every report with the time it was
fetched, and a decision only sees the reports fetched by then. Older caches kept only the latest report
(possibly from after the decision: holders, insiders and dev balances change), counted in not_point_in_time.
"""
from __future__ import annotations

import asyncio
import json
import statistics
from collections import defaultdict
from pathlib import Path

from .agents import Logger
from .config import Config, parse_set  # noqa: F401  (parse_set: re-exported for the CLI)
from .engine import Engine
from .models import Snapshot


def load_tape(path: str | Path) -> list[tuple[float, list[Snapshot]]]:
    polls: dict[float, list[Snapshot]] = defaultdict(list)
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                r = json.loads(line)
            except ValueError:               # the last line of a tape that's still being written
                continue
            polls[r["t"]].append(Snapshot(r["sym"], r["mint"], "tape", r["t"], r["p"], r["liq"], r["v5"], r["v1h"],
                                          r["b"], r["s"], r["age"], organic_score=r.get("org")))
    return sorted(polls.items())


def rug_cache_path(tape: str | Path) -> Path:
    return Path(tape).with_suffix(".rugcheck.json")


def load_rug_cache(tapes, extra: str | Path | None = None) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for p in [rug_cache_path(t) for t in tapes] + ([Path(extra)] if extra else []):
        if p.exists():
            out.update(json.loads(p.read_text()))
    return out


async def fetch_rugcheck(tapes, min_liq: float, cache: dict[str, dict], save_to: Path) -> int:
    """Fetch safety data for liquid tokens in the tapes that the cache doesn't have yet."""
    from .feeds.http import RateLimitedClient
    from .feeds.live import RC, parse_rugcheck
    liq: dict[str, float] = {}
    for tape in tapes:
        for _, snaps in load_tape(tape):
            for s in snaps:
                liq[s.mint] = max(liq.get(s.mint, 0), s.liquidity_usd)
    todo = [m for m, l in liq.items() if l >= min_liq and m not in cache]
    rc = RateLimitedClient(30, none_on=(400, 404))
    for m in todo:
        try:
            cache[m] = parse_rugcheck(await rc.get_json(f"{RC}/tokens/{m}/report", retries=2))
        except Exception:
            continue
    save_to.write_text(json.dumps(cache))
    return len(todo)


class TapeFeed:
    def __init__(self, rug: dict[str, dict], point_in_time: bool = True):
        self.rug = rug
        self.point_in_time = point_in_time  # True: a report of unknown time is no report (validation must not see
        self.not_point_in_time = 0          # the future); False: exploratory research on caches before 29 Oct

    async def enrich(self, s: Snapshot) -> Snapshot:
        fields = self.rug.get(s.mint)
        if fields is None:
            s.safety_error = "no RugCheck data for this token in the replay cache"
            return s
        if "history" in fields:             # point in time: the last report fetched by then (the bot fetches it
            known = [h for h in fields["history"] if h["fetched_at"] <= s.t + 60]   # within a minute of the signal)
            if not known:
                s.safety_error = "no safety report from before this moment"
                return s
            fields = known[-1]
        else:
            self.not_point_in_time += 1
            if self.point_in_time:
                s.safety_error = "safety report of unknown time (recorded before 29 Oct): not usable for validation"
                return s
        for k, v in fields.items():
            if k != "fetched_at":
                setattr(s, k, v)
        if "na_checks" not in fields:                  # caches saved before 29 Oct: RugCheck never reported dev selling
            s.na_checks = ["dev selling"]
        return s


async def replay_one(cfg: Config, polls, rug: dict[str, dict], logger: Logger | None = None,
                     point_in_time: bool = True) -> tuple[dict, list[dict]]:
    lg = logger or Logger(None)
    # a token missing from a tape means the recorder wasn't watching it, not that it rugged: no data, no decision
    cfg.exec.vanish_grace_ticks = 10 ** 9
    eng = Engine(cfg, TapeFeed(rug, point_in_time), lg)
    eng.start(polls[0][0])
    snaps: list[Snapshot] = []
    for t, snaps in polls:
        await eng.step(t, snaps)
    stats = await eng.finish(polls[-1][0], snaps, "tape over · flat")
    return stats, lg.events


def replay(cfg: Config, tapes: list, rug: dict[str, dict], point_in_time: bool = True) -> dict:
    """Each tape is its own session from the same starting balance. Returns combined results.
    point_in_time=False lets exploratory research use safety reports of unknown time (caches before 29 Oct); a
    result that decides anything must use the default."""
    sessions, trades = [], []
    for polls in tapes:
        stats, events = asyncio.run(replay_one(cfg, polls, rug, point_in_time=point_in_time))
        sessions.append(stats)
        trades += [e for e in events if e["e"] == "exit"]
    pnls = [e["pnl_usd"] for e in trades]
    start = cfg.run.start_balance
    wins = [p for p in pnls if p > 0]
    losses = [-p for p in pnls if p <= 0]
    return {
        "sessions": len(sessions), "trades": len(trades), "wins": len(wins),
        "pnl_usd": round(sum(pnls), 2), "return_pct": round(sum(pnls) / (start * len(sessions)) * 100, 2),
        "expectancy_usd": round(statistics.mean(pnls), 3) if pnls else 0.0,
        "avg_trade_pct": round(statistics.mean(e["pnl_pct"] for e in trades), 2) if trades else 0.0,
        "profit_factor": round(sum(wins) / sum(losses), 2) if losses and sum(losses) > 0 else None,
        "worst_session_dd_pct": max((s["max_drawdown_pct"] for s in sessions), default=0.0),
        "worst_trade_usd": round(min(pnls), 2) if pnls else 0.0,
        "best_trade_usd": round(max(pnls), 2) if pnls else 0.0,
        "exit_reasons": dict(sorted(((r, sum(1 for e in trades if e["reason"].split(" (")[0] == r))
                                     for r in {e["reason"].split(" (")[0] for e in trades}), key=lambda kv: -kv[1])),
        "trade_list": trades,
    }


