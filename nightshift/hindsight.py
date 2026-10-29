"""Hindsight: what happened to every token after the bot bought, skipped or blocked it.

  python -m nightshift hindsight                      # logs/dryrun, the last 48 h -> logs/hindsight-<time>.md
  python -m nightshift hindsight logs/ --hours 24

Reads the decision logs, and the market tapes in the same folders for each token's address and price at the moment of
the decision. Fetches each token's 5-minute price history from GeckoTerminal up to now, and its state today from
DexScreener. Every decision is graded the same way: the price move 1 h and 4 h later and now, the best and worst point
in the first hour, what buying right then would have made with a +15% target and a -15% stop held at most an hour
(after a 2% round trip; a 5-minute candle that touches both counts as the stop), and whether the token is dead now.
The report groups them by what the bot did, by skip reason, by rug-check reason, by signal type and by the token's
move in the hour before the signal, and lists each trade with what the price did after the sale.

Read it as evidence for experiments, not as a tuning target: a pattern found here goes into config/compare.toml as a
new rule set and has to win live before it replaces anything.
"""
from __future__ import annotations

import json
import statistics
import time
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

GT = "https://api.geckoterminal.com/api/v2/networks/solana"
COST = 2.0
SKIP_LABELS = (("cooling off", "cooling off after losses"), ("too volatile", "too volatile for a stop"),
               ("too calm", "too calm to beat costs"), ("not enough price history", "not enough price history"),
               ("falling knife", "falling knife"), ("positions already open", "max positions open"),
               ("rate cap", "hourly trade cap"), ("price ran", "price ran before the fill"), ("stablecoin", "stablecoin"),
               ("risk-off", "market risk-off"), ("ticket", "ticket below the minimum"), ("live caps", "live $ caps"),
               ("price impact", "price impact too high"), ("buying and selling", "round trip too costly"),
               ("no sell route", "no sell route"), ("faded", "faded before confirming"), ("no confirmation", "never confirmed"))
CHECK_LABELS = {"insiders": "insiders over the limit", "mint authority": "mint authority still on",
                "freeze authority": "freeze authority on", "top-10 holders": "top 10 wallets hold too much",
                "LP lock %": "LP not locked", "LP lock time": "LP lock too short", "holders": "too few holders",
                "rugcheck score": "RugCheck score too high", "rugcheck danger flag": "RugCheck danger flag",
                "dev wallet": "dev wallet too big", "token extension": "risky token extension",
                "safety data": "safety data unavailable", "liquidity": "liquidity too low"}


def label(d: dict) -> str:
    r = d.get("reason") or ""
    if d["kind"] == "filter":
        if d.get("check") in CHECK_LABELS:
            return CHECK_LABELS[d["check"]]
        for k, v in (("insider", "insiders over the limit"), ("top 10", "top 10 wallets hold too much"),
                     ("mint authority", "mint authority still on"), ("freeze authority", "freeze authority on"),
                     ("LP locked", "LP lock too short"), ("LP not locked", "LP not locked"), ("LP only", "LP not locked"),
                     ("dev wallet", "dev wallet too big"), ("holders", "too few holders"), ("rugcheck score", "RugCheck score too high")):
            if k in r:
                return v
        return r.split(" (")[0]
    if d["kind"] == "skip":
        return next((v for k, v in SKIP_LABELS if k in r), r.split(" (")[0])
    if d["kind"] == "flag":
        return "dip" if r.startswith("flush") else "breakout" if r.startswith("breakout") else \
            "spike" if r.startswith("spike") else "your pick" if r.startswith("your pick") else "other"
    return d["kind"]


# ------------------------------------------------------------------ inputs
def load_tapes(files) -> tuple[dict, dict]:
    """mint -> sorted [(t, price)], and sym -> {mint: rows} for logs older than the mint field."""
    series, syms = defaultdict(list), defaultdict(lambda: defaultdict(int))
    for f in files:
        for line in Path(f).read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                r = json.loads(line)
                series[r["mint"]].append((r["t"], r["p"]))
                syms[r["sym"]][r["mint"]] += 1
            except (ValueError, KeyError):
                continue
    for s in series.values():
        s.sort()
    return series, syms


