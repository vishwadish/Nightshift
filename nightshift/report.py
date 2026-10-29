"""Morning report: read night.jsonl, write a markdown summary and trades.csv."""
from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path


def load(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def summarize(events: list[dict]) -> dict:
    start = next((e for e in events if e["e"] == "start"), {})
    morning = next((e for e in reversed(events) if e["e"] == "morning"), None)
    exits = [e for e in events if e["e"] == "exit"]
    filters = [e for e in events if e["e"] == "filter"]
    skips = [e for e in events if e["e"] == "skip"]
    stats = morning["stats"] if morning else {}
    return {
        "name": start.get("name", "nightshift"), "feed": start.get("feed"), "start_balance": start.get("balance"),
        "mode": start.get("mode") if start.get("mode") in ("dry-run", "real") else "paper",
        "wallet": start.get("wallet"), "scales": sum(1 for e in events if e["e"] == "scale"),
        "stats": stats, "exits": exits, "filters": filters, "skips": skips,
        "exit_reasons": Counter(re.sub(r"\s\d+%$", "", e["reason"].split(" (")[0]) for e in exits),
        "filter_reasons": Counter(e["reason"] for e in filters),
        "decisions": sum(1 for e in events if "line" in e),
    }


def to_markdown(s: dict) -> str:
    st = s["stats"]
    lines = [f"# Morning report: {s['name']} ({s['feed']} feed, {s['mode']})", ""]
    if s.get("wallet"):
        lines += [f"Wallet `{s['wallet']}`", ""]
    if st:
        pf = st.get("profit_factor")
        lines += [
            f"**${st['start']:.2f} → ${st['end']:.2f}** ({st['return_pct']:+.1f}%) · {st['trades']} trades · "
            f"{st['wins']} W / {st['losses']} L ({st['win_rate']:.0f}%)", "",
            "| metric | value |", "|---|---|",
            f"| expectancy / trade | ${st['expectancy_usd']:.3f} |",
            f"| profit factor | {pf if pf is not None else '∞'} |",
            f"| max drawdown (closed) | {st['max_drawdown_pct']:.1f}% |",
            f"| fees paid | ${st['fees_usd']:.2f} |",
            f"| slippage paid | ${st['slippage_usd']:.2f} |",
            f"| tokens flagged / filtered / skipped | {st.get('checked', 0)} / {st.get('filtered', 0)} / {st.get('skipped', 0)} |",
            f"| scale-outs (partial take-profits) | {s.get('scales', 0)} |",
            f"| kill switch tripped | {'yes' if st.get('halted') else 'no'} |",
            f"| decisions logged | {s['decisions']} |", "",
        ]
    if s["exits"]:
        best = max(s["exits"], key=lambda e: e["pnl_usd"])
        worst = min(s["exits"], key=lambda e: e["pnl_usd"])
        lines += [f"Best: {best['sym']} {best['pnl_usd']:+.2f} ({best['reason']}) · "
                  f"Worst: {worst['sym']} {worst['pnl_usd']:+.2f} ({worst['reason']})", ""]
    lines += ["## Why trades closed", ""] + [f"- {k}: {v}" for k, v in s["exit_reasons"].most_common()] + [""]
    lines += ["## Why tokens were filtered", ""] + [f"- {k}: {v}" for k, v in s["filter_reasons"].most_common(12)] + [""]
    lines += ["## Trades", "", "| open | close | token | size | P&L | entry reason | exit reason |", "|---|---|---|---|---|---|---|"]
    for e in s["exits"]:
        lines.append(f"| {e.get('open_clock', '')} | {e['clock'][:5]} | {e['sym']} | {e['size_pct']:.0f}% | "
                     f"{e['pnl_usd']:+.2f} ({e['pnl_pct']:+.1f}%) | {e['entry_reason']} | {e['reason']} |")
    return "\n".join(lines) + "\n"


def write_report(log_path: str | Path, out_dir: str | Path | None = None) -> tuple[Path, Path]:
    events = load(log_path)
    opens = {e["id"]: e["clock"][:5] for e in events if e["e"] == "enter"}
    for e in events:
        if e["e"] == "exit":
            e["open_clock"] = opens.get(e["id"], "")
    s = summarize(events)
    out = Path(out_dir or Path(log_path).parent)
    md = out / (Path(log_path).stem + ".report.md")
    md.write_text(to_markdown(s), encoding="utf-8")
    csv_path = out / (Path(log_path).stem + ".trades.csv")
    with open(csv_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "open", "close", "token", "entry", "exit", "size_pct", "pnl_usd", "pnl_pct",
                    "slip_exit_pct", "fees_usd", "held_min", "entry_reason", "exit_reason"])
        for e in s["exits"]:
            w.writerow([e["id"], e.get("open_clock", ""), e["clock"], e["sym"], e["entry"], e["price"], e["size_pct"],
                        e["pnl_usd"], e["pnl_pct"], e["slip"], e["fees"], e["held_min"], e["entry_reason"], e["reason"]])
    return md, csv_path
