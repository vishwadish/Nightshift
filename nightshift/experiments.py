"""The side-by-side dry runs (tools/dryrun.sh), summarised from their logs for the console's /experiments page.

Each run writes one JSONL log per session: logs/dryrun/<run>-<YYYYmmdd-HHMMSS>.jsonl. A run's summary covers all of
its sessions: closed trades, wins, P&L per $100, best and worst trade, hold times, exit reasons, what the rug check
blocked, and the checks agreed before the experiment for switching the live rules: at least 30 trades, positive after
costs in both halves, no single token more than a third of the profit, and a worst day no worse than the live
rules' worst day.
"""
from __future__ import annotations

import json
import re
import statistics
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path

COMPARE = Path(__file__).resolve().parent.parent / "config" / "compare.toml"
MIN_TRADES = 30


def runs_from(path: Path = COMPARE) -> list[tuple[str, str]]:
    """(id, name) of each rule set in the compare file; the first one is the baseline the others must beat."""
    import tomllib
    try:
        doc = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        runs = [(str(r["id"]), str(r.get("name") or r["id"])) for r in doc.get("run", []) if r.get("id")]
    except (OSError, ValueError, KeyError):
        runs = []
    return runs or [("shipped", "Shipped rules"), ("hold", "Hold up to 60 min"), ("hold20", "Hold + sell at +20%")]
_cache: dict[Path, tuple[tuple, dict]] = {}


def _session_start(path: Path) -> float | None:
    """<run>-20261028-094604.jsonl -> unix time of 2026-10-28 09:46:04, local."""
    parts = path.stem.rsplit("-", 2)
    try:
        return time.mktime(time.strptime(parts[-2] + parts[-1], "%Y%m%d%H%M%S"))
    except (ValueError, IndexError):
        return None


def exit_label(reason: str) -> str:
    """'volume faded 80%' -> 'volume faded'; 'stop 13% hit' -> 'stop hit'; 'take-profit +20%' -> 'take-profit'."""
    r = reason.split(" (")[0].split(" · ")[0]
    r = re.sub(r"[+−-]?\d[\d.,]*\s*[%×mR]?", "", r)
    return re.sub(r"\s+", " ", r.replace(" in ", " ")).strip() or reason


def match_text(m: dict) -> str:
    """A playbook's match conditions in words."""
    out = []
    if "min_liq" in m or "max_liq" in m:
        lo, hi = m.get("min_liq"), m.get("max_liq")
        out.append(f"pools ${lo / 1000:g}k–${hi / 1000:g}k" if lo and hi else f"pools under ${hi / 1000:g}k" if hi
                   else f"pools ${lo / 1000:g}k+")
    if "min_age_h" in m or "max_age_h" in m:
        out.append(f"age {m.get('min_age_h', 0):g}–{m.get('max_age_h', '∞')} h")
    if "min_vol" in m or "max_vol" in m:
        out.append(f"volatility {m.get('min_vol', 0):g}–{m.get('max_vol', '∞')}%")
    if "vol_known" in m:
        out.append("volatility measured" if m["vol_known"] else "volatility not yet measured")
    if "min_flow" in m or "max_flow" in m:
        out.append(f"5-min volume {m.get('min_flow', 0):g}–{m.get('max_flow', '∞')}× liquidity")
    return ", ".join(out) or "everything else"


