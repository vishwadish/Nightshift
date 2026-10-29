"""Run many simulated nights per preset and compare the outcome distributions."""
from __future__ import annotations

import asyncio
import statistics
from concurrent.futures import ProcessPoolExecutor

from .agents import Logger
from .config import load_config
from .engine import run_sim


class _QuietLogger(Logger):
    """Keeps nothing but counts: Monte Carlo doesn't need the event list."""
    def write(self, event: dict) -> dict:
        return event


def _one(args) -> dict:
    preset, seed, overrides = args
    merged = {k: dict(v) for k, v in (overrides or {}).items()}
    merged.setdefault("run", {})["seed"] = seed
    cfg = load_config(preset, merged)
    return asyncio.run(run_sim(cfg, _QuietLogger(None)))


def run(presets: list[str], nights: int = 200, first_seed: int = 1000, workers: int | None = None,
        overrides: dict | None = None) -> dict[str, dict]:
    out = {}
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for preset in presets:
            res = list(pool.map(_one, [(preset, first_seed + i, overrides) for i in range(nights)], chunksize=4))
            ends = sorted(r["end"] for r in res)
            start = res[0]["start"]
            q = lambda p: ends[min(int(p * len(ends)), len(ends) - 1)]
            out[preset] = {
                "nights": len(res), "start": start,
                "median_end": round(statistics.median(ends), 2), "p05": round(q(0.05), 2), "p95": round(q(0.95), 2),
                "worst": round(ends[0], 2), "best": round(ends[-1], 2),
                "losing_nights_pct": round(sum(e < start for e in ends) / len(ends) * 100, 1),
                "half_gone_pct": round(sum(e < start / 2 for e in ends) / len(ends) * 100, 1),
                "doubled_pct": round(sum(e >= start * 2 for e in ends) / len(ends) * 100, 1),
                "hit_260x_pct": round(sum(e >= start * 259.8 for e in ends) / len(ends) * 100, 2),
                "avg_trades": round(statistics.mean(r["trades"] for r in res), 1),
                "avg_win_rate": round(statistics.mean(r["win_rate"] for r in res), 1),
                "avg_fees": round(statistics.mean(r["fees_usd"] for r in res), 2),
                "avg_max_dd": round(statistics.mean(r["max_drawdown_pct"] for r in res), 1),
                "ends": ends,
            }
    return out


def format_table(result: dict[str, dict]) -> str:
    cols = [("median_end", "median $"), ("p05", "p5 $"), ("p95", "p95 $"), ("worst", "worst $"), ("best", "best $"),
            ("losing_nights_pct", "losing %"), ("half_gone_pct", "-50% %"), ("doubled_pct", "2x %"),
            ("hit_260x_pct", "260x %"), ("avg_trades", "trades"), ("avg_fees", "fees $"), ("avg_max_dd", "maxDD %")]
    head = "| preset | " + " | ".join(c[1] for c in cols) + " |"
    sep = "|---" * (len(cols) + 1) + "|"
    rows = [f"| {name.split('/')[-1].replace('.toml', '')} | " + " | ".join(str(r[k]) for k, _ in cols) + " |"
            for name, r in result.items()]
    return "\n".join([head, sep, *rows])
