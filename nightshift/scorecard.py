"""The whole campaign on one page: every gated paper lane against its own pre-registered rules.

It reads the lane logs; it spends nothing and asks nothing of any API. No test here is new: the pass rules are fixed in
logs/research/PREREGISTERED-*.md and this page only counts toward them. Nothing is judged before its full sample, and
passing changes nothing by itself (GOING_LIVE.md).
"""
from __future__ import annotations

import json
import time
from collections import defaultdict
from pathlib import Path

from .experiments import _session_start
from .research import clock

NOISE = ('"e":"mark"', '"e":"tick"')
CAMPAIGN_START, CAMPAIGN_END = clock.at(2026, 11, 2), clock.at(2027, 5, 2)

# Each group: its gated lanes, its pre-registered document, and when its count starts.
DRYRUN_LANES = ["real_next", "exp_regime", "exp_confirm", "exp_spike3", "exp_rolling", "exp_nolaunch"]
MOVERS_LANES = ["movers_signal", "movers_holders"]
TG_LANES = ["tg_b_rules", "tg_c_flow", "tg_d_depth", "tg_e_combined"]
GATE_2910 = clock.at(2026, 10, 29) + 20 * 3600     # 29 Oct 20:00 New York, fixed in PREREGISTERED-2026-10-29.md