def rules_text(cfg: dict | None) -> str:
    if not cfg:
        return ""
    books = cfg.get("playbook") or []
    data = " · Jupiter data (15 s)" if (cfg.get("run") or {}).get("prices") == "jupiter" else ""
    if books:
        return "rules per token: " + " · ".join(f"{b['name']} ({match_text(b.get('match') or {})})" for b in books) + data
    sc, ex, tg = cfg.get("scanner", {}), cfg.get("exec", {}), cfg.get("telegram", {})
    spike = sc.get("min_vol_spike")
    parts = []
    if tg.get("mode") == "buy":
        parts.append("buys " + (", ".join(f"@{c}" for c in tg.get("buy_from") or []) or "Telegram") + " calls if safe")
    if isinstance(spike, (int, float)) and spike < 100:              # 1000x = no signals of its own
        parts.append(f"spike ≥ {spike:g}×")
        if sc.get("max_run_up_pct"):
            parts.append(f"no chasing past +{sc['max_run_up_pct']:g}%")
    elif not parts:
        parts.append("spike")
    if sc.get("enable_dip"):
        parts.append("dips")
    if sc.get("require_vol") is False and not (tg.get("mode") == "buy" and not parts[1:]):
        parts.append("no volatility wait")
    if ex.get("stop_mode") == "fixed" and ex.get("stop_pct"):
        parts.append(f"{ex['stop_pct']:g}% stop")
    sz = cfg.get("sizer", {})
    if sz.get("mode") == "fixed_pct":
        parts.append(f"{sz.get('fixed_pct', 0):g}% a trade")
    if ex.get("volume_fade_exit"):
        parts.append("sells when volume fades")
    if ex.get("ladder"):
        parts.append("sells " + ", ".join(f"{f:.0%} at +{g:g}%" for g, f in ex["ladder"]))
    elif ex.get("tp1_r"):
        parts.append(f"half at +{ex['tp1_r']:g}R")
    if ex.get("take_profit_pct"):
        parts.append(f"all at +{ex['take_profit_pct']:g}%")
    if ex.get("time_stop_min"):
        parts.append(f"{ex['time_stop_min']:g}-min limit")
    return " · ".join(parts) + data


# Every line the engine logs starts {"e":"<kind>","t":<seconds>, (Engine.emit): most are marks and ticks, which only
# move the first and last times, so only the kinds below are parsed in full
_HEAD = re.compile(rb'\{"e":"([a-z_]+)","t":(-?\d+(?:\.\d+)?)[,}]')
_IN_FULL = {"start", "filter", "exit"}
# one log's running totals, by (file, since). Logs only grow, so each call reads on from where the last one stopped:
# reading all of them again (1 GB after three days) took 26 s at full CPU on every visit of /experiments, every 20 s
# while the page was open, and the one console answered nothing else meanwhile (2 Nov)
_parts: dict[tuple[Path, float | None], dict] = {}
_parts_lock = threading.Lock()       # the consoles summarize in a worker thread: two requests at once share one read


def _file_part(f: Path, since: float | None) -> dict | None:
    try:
        size = f.stat().st_size
    except OSError:
        return None
    part = _parts.get((f, since))
    if part is None or size < part["offset"]:          # new, or rewritten shorter: read it from the start
        part = _parts[(f, since)] = {"offset": 0, "t0": _session_start(f), "trades": [], "flags": 0, "blocked": 0,
                                     "reasons": Counter(), "sessions": 0, "deaths": 0, "cfg": None, "first_t": None,
                                     "last_t": None}
    if size == part["offset"]:
        return part
    try:
        with open(f, "rb") as fh:
            fh.seek(part["offset"])
            chunk = fh.read(size - part["offset"])
    except OSError:
        return part
    lines = chunk.split(b"\n")
    tail = lines.pop()                                  # after the last newline: nothing, or a line still being written
    used = len(chunk) - len(tail)
    if tail:
        try:
            json.loads(tail)                            # complete, its newline not written yet: only the end can be
            lines.append(tail)
            used = len(chunk)
        except ValueError:
            pass                                        # cut off mid-line: the next call reads it whole
    t0 = part["t0"]
    for raw in lines:
        m, e = _HEAD.match(raw), None
        if m:
            kind, rel = m[1].decode(), float(m[2])
        if not m or kind in _IN_FULL:
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            kind, rel = e.get("e"), e.get("t")
        when = t0 + rel if t0 is not None and isinstance(rel, (int, float)) else None
        if since is not None and (when is None or when < since):
            continue
        if when is not None:
            part["first_t"] = when if part["first_t"] is None else min(part["first_t"], when)
            part["last_t"] = when if part["last_t"] is None else max(part["last_t"], when)
        if kind == "start":
            part["sessions"] += 1
            part["cfg"] = e.get("config") or part["cfg"]
        elif kind == "flag":
            part["flags"] += 1
        elif kind == "episode":                         # a reset_on_halt lane's life ended (its stop was hit)
            part["deaths"] += 1
        elif kind == "filter":
            part["blocked"] += 1
            part["reasons"][e.get("reason", "")] += 1
        elif kind == "exit":
            part["trades"].append({"t": when, "clock": e.get("clock"), "sym": e.get("sym"), "usd": e.get("pnl_usd", 0.0),
                                   "pct": e.get("pnl_pct", 0.0), "held": e.get("held_min"), "reason": e.get("reason", ""),
                                   "exit": exit_label(e.get("reason", ""))})
    part["offset"] += used
    return part


