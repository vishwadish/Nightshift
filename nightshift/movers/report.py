"""The report, from what's been saved. It reads; it spends nothing and asks nothing of any API."""
from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path

from ..experiments import _session_start
from . import forward
from .classify import CATEGORIES, TRADABLE
from .lane import LANES
from .trail import tape_rows

LABELS = {"solana_tradable": "Solana, tradable", "supported_not_executable": "Solana, not executable", "cex_dominated": "centralized exchanges", "unsupported_chain": "unsupported chain",
          "unresolved": "unresolved", "solana_below_signal": "Solana, under +20%", None: "?"}
NEEDED = {"episodes": 50, "coins": 40, "days": 20}


def _pct(x, digits: int = 1) -> str:
    return "–" if x is None else f"{x:+.{digits}f}%"


def _when(t) -> str:
    return "–" if not t else time.strftime("%m-%d %H:%M", time.localtime(t))


def _price(p) -> str:
    return "–" if p is None else f"${p:,.6g}"


def lane_results(log_dir: Path, lanes=LANES) -> dict:
    """Each paper lane's trades and what it last said about each token, from its own logs."""
    out = {}
    for lane, *_ in lanes:
        tokens: dict[str, dict] = {}
        trades, end = [], None
        for f in sorted(Path(log_dir).glob(f"{lane}-*.jsonl")):
            t0 = _session_start(f) or 0.0
            with open(f, encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if not any(k in line for k in ('"pick"', '"filter"', '"skip"', '"enter"', '"exit"', '"equity"')):
                        continue
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    kind, mint = e.get("e"), e.get("mint")
                    if kind == "equity":
                        end = e.get("balance", end)
                    elif kind in ("pick", "filter", "skip") and mint:
                        tokens.setdefault(mint, {}).update(reason=e.get("reason"), status=e.get("status", kind), t=t0 + e.get("t", 0.0), checks=e.get("checks") or tokens.get(mint, {}).get("checks"))
                    elif kind == "enter" and mint:
                        tokens.setdefault(mint, {}).update(entered=t0 + e.get("t", 0.0), entry=e.get("price"), playbook=e.get("playbook"))
                    elif kind == "exit" and mint:
                        tokens.setdefault(mint, {}).update(exit_reason=e.get("reason"), pnl_usd=e.get("pnl_usd"), pnl_pct=e.get("pnl_pct"))
                        trades.append({"mint": mint, "t": t0 + e.get("t", 0.0), "pnl_usd": e.get("pnl_usd") or 0.0})
        out[lane] = {"tokens": tokens, "trades": trades, "pnl": round(sum(x["pnl_usd"] for x in trades), 2), "balance": end}
    return out


def _blocked_by(ep: dict, lanes: dict) -> str:
    """The rule that stopped it, from what actually happened to what would have."""
    mint, parts = ep["mint"], []
    lane = lanes.get("movers_signal", {}).get("tokens", {}).get(mint)
    if lane:
        parts.append("paper lane bought it" if lane.get("entered") else f"paper lane: {lane.get('reason')}")
    ev = ep.get("evaluation") or {}
    if ev.get("no_safety_data"):
        parts.append("rules at detection: no report from RugCheck, so nothing can pass (missing data, not a failed check)")
    elif ev:
        failed = [x["detail"] for x in ev.get("failed") or []]
        if failed:
            parts.append("rules at detection: " + "; ".join(failed[:4]) + (f"; +{len(failed) - 4} more" if len(failed) > 4 else ""))
        elif ev.get("gate"):
            parts.append(f"rules at detection: {ev['gate']}")
        else:
            parts.append("every safety check passed at detection")
    real = (ep.get("decisions") or {}).get("real_next") or {}
    if real.get("flags"):
        parts.append("real_next: " + ("bought it" if real.get("entered") else real.get("last_block") or "flagged, no entry"))
    elif (ep.get("scanner") or {}).get("not_flagged_because"):
        parts.append("never flagged: " + "; ".join(ep["scanner"]["not_flagged_because"][:2]))
    return " · ".join(parts) or ep.get("why") or "–"


def _money(ep: dict, size: float) -> str:
    marks = (ep.get("forward") or {}).get("marks") or {}
    label = next((k for k in ("24h", "4h", "1h", "30m", "15m", "5m") if k in marks), None)
    return "not measured yet" if not label else f"${size * marks[label]['net_pct'] / 100:+.2f} at {label}"


def _gate(eps: list[dict]) -> list[str]:
    """How far the evidence is from the pre-registered test. It doesn't judge before there's enough to judge."""
    measured = [e for e in eps if ((e.get("forward") or {}).get("marks") or {}).get("4h")]
    days = len({time.strftime("%Y-%m-%d", time.localtime(e["t"])) for e in eps})
    return [f"Tradable episodes with a 4-hour result: **{len(measured)}** of the {NEEDED['episodes']} needed, in {len({e['coin'] for e in measured})} coins of {NEEDED['coins']}, over {days} days of {NEEDED['days']}.",
            "**Verdict: not enough data yet, so this can't say whether the signal works.**" if len(measured) < NEEDED["episodes"] or days < NEEDED["days"]
            else "Enough episodes to run the test in logs/research/PREREGISTERED-2026-10-30-top-movers.md."]


def build(data: dict, log_dir: Path, size_usd: float = 3.0, now: float | None = None, extra: list[str] | None = None) -> str:
    now = now or time.time()
    eps = data.get("episodes") or []
    lanes = lane_results(log_dir)
    budget, outs = data.get("budget") or {}, data.get("outside") or []
    tradable = [e for e in eps if e.get("category") == TRADABLE]
    lines = ["# CoinGecko top movers: paper experiment", "",
             f"{time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}. {data.get('polls', 0)} polls, {len(eps)} Solana episodes. Credits today: {budget.get('used', 0)}"
             + (f", {budget['month_left']:,} left this month." if budget.get("month_left") is not None else "."), "",
             "Paper only: no real order can come from this. Rules: logs/research/PREREGISTERED-2026-10-30-top-movers.md.", "", *_gate(tradable), ""]

    lines += ["## Solana movers", "", "| Coin | Detected | 24h at detection / most shown | Category | Venue | Nightshift first saw | What stopped it |", "|---|---|---:|---|---|---|---|"]
    for e in eps:
        seen, v = e.get("nightshift") or {}, e.get("venue") or {}
        venue = f"{100 - v['cex_share_pct']:.0f}% DEX, top {v.get('top_market')}" if v.get("cex_share_pct") is not None else "not looked up"
        first = "never" if e.get("mint_ok") and not seen.get("seen") else "–" if not seen else f"{_when(seen['first_t'])} at {_price(seen['first_p'])}, {(e['t'] - seen['first_t']) / 3600:+.1f} h before" + (", on the watch list" if seen.get("in_watch") else "")
        lines.append(f"| {e['symbol']} | {_when(e['t'])} | {_pct(e.get('chg_24h'))} / {_pct(e.get('peak_chg'))} | {LABELS.get(e.get('category'), e.get('category'))} | {venue} | {first} | {_blocked_by(e, lanes)} |")
    if not eps:
        lines.append("| none yet | | | | | | |")

    head = "".join(f" {k} |" for k, _ in forward.HORIZONS)
    lines += ["", "## What it did after detection", "", "From the entry price (the first price at least 60 seconds after detection), gross then after costs on a $3 trade. * = measured late, not averaged.", "",
              f"| Coin | Entry |{head} Best | Worst | Hypothetical $3 trade | Paper lane |", "|---|---:|" + "---:|" * len(forward.HORIZONS) + "---:|---:|---:|---|"]
    for e in eps:
        fw = e.get("forward") or {}
        marks = fw.get("marks") or {}
        cells = "".join(f" {_pct(marks[k]['gross_pct'])} / {_pct(marks[k]['net_pct'])}{'*' if marks[k]['stale'] else ''} |" if k in marks else " – |" for k, _ in forward.HORIZONS)
        best = (fw["high"] / fw["entry_p"] - 1) * 100 if fw.get("entry_p") else None
        worst = (fw["low"] / fw["entry_p"] - 1) * 100 if fw.get("entry_p") else None
        lane = lanes.get("movers_signal", {}).get("tokens", {}).get(e["mint"]) or {}
        paper = f"{lane['pnl_usd']:+.2f} ({lane.get('exit_reason')})" if lane.get("pnl_usd") is not None else "holding" if lane.get("entered") else "no trade"
        lines.append(f"| {e['symbol']} | {_price(fw.get('entry_p'))} |{cells} {_pct(best)} | {_pct(worst)} | {_money(e, size_usd)} | {paper} |")

    lines += ["", "## Four different gains", "", "CoinGecko's number isn't what could be earned. *Shown*: the most it displayed. *At detection*: already gone when we saw it. *Remaining*: the best it reached from entry, and where it last stood. *After costs*: what a $3 trade kept.", "",
              "| Coin | Shown | At detection | Remaining: best | Remaining: last | After costs | Measured to | Gone when the bot first saw it |", "|---|---:|---:|---:|---:|---:|---|---:|"]
    for e in eps:
        b = forward.breakdown(e)
        lines.append(f"| {e['symbol']} | {_pct(b.get('shown_24h_pct'))} | {_pct(b.get('at_detection_pct'))} | {_pct(b.get('remaining_best_pct'))} | {_pct(b.get('remaining_end_pct'))} | {_pct(b.get('after_costs_pct'))} | {b.get('measured_to', '–')} | {_pct(b.get('gone_when_nightshift_saw_it_pct'))} |")

    passed = [e for e in tradable if (e.get("evaluation") or {}).get("passed")]
    nodata = [e for e in tradable if (e.get("evaluation") or {}).get("no_safety_data")]
    failed = [e for e in tradable if (e.get("evaluation") or {}).get("passed") is False and e not in nodata]
    lines += ["", "## Averages", "", "After costs. Late marks and vanished pools are counted and left out. Excess is against the median move of the same list.", "",
              "| Group | Horizon | n | Mean | ± 95% | Median | Up | Excess | Avg best | Avg worst | Late | Vanished |", "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for name, group in (("all tradable", tradable), ("passed every safety check", passed), ("failed a safety check", failed), ("no safety data", nodata)):
        for k, _ in forward.HORIZONS:
            s = forward.summarize(group, k)
            if s["n"]:
                lines.append(f"| {name} | {k} | {s['n']} | {_pct(s['mean_net'], 2)} | {s['ci95'] if s['ci95'] is not None else '–'} | {_pct(s['median_net'], 2)} | {s['hit_pct']}% | {_pct(s.get('mean_excess'), 2)} | {_pct(s['mean_mfe'], 1)} | {_pct(s['mean_mae'], 1)} | {s['stale']} | {s['vanished']} |")
    if not any(forward.summarize(tradable, k)["n"] for k, _ in forward.HORIZONS):
        lines.append("| no measured results yet | | | | | | | | | | | |")

    lines += ["", "## Paper lanes", "", "The real-money profile's rules in paper mode, on $100. A mover is added as a buy pick, and every check still has to pass.", "", "| Lane | Closed trades | P&L | Balance | Tokens looked at | Bought |", "|---|---:|---:|---:|---:|---:|"]
    for lane, name, *_ in LANES:
        r = lanes[lane]
        balance = "–" if r["balance"] is None else f"${r['balance']:.2f}"
        lines.append(f"| {lane} ({name}) | {len(r['trades'])} | ${r['pnl']:+.2f} | {balance} | {len(r['tokens'])} | {sum(1 for x in r['tokens'].values() if x.get('entered'))} |")

    lines += ["", "## Holder concentration", "", "*Raw*: what the live 30% rule reads. *Set aside*: pools, burn, vesting, bridges, likely exchanges. The 30% rule isn't changed anywhere but the movers_holders paper lane.", "",
              "| Coin | Raw top 10 | Without set-asides | Vesting | Treasury-like | Pools | Likely exchange | Would it pass, holders classified? |", "|---|---:|---:|---:|---:|---:|---:|---|"]
    for e in eps:
        ev = e.get("evaluation") or {}
        h = ev.get("holders")
        if not h:
            continue
        kinds, alt = h["by_kind"], ev.get("if_holders_classified")
        verdict = "not checked" if not alt else "yes" if alt["passed"] else "no: " + "; ".join(alt["failed"][:4])
        lines.append(f"| {e['symbol']} | {_pct(h['raw_pct']).lstrip('+')} | {_pct(h['adjusted_pct']).lstrip('+')} | {kinds.get('vesting', 0):.1f}% | {kinds.get('treasury', 0):.1f}% | {kinds.get('pool', 0):.1f}% | {kinds.get('exchange', 0):.1f}% | {verdict} |")

    if outs:
        last = outs[-1]
        rows = last["rows"]
        big = [r for r in rows if (r.get("chg_24h") or 0) >= 20]
        lines += ["", "## Outside Solana", "", f"The last pass of the whole top 1,000, at {_when(last['t'])}: {len(rows)} top gainers, {sum(1 for r in rows if str(r.get('category')).startswith('solana') or r.get('category') == 'supported_not_executable')} on Solana.", "", "| Category | Top gainers | Up 20% or more |", "|---|---:|---:|"]
        counts, counts_big = Counter(r["category"] for r in rows), Counter(r["category"] for r in big)
        for cat in [*CATEGORIES, "solana_below_signal"]:
            if counts[cat]:
                lines.append(f"| {LABELS[cat]} | {counts[cat]} | {counts_big[cat]} |")
        lines += ["", "| Coin | 24h | Volume | Chains | Category | Why |", "|---|---:|---:|---|---|---|"]
        for r in rows:
            lines.append(f"| {r['sym']} | {_pct(r['chg_24h'])} | ${(r.get('vol') or 0) / 1e6:,.1f}M | {', '.join(r.get('chains') or []) or '–'} | {LABELS.get(r['category'], r['category'])} | {r.get('why') or '–'} |")

    warn = [(e["symbol"], w) for e in eps for w in e.get("warnings") or []]
    run = data.get("warnings") or []
    lines += ["", "## Data-quality warnings", ""]
    lines += [f"- {s}: {w}" for s, w in warn] + [f"- {_when(t)}: {w}" for t, w in run[-15:]] or ["- None."]
    lines += ["", "## What this can't tell you", "",
              "- Detection can be up to 15 minutes late, on top of however old CoinGecko's own figure is.",
              "- These are model costs, not real fills. Jupiter's quote at detection is logged as a check on them.",
              "- Forward prices are DexScreener's, 45 to 90 seconds old, polled every 60 seconds, so short spikes between polls are missed.",
              "- A coin's first sighting only goes back as far as the bot's tapes. Coins off the top of the market-cap list never appear.",
              "- Holder kinds come from RugCheck's labels and each owner's on-chain program. A treasury held in an ordinary wallet looks like an ordinary wallet."]
    return "\n".join(lines + (extra or [])) + "\n"


def hindsight(eps: list[dict], tape_dir: Path, ec, size_usd: float, delay_s: float = 60.0) -> list[str]:
    """What the tapes show from the bot's own first flag. These coins were picked because they went on to be movers, so this can't
    judge anything: it shows what a rule blocked in those cases, never what blocking costs in general."""
    rows = []
    for e in eps:
        flags = [(v["first_flag_t"], lane, v) for lane, v in (e.get("decisions") or {}).items() if v.get("first_flag_t")]
        if not flags:
            continue
        start, lane, v = min(flags, key=lambda x: x[0])
        fw = forward.start(start, delay_s)
        for r in tape_rows(tape_dir, e["mint"], start, start + 90000):
            forward.update(fw, r["t"], r["p"], r.get("liq") or 0, ec, size_usd)
        marks = fw["marks"]
        cells = "".join(f" {_pct(marks[k]['gross_pct'])} / {_pct(marks[k]['net_pct'])} |" if k in marks else " – |" for k, _ in forward.HORIZONS)
        best = (fw["high"] / fw["entry_p"] - 1) * 100 if fw["entry_p"] else None
        worst = (fw["low"] / fw["entry_p"] - 1) * 100 if fw["entry_p"] else None
        rows.append(f"| {e['symbol']} | {_when(start)} ({lane}, {v.get('first_flag')}) | {_price(fw['entry_p'])} |{cells} {_pct(best)} | {_pct(worst)} | {v.get('first_block') or '–'} |")
    if not rows:
        return []
    head = "".join(f" {k} |" for k, _ in forward.HORIZONS)
    return ["", "## Hindsight: from the bot's own first flag", "", "**This can't judge any rule.** These coins are here because they went on to be movers, so of course many look like misses. It's the tapes from the first time a lane flagged each one, gross then after costs on $3.", "",
            f"| Coin | First flag | Entry |{head} Best | Worst | What stopped it |", "|---|---|---:|" + "---:|" * len(forward.HORIZONS) + "---:|---:|---|", *rows]


def latest_list_table(data: dict) -> list[str]:
    rows = data.get("latest_list") or []
    if not rows:
        return []
    out = ["", "## The list right now", "", "| Coin | Rank by market cap | 24h | 1h | Volume | Solana address |", "|---|---:|---:|---:|---:|---|"]
    for r in rows:
        out.append(f"| {r['sym']} | {r.get('rank') or '–'} | {_pct(r['chg_24h'])} | {_pct(r.get('chg_1h'))} | ${(r.get('vol') or 0) / 1e6:,.1f}M | {'yes' if r.get('solana') else 'no'} |")
    return out
