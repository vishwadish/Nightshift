"""What the existing bot saw and decided about a token, from its tapes and logs. Everything here only ever reads them.

A tape line is one token on one poll, so the tapes say when a token first reached the watch list and what it looked like then. The
lanes' logs say what each rule set decided. And replaying a token's tape through the real Scanner says why it was never flagged.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path

from ..agents.scanner import Scanner
from ..experiments import _session_start
from ..models import Snapshot

DECISIONS = {"flag", "filter", "pass", "skip", "size", "arm", "confirm", "enter", "scale", "exit", "pick"}


class TapeIndex:
    """First and last sighting of every mint. It resumes from saved offsets, so only new lines are read after the first time."""

    def __init__(self, tape_dir: Path, path: Path | None = None):
        self.dir, self.path = Path(tape_dir), Path(path) if path else None
        self.offsets: dict[str, int] = {}
        self.first: dict[str, dict] = {}
        self.last: dict[str, float] = {}
        self.earliest: float | None = None
        if self.path and self.path.exists():
            try:
                d = json.loads(self.path.read_text())
                self.offsets, self.first, self.last, self.earliest = d["offsets"], d["first"], d["last"], d.get("earliest")
            except (OSError, ValueError, KeyError):
                self.offsets, self.first, self.last = {}, {}, {}   # it can all be read again

    def update(self) -> int:
        new = 0
        for f in sorted(self.dir.glob("tape-*.jsonl")):
            try:
                pos = self.offsets.get(f.name, 0)
                if f.stat().st_size <= pos:
                    continue
                with open(f, "rb") as fh:
                    fh.seek(pos)
                    data = fh.read()
            except OSError:
                continue
            end = data.rfind(b"\n")
            if end < 0:
                continue                           # a line still being written: next time
            for line in data[:end].split(b"\n"):
                try:
                    e = json.loads(line)
                    mint, t = e["mint"], e["t"]
                except (ValueError, KeyError, TypeError):
                    continue
                new += 1
                self.earliest = t if self.earliest is None else min(self.earliest, t)
                if mint not in self.first:
                    self.first[mint] = {k: e.get(k) for k in ("t", "sym", "p", "liq", "v5", "v1h", "b", "s", "age", "org")}
                self.last[mint] = t
            self.offsets[f.name] = pos + end + 1
        return new

    def save(self) -> None:
        if not self.path:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"offsets": self.offsets, "first": self.first, "last": self.last, "earliest": self.earliest}, separators=(",", ":")))
        os.replace(tmp, self.path)

    def view(self, mint: str, now: float) -> dict:
        """Did the existing feeds see it, when, and is it on the watch list now? The tapes have a start: a token seen in their first
        minute may have been seen earlier, so that's flagged."""
        row = self.first.get(mint)
        if not row:
            return {"seen": False, "in_watch": False}
        return {"seen": True, "first_t": row["t"], "first_p": row["p"], "first": row, "last_t": self.last.get(mint), "in_watch": now - self.last.get(mint, 0) <= 300,
                "tape_start_censored": bool(self.earliest and row["t"] - self.earliest < 60)}


def tape_rows(tape_dir: Path, mint: str, since: float = 0.0, until: float = float("inf")) -> list[dict]:
    needle, out = mint.encode(), []
    for f in sorted(Path(tape_dir).glob("tape-*.jsonl")):
        start = _session_start(f)
        if start and start > until:
            continue
        with open(f, "rb") as fh:
            for line in fh:
                if needle in line:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("mint") == mint and since <= e.get("t", 0) <= until:
                        out.append(e)
    return out


def _snap(r: dict) -> Snapshot:
    return Snapshot(r.get("sym") or "?", r["mint"], "", r["t"], r["p"], r.get("liq") or 0, r.get("v5") or 0, r.get("v1h") or 0,
                    r.get("b") or 0, r.get("s") or 0, r.get("age") or 0, organic_score=r.get("org"))