def price_at(series: dict, mint: str, t: float, tol: float = 90) -> float | None:
    s = series.get(mint)
    if not s:
        return None
    i = bisect_left(s, (t,))
    near = [x for x in s[max(i - 1, 0):i + 1] if abs(x[0] - t) <= tol]
    return min(near, key=lambda x: abs(x[0] - t))[1] if near else None


def load_decisions(files, series: dict, syms: dict, since: float = 0.0) -> list[dict]:
    """flag / skip / filter / enter / exit events with an absolute time, the token's address, and the price then."""
    out = []
    for f in files:
        f = Path(f)
        end = f.stat().st_mtime
        day = time.strftime("%Y-%m-%d", time.localtime(end))
        opens = {}
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            kind = e.get("e")
            if kind not in ("flag", "skip", "filter", "enter", "exit") or not e.get("clock"):
                continue
            t = time.mktime(time.strptime(f"{day} {e['clock'][:8]}", "%Y-%m-%d %H:%M:%S"))
            if t > end + 60:                       # clock later than the file's last write: the day before
                t -= 86400
            if t < since:
                continue
            mint = e.get("mint")
            if not mint and e.get("sym") in syms:
                cands = syms[e["sym"]]
                near = [m for m in cands if price_at(series, m, t, 300) is not None]
                mint = near[0] if len(near) == 1 else max(cands, key=cands.get)
            if not mint:
                continue
            d = {"kind": kind, "t": t, "sym": e.get("sym"), "mint": mint, "reason": e.get("reason", ""),
                 "check": e.get("check"), "file": f.name, "p": price_at(series, mint, t)}
            if kind == "enter":
                d["p"] = e.get("price")
                opens[e.get("id")] = d
            elif kind == "exit":
                d.update(p=e.get("price"), pnl_pct=e.get("pnl_pct"), held=e.get("held_min"))
                o = opens.get(e.get("id"))
                if o:
                    d.update(entry_t=o["t"], entry_p=o["p"])
            out.append(d)
    return out


