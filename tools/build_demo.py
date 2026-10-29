"""Record real engine runs on the simulator and embed them in a standalone dashboard page.

Picks a typical (median), good (p90) and rough (p10) night for the Nightshift rules out of
N seeds, replays the same three markets with the grok_clone rules, and writes
dist/nightshift-demo.html (a page fragment: the artifact host adds <html>/<head>).

  python tools/build_demo.py [--nights 60]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from nightshift.agents import Logger  # noqa: E402
from nightshift.config import load_config  # noqa: E402
from nightshift.engine import run_sim  # noqa: E402

PRESETS = {"nightshift": ("Nightshift", ROOT / "config/nightshift.toml"),
           "grok_clone": ("Grok clone", ROOT / "config/grok_clone.toml")}
DROP = {"mint", "mid", "liq", "kinds", "age_min", "tokens", "open", "fee"}


def _sig(x: float, n: int = 6) -> float:
    return float(f"{x:.{n}g}")


def compact(events: list[dict]) -> list[dict]:
    out, ticks = [], 0
    for e in events:
        e = dict(e)
        if e["e"] == "tick":
            ticks += 1
            if ticks % 10:
                continue
        if e["e"] == "start":
            c = e.pop("config")
            e["config"] = {"run": {k: c["run"][k] for k in ("night_hours", "night_start", "seed")},
                           "sizer": c["sizer"], "exec": {k: c["exec"][k] for k in ("slippage_cap_pct", "stop_pct", "take_profit_r")},
                           "risk": c["risk"]}
        for k in DROP & e.keys():
            del e[k]
        for k in ("price", "entry", "stop", "tp"):
            if isinstance(e.get(k), float):
                e[k] = _sig(e[k])
        e.pop("clock", None) if e["e"] in ("mark",) else None
        out.append(e)
    return out


def record(preset: str, seed: int) -> tuple[list[dict], dict]:
    cfg = load_config(PRESETS[preset][1], {"run": {"seed": seed}})
    lg = Logger(None)
    stats = asyncio.run(run_sim(cfg, lg))
    return compact(lg.events), stats


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--nights", type=int, default=60)
    ap.add_argument("--first-seed", type=int, default=1000)
    args = ap.parse_args()

    class Quiet(Logger):
        def write(self, event):
            return event

    ends = []
    for i in range(args.nights):
        seed = args.first_seed + i
        cfg = load_config(PRESETS["nightshift"][1], {"run": {"seed": seed}})
        ends.append((asyncio.run(run_sim(cfg, Quiet(None)))["end"], seed))
    ends.sort()
    pick = {"typical": ends[len(ends) // 2][1], "good": ends[int(len(ends) * 0.9)][1], "rough": ends[int(len(ends) * 0.1)][1]}
    mc = {"median_end": ends[len(ends) // 2][0], "start": load_config(PRESETS["nightshift"][1]).run.start_balance}

    runs = []
    labels = {"typical": "Typical", "good": "Good", "rough": "Rough"}
    for night in ("typical", "good", "rough"):
        seed = pick[night]
        for key, (label, _) in PRESETS.items():
            events, stats = record(key, seed)
            runs.append({
                "night": night, "nightLabel": labels[night], "rules": key, "rulesLabel": label,
                "seed": seed, "nightLen": 8 * 3600, "events": events,
                "summary": {k: stats[k] for k in ("start", "end", "return_pct", "max_drawdown_pct", "trades")},
                "note": (f"{labels[night]} night (simulated market, seed {seed}) run through the {label} rules. "
                         f"Out of {args.nights} simulated nights, Nightshift's median close was ${mc['median_end']:.2f} "
                         f"from ${mc['start']:.2f}. Switch Rules to see the other rule set on the identical market."),
                "foot": f"recorded engine run · seed {seed} · {len(events)} events",
            })
            print(f"{night:8s} {key:11s} seed {seed}: ${stats['start']} → ${stats['end']} ({stats['return_pct']:+.1f}%), "
                  f"{stats['trades']} trades, maxDD {stats['max_drawdown_pct']}%")

    html = (ROOT / "dashboard/index.html").read_text(encoding="utf-8")
    payload = json.dumps(runs, separators=(",", ":")).replace("</", "<\\/")
    marker = "<script>\n(() => {"
    assert marker in html
    html = html.replace(marker, f"<script>window.NIGHTSHIFT_RUNS={payload};</script>\n{marker}", 1)
    out = ROOT / "dist" / "nightshift-demo.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"wrote {out} ({out.stat().st_size / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
