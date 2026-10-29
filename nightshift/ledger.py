"""One account ledger across every session (the 29 Oct audit: the per-session morning reports had 13 of 27 real
trades, because a session that ends by Ctrl-C twice, a crash or Sell everything may not write one).

  python -m nightshift ledger [--mode real|dry-run]      # -> logs/<mode>-ledger.csv, and a summary

Reads every logs/live-<mode>-*.jsonl in time order: each closed trade with its session, date, playbook, result and
why it ended; the account's balance at the first and the last wallet check.
"""
from __future__ import annotations

import csv
import json
import statistics
import time
from collections import defaultdict
from pathlib import Path

from .experiments import _session_start

ROOT = Path(__file__).resolve().parent.parent


def read(mode: str = "real", logs: Path = ROOT / "logs") -> dict:
    trades, wallets, sessions = [], [], []
    for f in sorted(logs.glob(f"live-{mode}-*.jsonl")):
        t0 = _session_start(f)
        if t0 is None:
            continue
        sessions.append(f.name)
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            when = t0 + (e.get("t") or 0)
            if e.get("e") == "exit":
                trades.append({"time": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when)), "session": f.name,
                               "sym": e.get("sym"), "mint": e.get("mint"), "playbook": (e.get("entry_reason") or "").split(":")[0],
                               "pnl_usd": e.get("pnl_usd", 0.0), "pnl_pct": e.get("pnl_pct", 0.0),
                               "held_min": e.get("held_min"), "reason": e.get("reason", ""), "fees": e.get("fees")})
            elif e.get("e") == "wallet" and e.get("book_equity_usd") is not None:
                wallets.append((when, e["book_equity_usd"], e.get("tradable_usd"), e.get("sol")))
            elif e.get("e") == "start" and e.get("balance") is not None:
                wallets.append((when, e["balance"], None, None))
    trades.sort(key=lambda x: x["time"])
    return {"trades": trades, "wallets": sorted(wallets), "sessions": sessions}


def summary(d: dict) -> str:
    tr, w = d["trades"], d["wallets"]
    if not tr:
        return "no closed trades"
    pn = [x["pnl_usd"] for x in tr]
    lines = [f"{len(d['sessions'])} sessions · {len(tr)} closed trades · ${sum(pn):+.2f} · {sum(p > 0 for p in pn)} won "
             f"({sum(p > 0 for p in pn) / len(pn):.0%}) · median {statistics.median(x['pnl_pct'] for x in tr):+.2f}% a trade"]
    if w:
        lines.append(f"account: ${w[0][1]:.2f} at the first check, ${w[-1][1]:.2f} at the last "
                     f"({time.strftime('%m-%d %H:%M', time.localtime(w[-1][0]))})")
    stops = [x for x in tr if x["reason"].startswith("stop")]
    lines.append(f"30% stops: {len(stops)} trades, ${sum(x['pnl_usd'] for x in stops):+.2f} · everything else: "
                 f"{len(tr) - len(stops)} trades, ${sum(x['pnl_usd'] for x in tr if x not in stops):+.2f}")
    seen, first, again = set(), [], []
    for x in tr:
        (again if x["mint"] in seen else first).append(x)
        seen.add(x["mint"])
    lines.append(f"first trade in a token: {len(first)}, ${sum(x['pnl_usd'] for x in first):+.2f} · repeats: {len(again)}, "
                 f"${sum(x['pnl_usd'] for x in again):+.2f}, {sum(x['pnl_usd'] > 0 for x in again)} won")
    for key in ("playbook", "day"):
        g = defaultdict(list)
        for x in tr:
            g[x["time"][:10] if key == "day" else x["playbook"] or "-"].append(x["pnl_usd"])
        lines.append(f"by {key}: " + " · ".join(f"{k} {len(v)}t ${sum(v):+.2f}" for k, v in sorted(g.items())))
    return "\n".join(lines)


def write_csv(d: dict, path: Path) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        cols = ["time", "session", "sym", "mint", "playbook", "pnl_usd", "pnl_pct", "held_min", "reason", "fees"]
        wr = csv.DictWriter(fh, fieldnames=cols)
        wr.writeheader()
        for x in d["trades"]:
            wr.writerow({k: x.get(k) for k in cols})