async def fetch(mints, gt, ds) -> tuple[dict, dict]:
    """GeckoTerminal 5-minute candles (up to ~3.5 days) per token, and DexScreener's view of it now."""
    from .feeds.live import DS, parse_ds_pairs
    now, state, paths = time.time(), {}, {}
    mints = sorted(mints)
    for i in range(0, len(mints), 30):
        try:
            doc = await ds.get_json(f"{DS}/tokens/v1/solana/{','.join(mints[i:i + 30])}", retries=2)
        except Exception:
            continue
        for m, s in parse_ds_pairs(doc, now).items():
            state[m] = {"price": s.price, "liq": s.liquidity_usd}
    for m in mints:
        try:
            pools = await gt.get_json(f"{GT}/tokens/{m}/pools?page=1", retries=2)
            pool = pools["data"][0]["attributes"]["address"] if pools and pools.get("data") else None
            if pool:
                r = await gt.get_json(f"{GT}/pools/{pool}/ohlcv/minute?aggregate=5&limit=1000&currency=usd&token={m}",
                                      retries=2)
                paths[m] = sorted(((r or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or [])
        except Exception:
            continue
    return paths, state


# ------------------------------------------------------------------ grading
def _close_at(c: list, t: float) -> float | None:
    best = None
    for x in c:
        if x[0] > t:
            break
        best = x
    return best[4] if best else None


def clean(c: list) -> list:
    """Clip bad prints: a candle whose high, low or close is 10x away from both neighbours' closes is a data glitch
    (GeckoTerminal has shown +64,546,918,061% in one 5-minute candle), not a move anyone could trade."""
    out = [list(x) for x in c]
    for i in range(1, len(out) - 1):
        a, x, b = out[i - 1][4], out[i], out[i + 1][4]
        lo_n, hi_n = min(a, b), max(a, b)
        if lo_n <= 0:
            continue
        if x[4] > 10 * hi_n or x[4] < lo_n / 10:
            x[4] = (a + b) / 2
        x[2] = min(x[2], 10 * hi_n) if x[2] > 10 * hi_n else x[2]
        x[3] = max(x[3], lo_n / 10) if x[3] < lo_n / 10 else x[3]
        x[2], x[3] = max(x[2], x[1], x[4]), min(x[3], x[1], x[4])
    return out


def outcome(c: list, t: float, p0: float | None, now_state: dict | None, now: float) -> dict | None:
    """Grade one decision against the candles [ts, o, h, l, c, v] that follow it."""
    c = clean(c)
    p0 = p0 or _close_at(c, t)
    after = [x for x in c if x[0] >= t - 300]
    if not after or not p0:
        return None
    rel = lambda v: (v / p0 - 1) * 100
    w1 = [x for x in after if x[0] < t + 3600]
    ft = None
    for x in w1:
        if rel(x[3]) <= -15:
            ft = -15.0
            break
        if rel(x[2]) >= 15:
            ft = 15.0
            break
    if ft is None and w1:
        ft = rel(w1[-1][4])
    p_now = now_state["price"] if now_state else after[-1][4]
    p_before = _close_at(c, t - 3600)
    return {"r1h": rel(_close_at(c, t + 3600) or after[-1][4]), "r4h": rel(_close_at(c, t + 4 * 3600) or after[-1][4]),
            "rnow": rel(p_now), "up1h": rel(max(x[2] for x in w1)) if w1 else None,
            "dn1h": rel(min(x[3] for x in w1)) if w1 else None, "ft15": ft - COST if ft is not None else None,
            "dead": now_state is None or now_state["liq"] < 5000 or rel(p_now) < -90,
            "trend1h": (_close_at(c, t) / p_before - 1) * 100 if p_before and _close_at(c, t) else None,
            "hours": (now - t) / 3600}


def grade(decisions: list[dict], paths: dict, state: dict, now: float | None = None) -> list[dict]:
    now = now or time.time()
    out = []
    for d in decisions:
        o = outcome(paths.get(d["mint"]) or [], d["t"], d["p"], state.get(d["mint"]), now)
        if o:
            out.append({**d, "o": o})
    return out


def _dedupe(ds, key):
    """The same token turned down for the same reason by several rule sets, or poll after poll: count it once."""
    seen, out = {}, []
    for d in sorted(ds, key=lambda d: d["t"]):
        k = (d["mint"], key(d))
        if k in seen and d["t"] - seen[k] < 1800:
            continue
        seen[k] = d["t"]
        out.append(d)
    return out


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.mean(xs) if xs else None


def _median(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _f(v, d=1):
    return "–" if v is None else f"{v:+.{d}f}%"


def _table(title: str, groups: list[tuple[str, list]]) -> list[str]:
    lines = [f"### {title}", "", "| | n | buy +15/−15, 1 h | 1 h | 4 h | now | best in 1 h | worst in 1 h | dead now |",
             "|---|---|---|---|---|---|---|---|---|"]
    for name, g in groups:
        o = [d["o"] for d in g]
        lines.append(f"| {name} | {len(g)} | {_f(_mean(x['ft15'] for x in o))} | {_f(_median(x['r1h'] for x in o))} | "
                     f"{_f(_median(x['r4h'] for x in o))} | {_f(_median(x['rnow'] for x in o), 0)} | "
                     f"{_f(_median(x['up1h'] for x in o))} | {_f(_median(x['dn1h'] for x in o))} | "
                     f"{sum(x['dead'] for x in o) / len(o):.0%} |")
    return lines + [""]


def report(graded: list[dict], paths: dict, state: dict, now: float | None = None) -> str:
    now = now or time.time()
    by = lambda items: sorted(items.items(), key=lambda kv: -len(kv[1]))
    out = [f"# Hindsight · {time.strftime('%Y-%m-%d %H:%M', time.localtime(now))}", "",
           f"{len(graded)} decisions about {len({d['mint'] for d in graded})} tokens, graded by what the price did next. "
           "\"buy +15/−15, 1 h\": the average result of buying at that moment with a +15% target and a −15% stop, held "
           "at most an hour, after a 2% round trip (about −2% means no edge). 1 h, 4 h, now, best and worst: medians.", ""]
    fate = {}
    for d in graded:
        if d["kind"] in ("skip", "filter", "enter"):
            fate.setdefault((d["mint"], round(d["t"] / 60)), d["kind"])
    flags = _dedupe([d for d in graded if d["kind"] == "flag"], lambda d: "flag")
    what = defaultdict(list)
    for d in flags:
        k = next((fate[(d["mint"], round(d["t"] / 60) + i)] for i in range(3) if (d["mint"], round(d["t"] / 60) + i) in fate), None)
        what[{"enter": "bought", "skip": "skipped", "filter": "blocked by the rug check"}.get(k, "no decision (entries stopped)")].append(d)
    out += _table("Every flagged token, by what the bot did", by(what))
    sig = defaultdict(list)
    for d in flags:
        sig[label(d)].append(d)
    out += _table("By signal type", by(sig))
    trend = defaultdict(list)
    for d in flags:
        tr = d["o"]["trend1h"]
        if tr is not None and label(d) != "dip":
            trend["down >10%" if tr < -10 else "down 0–10%" if tr < 0 else "up 0–10%" if tr < 10 else "up >10%"].append(d)
    out += _table("Spikes and breakouts, by the token's move in the hour before the signal",
                  [(k, trend[k]) for k in ("down >10%", "down 0–10%", "up 0–10%", "up >10%") if trend[k]])
    sk = defaultdict(list)
    for d in _dedupe([d for d in graded if d["kind"] == "skip"], label):
        sk[label(d)].append(d)
    out += _table("Skipped, by reason: what buying anyway would have done", by(sk))
    fl = defaultdict(list)
    for d in _dedupe([d for d in graded if d["kind"] == "filter"], label):
        fl[label(d)].append(d)
    passed = _dedupe([d for d in graded if d["kind"] in ("enter", "skip")], lambda d: "passed")
    out += _table("Blocked by the rug check, by reason, against tokens that passed it", by(fl) + [("(passed the rug check)", passed)])
    trades = [d for d in graded if d["kind"] == "exit" and d.get("entry_p")]
    out += ["### Our trades, and what the price did after the sale", "",
            "| bought | token | ours | held | 1 h after the sale | best in that hour | held 60 min instead | now vs our buy | why it sold |",
            "|---|---|---|---|---|---|---|---|---|"]
    for d in sorted(trades, key=lambda d: d["t"]):
        c = paths.get(d["mint"]) or []
        h60 = _close_at(c, d["entry_t"] + 3600)
        now_p = (state.get(d["mint"]) or {}).get("price")
        out.append(f"| {time.strftime('%d %H:%M', time.localtime(d['entry_t']))} | {d['sym']} | {_f(d['pnl_pct'])} | "
                   f"{d['held'] or 0:.0f} min | {_f(d['o']['r1h'])} | {_f(d['o']['up1h'])} | "
                   f"{_f((h60 / d['entry_p'] - 1) * 100 - COST if h60 else None)} | "
                   f"{_f((now_p / d['entry_p'] - 1) * 100 if now_p else None, 0)} | {d['reason']} |")
    return "\n".join(out + [""])


async def run(dirs, hours: float = 48.0, client=None) -> tuple[str, list]:
    from .feeds.http import RateLimitedClient
    dirs = [Path(d) for d in dirs]
    files = [f for d in dirs for f in (sorted(d.glob("*.jsonl")) if d.is_dir() else [d])]
    tapes = [f for f in files if f.name.startswith("tape")]
    logs = [f for f in files if not f.name.startswith("tape")]
    series, syms = load_tapes(tapes)
    decisions = load_decisions(logs, series, syms, since=time.time() - hours * 3600)
    from .feeds.coingecko import Gecko
    paths, state = await fetch({d["mint"] for d in decisions}, client or Gecko(600, RateLimitedClient(25)),
                               client or RateLimitedClient(60))
    graded = grade(decisions, paths, state)
    return report(graded, paths, state), graded
