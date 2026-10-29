"""The same rules on four markets, side by side over the same hours: Solana (the dry run, logs/dryrun) against the
paper runs on Ethereum, Base and BNB Chain (tools/chains.sh, logs/chains/<chain>).

  .venv/bin/python tools/research/chains_report.py [since HH:MM or YYYY-mm-dd HH:MM]   # -> logs/research/chains.md

Default window: from when the chain runs started. For each chain and rule set: what the scanner flagged, what the
safety check blocked (and why), what was bought, and how it ended. Solana's paper fills use real Jupiter quotes; the
others the pool model with each pool's fee and the token's taxes.
"""
import glob
import json
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nightshift.experiments import _session_start, exit_label  # noqa: E402

CHAINS = {"Solana": ROOT / "logs/dryrun", "Ethereum": ROOT / "logs/chains/ethereum", "Base": ROOT / "logs/chains/base",
          "BNB Chain": ROOT / "logs/chains/bsc"}
LANES = ("router", "main")


def since_arg() -> float:
    if len(sys.argv) > 1:
        s = " ".join(sys.argv[1:])
        fmt = "%Y-%m-%d %H:%M" if "-" in s else "%H:%M"
        if fmt == "%H:%M":
            s = time.strftime("%Y-%m-%d ") + s
        return time.mktime(time.strptime(s, "%Y-%m-%d %H:%M"))
    starts = [_session_start(Path(f)) for f in glob.glob(str(ROOT / "logs/chains/*/router-*.jsonl"))]
    return min(x for x in starts if x) if starts else time.time() - 86400


def lane(folder: Path, rid: str, since: float) -> dict:
    d = {"flags": 0, "blocked": Counter(), "skipped": Counter(), "trades": [], "open": {}, "watching": [], "hours": 0.0}
    first = last = None
    for f in sorted(folder.glob(f"{rid}-*.jsonl")):
        t0 = _session_start(f)
        if t0 is None:
            continue
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            when = t0 + (e.get("t") or 0)
            if when < since:
                continue
            first, last = first or when, when
            k = e.get("e")
            if k == "flag":
                d["flags"] += 1
            elif k == "filter":
                d["blocked"][e.get("reason", "").split(" · ")[0][:48]] += 1
            elif k == "skip":
                d["skipped"][exit_label(e.get("reason", ""))[:40]] += 1
            elif k == "enter":
                d["open"][e.get("id")] = e.get("sym")
            elif k == "exit":
                d["open"].pop(e.get("id"), None)
                d["trades"].append({"sym": e.get("sym"), "usd": e.get("pnl_usd", 0.0), "pct": e.get("pnl_pct", 0.0),
                                    "held": e.get("held_min"), "exit": exit_label(e.get("reason", "")),
                                    "book": (e.get("entry_reason") or "").split(":")[0]})
            elif k == "market":
                d["watching"].append(e.get("watching") or 0)
    d["hours"] = (last - first) / 3600 if first and last else 0.0
    return d


def main():
    since = since_arg()
    lines = [f"Since {time.strftime('%Y-%m-%d %H:%M', time.localtime(since))} · $100 paper wallet each · $ per rule set",
             ""]
    rows = []
    for chain, folder in CHAINS.items():
        for rid in LANES:
            d = lane(folder, rid, since)
            tr = d["trades"]
            pnl = sum(x["usd"] for x in tr)
            rows.append((chain, rid, d))
            lines.append(f"{chain:9} {rid:6} {d['hours']:4.1f} h · watching ~{statistics.median(d['watching']) if d['watching'] else 0:.0f}"
                         f" · flagged {d['flags']:3} · blocked {sum(d['blocked'].values()):3} · bought {len(tr) + len(d['open']):2}"
                         f" · closed {len(tr):2}, {sum(x['usd'] > 0 for x in tr):2} won, ${pnl:+6.2f}"
                         + (f" (avg {statistics.mean(x['pct'] for x in tr):+.1f}%)" if tr else "")
                         + (f" · {len(d['open'])} open" if d["open"] else ""))
    lines.append("")
    for chain, rid, d in rows:
        if rid != "router":
            continue
        lines.append(f"{chain}, router rules")
        if d["blocked"]:
            lines.append("  blocked by: " + " · ".join(f"{r} {n}" for r, n in d["blocked"].most_common(4)))
        if d["skipped"]:
            lines.append("  skipped: " + " · ".join(f"{r} {n}" for r, n in d["skipped"].most_common(3)))
        for x in d["trades"][-8:]:
            lines.append(f"  {x['sym']:12} {x['book']:6} {x['pct']:+6.1f}% ${x['usd']:+5.2f} {x['held'] or 0:4.0f} m  {x['exit']}")
    out = "\n".join(lines)
    print(out)
    (ROOT / "logs/research/chains.md").write_text("```\n" + out + "\n```\n")


if __name__ == "__main__":
    main()