def _read(files: list[Path], since: float | None = None) -> dict:
    with _parts_lock:
        parts = [p for p in (_file_part(f, since) for f in files) if p is not None]
        reasons: Counter = Counter()
        for p in parts:
            reasons.update(p["reasons"])
        firsts = [p["first_t"] for p in parts if p["first_t"] is not None]
        lasts = [p["last_t"] for p in parts if p["last_t"] is not None]
        cfgs = [p["cfg"] for p in parts if p["cfg"]]
        return {"trades": [x for p in parts for x in p["trades"]], "flags": sum(p["flags"] for p in parts),
                "blocked": sum(p["blocked"] for p in parts), "blocked_reasons": reasons.most_common(3),
                "sessions": sum(p["sessions"] for p in parts), "deaths": sum(p["deaths"] for p in parts),
                "cfg": cfgs[-1] if cfgs else None, "first_t": min(firsts, default=None), "last_t": max(lasts, default=None)}


def summarize_run(files: list[Path], since: float | None = None) -> dict:
    d = _read(sorted(files), since)
    tr = d["trades"]
    n, pnl = len(tr), round(sum(x["usd"] for x in tr), 2)
    by_token: dict[str, float] = defaultdict(float)
    by_day: dict[str, float] = defaultdict(float)
    for x in tr:
        by_token[x["sym"]] += x["usd"]
        if x["t"] is not None:
            by_day[time.strftime("%Y-%m-%d", time.localtime(x["t"]))] += x["usd"]
    half = n // 2
    halves = [tr[:half], tr[half:]] if n >= 2 else []
    return {
        "trades": n, "wins": sum(x["usd"] > 0 for x in tr), "pnl_usd": pnl,
        "avg_pct": round(statistics.mean(x["pct"] for x in tr), 2) if tr else None,
        "best_pct": max((x["pct"] for x in tr), default=None), "worst_pct": min((x["pct"] for x in tr), default=None),
        "median_hold_min": statistics.median(x["held"] for x in tr if x["held"] is not None) if any(x["held"] is not None for x in tr) else None,
        "exits": Counter(x["exit"] for x in tr).most_common(), "flags": d["flags"], "blocked": d["blocked"],
        "blocked_reasons": d["blocked_reasons"], "sessions": d["sessions"], "deaths": d["deaths"], "rules": rules_text(d["cfg"]),
        "since": d["first_t"], "last_seen": d["last_t"],
        "recent": [{k: x[k] for k in ("clock", "sym", "usd", "pct", "held", "reason")} for x in tr[-8:]][::-1],
        "pcts": [x["pct"] for x in tr][-40:],
        "curve": [round(v, 2) for v in _cumsum(x["usd"] for x in tr)][-200:],
        "half_avgs": [round(statistics.mean(x["usd"] for x in h), 3) for h in halves],
        "top_token_share": round(max(by_token.values()) / pnl, 2) if pnl > 0 and by_token else None,
        "worst_day_usd": round(min(by_day.values()), 2) if by_day else None,
    }


def _cumsum(xs):
    total = 0.0
    for x in xs:
        total += x
        yield total