def why_no_flag(s: Snapshot, run_up: float | None, c) -> list[str]:
    """Every scanner condition this poll fails, in words (Scanner.flag stops at the first; a test keeps the two in step)."""
    out = []
    if s.liquidity_usd < c.min_liquidity_usd:
        out.append(f"liquidity ${s.liquidity_usd / 1000:,.0f}k (needs ${c.min_liquidity_usd / 1000:,.0f}k)")
    if s.age_min < c.min_age_min:
        out.append(f"{s.age_min:,.0f} min old (needs {c.min_age_min:g})")
    spike = s.vol_spike if s.age_min >= 15 else None
    if spike is None or spike < c.min_vol_spike:
        out.append(f"volume spike {spike or 0:.1f}× (needs {c.min_vol_spike:g}×)")
    if s.txns_5m < c.min_txns_5m:
        out.append(f"{s.txns_5m} trades in 5 min (needs {c.min_txns_5m})")
    elif (s.buy_share or 0) < c.spike_min_buy_share:
        out.append(f"buyers {s.buy_share or 0:.0%} of trades (needs {c.spike_min_buy_share:.0%})")
    if c.max_run_up_pct and run_up is not None and run_up > c.max_run_up_pct:
        out.append(f"already up {run_up:+.1f}% in {c.run_up_window_min:g} min (limit {c.max_run_up_pct:g}%)")
    return out


def scanner_view(rows: list[dict], c) -> dict:
    """The newest tape line through the real Scanner, with the lines before it as its history."""
    if not rows:
        return {"measured": False}
    sc = Scanner(c)
    snaps = [_snap(r) for r in rows]
    for s in snaps:
        sc.observe([s])
    s = snaps[-1]
    run = sc.change_pct(s.mint, s.t, c.run_up_window_min)
    vol = sc.vol_pct(s.mint)
    return {"measured": True, "t": s.t, "price": s.price, "liq": round(s.liquidity_usd), "spike": round(s.vol_spike, 2) if s.vol_spike is not None else None,
            "buys_5m": s.buys_5m, "sells_5m": s.sells_5m, "txns_5m": s.txns_5m, "age_min": round(s.age_min, 1), "organic": s.organic_score,
            "run_up_pct": round(run, 2) if run is not None else None, "vol_pct": round(vol, 2) if vol is not None else None,
            "history_min": round((s.t - snaps[0].t) / 60, 1), "history_points": len(snaps),
            "vol_status": "measured" if vol is not None else f"not enough price history ({len(snaps)} polls over {(s.t - snaps[0].t) / 60:.0f} min)",
            "flagged": bool(sc.flag([s], set())), "not_flagged_because": why_no_flag(s, run, c)}


def decisions(log_dir: Path, lanes: list[str], mint: str, since: float = 0.0) -> dict:
    """What each existing lane decided about this token: the first time it looked, what it did, and every reason it gave."""
    needle, out = mint.encode(), {}
    for lane in lanes:
        rows = []
        for f in sorted(Path(log_dir).glob(f"{lane}-*.jsonl")):
            t0 = _session_start(f)
            if t0 is None:
                continue
            with open(f, "rb") as fh:
                for line in fh:
                    if needle not in line:
                        continue
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    when = t0 + e.get("t", 0.0)
                    if e.get("mint") == mint and e.get("e") in DECISIONS and when >= since:
                        rows.append((when, e))
        kinds = Counter(e["e"] for _, e in rows)
        blocks = [(when, e) for when, e in rows if e["e"] in ("filter", "skip")]
        out[lane] = {"flags": kinds["flag"], "first_flag_t": next((w for w, e in rows if e["e"] == "flag"), None),
                     "first_flag": next((e.get("chip") for _, e in rows if e["e"] == "flag"), None),
                     "entered": kinds["enter"], "pnl_usd": round(sum(e.get("pnl_usd") or 0 for _, e in rows if e["e"] == "exit"), 2),
                     "first_block": blocks[0][1].get("reason") if blocks else None, "last_block": blocks[-1][1].get("reason") if blocks else None,
                     "blocks": Counter(e.get("reason") for _, e in blocks).most_common(5)}
    return out