def read_lane(files, since: float = 0.0) -> dict:
    """A lane's closed trades from `since` on, its balance, and the closed equity it had when the count started."""
    trades, balance, baseline = [], None, None
    for f in sorted(files, key=str):
        t0 = _session_start(Path(f))
        if t0 is None:
            continue
        try:
            handle = open(f, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with handle:
            for line in handle:
                if any(k in line for k in NOISE) or '"e"' not in line:
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue                       # a line still being written
                kind, when = e.get("e"), t0 + e.get("t", 0.0)
                if kind in ("start", "equity") and e.get("balance") is not None:
                    balance = e["balance"]
                    if baseline is None and when >= since:
                        baseline = balance
                elif kind == "exit" and when >= since:
                    trades.append({"t": when, "mint": e.get("mint"), "pnl": e.get("pnl_usd") or 0.0})
    trades.sort(key=lambda x: x["t"])
    return {"trades": trades, "balance": balance, "baseline": baseline if baseline is not None else 100.0}


def max_drawdown_pct(trades: list[dict], baseline: float) -> float:
    equity = peak = baseline
    dd = 0.0
    for tr in trades:
        equity += tr["pnl"]
        peak = max(peak, equity)
        if peak > 0:
            dd = max(dd, (peak - equity) / peak * 100)
    return dd


def day_returns(trades: list[dict], baseline: float) -> dict[str, float]:
    """Each New York day's closed profit as a percentage of the closed equity that day started with."""
    equity, out = baseline, {}
    for day, rows in sorted_groups(trades, clock.day).items():
        pnl = sum(tr["pnl"] for tr in rows)
        out[day] = pnl / equity * 100 if equity > 0 else 0.0
        equity += pnl
    return out


def sorted_groups(trades: list[dict], key) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for tr in trades:
        out[key(tr["t"])].append(tr)
    return dict(sorted(out.items()))


def stats(lane: dict) -> dict:
    trades, baseline = lane["trades"], lane["baseline"]
    pnl = [tr["pnl"] for tr in trades]
    return {"n": len(trades), "tokens": len({tr["mint"] for tr in trades}), "days": len({clock.day(tr["t"]) for tr in trades}),
            "pnl": sum(pnl), "avg": sum(pnl) / len(pnl) if pnl else None,
            "median": sorted(pnl)[len(pnl) // 2] if pnl else None,
            "win_pct": sum(x > 0 for x in pnl) / len(pnl) * 100 if pnl else None,
            "dd": max_drawdown_pct(trades, baseline),
            "worst_day": min(day_returns(trades, baseline).values(), default=None)}


def _halves_positive(trades: list[dict]) -> bool | None:
    """Positive in both halves of the period, split at the midpoint of the first and last trade's time."""
    if len(trades) < 2:
        return None
    mid = (trades[0]["t"] + trades[-1]["t"]) / 2
    a = sum(tr["pnl"] for tr in trades if tr["t"] <= mid)
    b = sum(tr["pnl"] for tr in trades if tr["t"] > mid)
    return a > 0 and b > 0


def _most_weeks_positive(trades: list[dict]) -> bool | None:
    weeks = [sum(tr["pnl"] for tr in rows) for rows in sorted_groups(trades, clock.week).values()]
    return None if not weeks else sum(w > 0 for w in weeks) > len(weeks) / 2


def _no_single_over(trades: list[dict], groups, share: float) -> bool | None:
    """No group of trades (one token, or one trade) over `share` of a positive total."""
    total = sum(tr["pnl"] for tr in trades)
    if not trades or total <= 0:
        return None
    return max(sum(tr["pnl"] for tr in rows) for rows in groups.values()) <= total * share


def gate_checks(lane: dict) -> dict:
    """The 2026-10-29 gate's tests a lane's own log can answer. Paired tests against real_next wait for the review."""
    trades, s = lane["trades"], stats(lane)
    return {"halves": _halves_positive(trades), "weeks": _most_weeks_positive(trades),
            "worst_day": None if s["worst_day"] is None else s["worst_day"] >= -5.0,
            "best3": None if not trades else s["pnl"] - sum(sorted((tr["pnl"] for tr in trades), reverse=True)[:3]) > 0,
            "token_third": _no_single_over(trades, _by_mint(trades), 1 / 3)}


def _by_mint(trades: list[dict]) -> dict:
    out: dict[str, list[dict]] = defaultdict(list)
    for tr in trades:
        out[str(tr["mint"])].append(tr)
    return out


def tg_checks(lane: dict) -> dict:
    """The Telegram gate's tests this log can answer, at the lane's own delay and normal cost. The 5-minute delay and
    bad-case cost versions are scored in the tgcalls report, never here."""
    trades, s = lane["trades"], stats(lane)
    biggest = max(0.0, max((tr["pnl"] for tr in trades), default=0.0))
    rest = len(trades) - (1 if biggest > 0 else 0)
    return {"mean": None if s["avg"] is None else s["avg"] > 0, "median": None if s["median"] is None else s["median"] > 0,
            "halves": _halves_positive(trades), "weeks": _most_weeks_positive(trades),
            "dd15": s["dd"] <= 15.0 if trades else None,
            "trade_half": _no_single_over(trades, {i: [tr] for i, tr in enumerate(trades)}, 1 / 2),
            "sans_best": None if rest < 1 else (s["pnl"] - biggest) / rest > 0}


def _mark(v) -> str:
    return "–" if v is None else "yes" if v else "no"


def _money(x) -> str:
    return "–" if x is None else f"${x:+.2f}"


def _lane_rows(log_dir: Path, lanes: list[str], since: float) -> list[tuple[str, dict]]:
    return [(lane, read_lane(Path(log_dir).glob(f"{lane}-*.jsonl"), since)) for lane in lanes]


def _pct(x, plus: bool = False) -> str:
    return "–" if x is None else ("{:+.1f}%" if plus else "{:.0f}%").format(x)


def _stats_table(rows: list[tuple[str, dict]]) -> list[str]:
    out = ["| lane | balance | closed trades | tokens | days | P&L | avg/trade | median | win | max DD | worst day |",
           "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for lane, data in rows:
        s = stats(data)
        balance = "–" if data["balance"] is None else "${:.2f}".format(data["balance"])
        out.append(f"| {lane} | {balance} | {s['n']} | {s['tokens']} | {s['days']} | "
                   f"{_money(s['pnl'])} | {_money(s['avg'])} | {_money(s['median'])} | "
                   f"{_pct(s['win_pct'])} | {s['dd']:.1f}% | {_pct(s['worst_day'], plus=True)} |")
    return out


def build(root: Path, now: float | None = None) -> str:
    now = now or time.time()
    day_n = int((now - CAMPAIGN_START) // 86400) + 1
    total = int((CAMPAIGN_END - CAMPAIGN_START) // 86400)
    logs = root / "logs"

    lines = ["# Scorecard: every gated lane, one page", "",
             f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}. Day {day_n} of {total} (2 Nov 2026 – 2 May 2027).",
             "",
             "Real money stays paused; the only way back in is the gate in GOING_LIVE.md, and nothing on this page changes it. "
             "A daily return is never a target: this page counts evidence. Pass rules are fixed in logs/research/PREREGISTERED-*.md; "
             "nothing is judged before its full sample, and passing earns a review, not money.", ""]

    lines += ["## Real-money gate lanes (dry-run, real quotes)", "",
              "logs/research/PREREGISTERED-2026-10-29.md, counted from 29 Oct 20:00 New York. The sample it needs: at least "
              "**100 closed trades in distinct tokens over 20 days**, then its tests. `exp_nolaunch` is judged on the trades the "
              "launch check refused (logs/research/PREREGISTERED-2026-10-30-no-launch-check.md), so its row here is context only.", ""]
    rows = _lane_rows(logs / "dryrun", DRYRUN_LANES, GATE_2910)
    lines += _stats_table(rows)
    lines += ["", "Where the tests stand now, judged only at the full sample. Paired expectancy and drawdown against `real_next` "
              "on shared token-days (tests 4 and 6) are computed at the review, not here.", "",
              "| lane | both halves + | most weeks + | worst day ≥ −5% | + without best 3 | no token > ⅓ of profit |",
              "|---|---|---|---|---|---|"]
    for lane, data in rows:
        c = gate_checks(data)
        lines.append(f"| {lane} | {_mark(c['halves'])} | {_mark(c['weeks'])} | {_mark(c['worst_day'])} | {_mark(c['best3'])} | {_mark(c['token_third'])} |")

    lines += ["", "## CoinGecko top movers (paper)", "",
              "logs/research/PREREGISTERED-2026-10-30-top-movers.md. The episode gate (50 episodes, 40 coins, 20 days) is counted "
              "in the movers report; these lanes feed its test B, the same shape as the real-money gate.", ""]
    rows = _lane_rows(logs / "movers", MOVERS_LANES, 0.0)
    lines += _stats_table(rows)
    lines += ["", "| lane | both halves + | most weeks + | worst day ≥ −5% | + without best 3 | no token > ⅓ of profit |", "|---|---|---|---|---|---|"]
    for lane, data in rows:
        c = gate_checks(data)
        lines.append(f"| {lane} | {_mark(c['halves'])} | {_mark(c['weeks'])} | {_mark(c['worst_day'])} | {_mark(c['best3'])} | {_mark(c['token_third'])} |")

    started, calls = _tg_sample(root)
    lines += ["", "## Telegram discovery (paper)", "",
              "logs/research/PREREGISTERED-2026-10-30-telegram-discovery.md. The sample it needs: at least **4 weeks, 100 scoreable "
              "lane-A calls, and 30 scored trades in the lane**. Scoreability, the 5-minute delay and bad-case costs are judged in "
              "the tgcalls report; this table reads each lane's own log at normal cost.", "",
              f"Calls recorded: **{calls}**" + (f", counting since {clock.day(started)} ({(now - started) / 604800:.1f} weeks of the 4)." if started else ".") , ""]
    rows = _lane_rows(logs / "tgcalls", TG_LANES, started or 0.0)
    lines += _stats_table(rows)
    lines += ["", "| lane | mean + | median + | both halves + | most weeks + | max DD ≤ 15% | no trade > ½ of profit | + without best |", "|---|---|---|---|---|---|---|---|"]
    for lane, data in rows:
        c = tg_checks(data)
        lines.append(f"| {lane} | {_mark(c['mean'])} | {_mark(c['median'])} | {_mark(c['halves'])} | {_mark(c['weeks'])} | "
                     f"{_mark(c['dd15'])} | {_mark(c['trade_half'])} | {_mark(c['sans_best'])} |")

    lines += ["", "## What this page can't say", "",
              "- It reads each lane's own log, at that lane's delay and cost model. It can't test what a real order would fill at.",
              "- A test shown as \"no\" early means nothing either way; the gates judge full samples only.",
              "- The movers episode gate and the Telegram dual-delay tests live in their own reports, not here.",
              "- Passing changes nothing by itself: any step toward real money needs its own review and restarts the gate (GOING_LIVE.md)."]
    return "\n".join(lines) + "\n"


def _tg_sample(root: Path) -> tuple[float | None, int]:
    try:
        d = json.loads((root / "state-tgcalls" / "calls.json").read_text())
        return d.get("started_at"), len(d.get("calls") or [])
    except (OSError, ValueError):
        return None, 0