def verdict(run: dict, shipped: dict | None) -> list[dict]:
    """The switch checks, each {"label", "ok", "detail"}. ok is None while there's not enough data to say."""
    n = run["trades"]
    halves = run["half_avgs"]
    share = run["top_token_share"]
    worst, base = run["worst_day_usd"], (shipped or {}).get("worst_day_usd")
    return [
        {"label": f"{MIN_TRADES}+ closed trades", "ok": n >= MIN_TRADES, "detail": f"{n} of {MIN_TRADES}"},
        {"label": "positive after costs in both halves", "ok": (len(halves) == 2 and all(h > 0 for h in halves)) if n >= 4 else None,
         "detail": " · ".join(f"{h:+.2f}" for h in halves) + " $/trade" if halves else "needs trades"},
        {"label": "no token over a third of the profit", "ok": (share <= 1 / 3) if share is not None else None,
         "detail": f"top token {share:.0%} of it" if share is not None else "no profit yet"},
        {"label": "worst day no worse than the live rules", "ok": (worst >= base) if worst is not None and base is not None else None,
         "detail": f"{worst:+.2f} vs {base:+.2f}" if worst is not None and base is not None else "needs a closed day on both"},
    ]


def summarize(log_dir: Path, now: float | None = None, compare: Path = COMPARE) -> dict:
    log_dir = Path(log_dir)
    runs = []
    for name, title in runs_from(compare):
        files = sorted(log_dir.glob(f"{name}-*.jsonl"))
        key = tuple((f.name, f.stat().st_mtime, f.stat().st_size) for f in files if f.exists())
        hit = _cache.get(log_dir / name)
        if hit and hit[0] == key and now is None:
            summary = hit[1]
        else:
            summary = summarize_run(files)
            _cache[log_dir / name] = (key, summary)
        seen = summary["last_seen"]
        status = "no data" if not summary["sessions"] else "running" if seen and (now or time.time()) - seen < 180 else "stopped"
        runs.append({"name": name, "title": title, **summary, "status": status})
    shipped = runs[0]
    for r in runs:
        r["checks"] = verdict(r, shipped) if r is not shipped else []
    return {"runs": runs, "min_trades": MIN_TRADES, "updated": time.strftime("%H:%M:%S"),
            "found": any(r["sessions"] for r in runs)}


CHAINS = (("solana", "Solana"), ("ethereum", "Ethereum"), ("base", "Base"), ("bsc", "BNB Chain"))
CHAIN_LANES = ("router", "main")


def chains(chain_dir: Path, solana_dir: Path, now: float | None = None) -> dict:
    """The same rule sets on four markets over the same hours: Solana's dry run against the paper runs on the other
    chains (tools/chains.sh, <chain_dir>/<chain>/). The window starts when the first chain run did. Those bots were archived
    on 30 Oct: while they're stopped Solana's numbers would run on past theirs, so nothing is shown. Their logs stay."""
    chain_dir, solana_dir = Path(chain_dir), Path(solana_dir)
    starts = [_session_start(f) for f in chain_dir.glob("*/router-*.jsonl")]
    starts = [x for x in starts if x]
    if not starts or not (chain_dir / "chains.on").exists():
        return {"found": False, "chains": []}
    since, now = min(starts), now or time.time()
    out = []
    for key, title in CHAINS:
        folder = solana_dir if key == "solana" else chain_dir / key
        row = {"chain": key, "title": title, "lanes": {}}
        for lane in CHAIN_LANES:
            files = sorted(folder.glob(f"{lane}-*.jsonl"))
            sig = (since, tuple((f.name, f.stat().st_mtime, f.stat().st_size) for f in files if f.exists()))
            hit = _cache.get(folder / f"chains-{lane}")
            if not (hit and hit[0] == sig):
                hit = (sig, summarize_run(files, since) if files else None)
                _cache[folder / f"chains-{lane}"] = hit
            r = hit[1]
            if r is None:
                row["lanes"][lane] = None
                continue
            seen = r["last_seen"]
            row["lanes"][lane] = {k: r[k] for k in ("trades", "wins", "pnl_usd", "avg_pct", "flags", "blocked", "best_pct",
                                                    "worst_pct", "exits")} | {
                "blocked_top": r["blocked_reasons"][0][0] if r["blocked_reasons"] else None,
                "status": "running" if seen and now - seen < 180 else "stopped"}
        out.append(row)
    return {"found": True, "since": since, "chains": out, "lanes": list(CHAIN_LANES)}
