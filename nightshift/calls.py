"""Backtest a Telegram channel's token calls against real price history. Read-only: no login, no Telegram API.

  python -m nightshift calls ~/Downloads/Telegram\\ Desktop/ChatExport_2026-10-28/result.json

Input is Telegram Desktop's "Export chat history" (format: JSON, text only). For each Solana token the channel
posted (first mention only), we fetch 1-minute candles from GeckoTerminal and ask: buying `latency` minutes after
the post, with the same round-trip cost the bot pays, did the price reach +tp% or -sl% first within `hold` minutes?
Also measured: how far the token had already run in the 15 minutes before the post. Followers buying after a
big pre-post run are often the callers' exit liquidity.
"""
from __future__ import annotations

import json
import re
import statistics
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

GT = "https://api.geckoterminal.com/api/v2/networks/solana"
B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
ADDR = re.compile(r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])")
SKIP = {"So11111111111111111111111111111111111111112", "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB", "11111111111111111111111111111111"}


def is_pubkey(s: str) -> bool:
    """A real Solana address decodes from base58 to exactly 32 bytes."""
    n = 0
    for ch in s:
        i = B58.find(ch)
        if i < 0:
            return False
        n = n * 58 + i
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return len(raw) + (len(s) - len(s.lstrip("1"))) == 32


def _text(t) -> str:
    if isinstance(t, str):
        return t
    if isinstance(t, list):
        return " ".join(_text(x) for x in t)
    if isinstance(t, dict):
        return " ".join(str(t.get(k, "")) for k in ("text", "href"))
    return ""


@dataclass
class Call:
    addr: str
    t: float                      # unix seconds of the post
    text: str


def parse_export(path: Path) -> list[Call]:
    """First post per address, in time order. Accepts a single chat export (result.json)."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    calls: dict[str, Call] = {}
    for m in data.get("messages", []):
        if m.get("type") != "message":
            continue
        text = _text(m.get("text")) + " " + " ".join(_text(e) for e in m.get("text_entities", []) if isinstance(e, dict))
        if m.get("date_unixtime"):
            t = float(m["date_unixtime"])
        else:                     # old exports: local time with no zone; assume it's this machine's zone
            t = datetime.fromisoformat(m["date"]).timestamp()
        for a in ADDR.findall(text):
            if a not in SKIP and a not in calls and is_pubkey(a):
                calls[a] = Call(a, t, " ".join(text.split())[:80])
    return sorted(calls.values(), key=lambda c: c.t)


def first_touch(candles: list[list[float]], t_call: float, latency_min: float, tp: float, sl: float,
                hold_min: float, now: float | None = None) -> dict | None:
    """candles: [ts, open, high, low, close, volume], any order. Stop is assumed first when one candle spans both.
    Minutes without trades have no candle; if trading stops for good, we exit at the last price (a dead token
    is a loss, not a gap in the data)."""
    cs = sorted({int(c[0]): c for c in candles}.values(), key=lambda c: c[0])
    t_in = t_call + latency_min * 60
    after = [c for c in cs if c[0] >= t_in - 59]
    if not after or after[0][0] - t_in > 600:          # no trade within 10 min of our entry: can't say
        return None
    entry = after[0][1]
    before = [c for c in cs if c[0] <= t_call - 15 * 60]
    pre = (entry / before[-1][4] - 1) * 100 if before and t_call - before[-1][0] < 30 * 60 else None
    end = after[0][0] + hold_min * 60
    last = entry
    for c in after:
        if c[0] > end:
            break
        if c[3] <= entry * (1 - sl / 100):
            return {"entry": entry, "outcome": "stop", "ret": -sl, "pre_run": pre}
        if c[2] >= entry * (1 + tp / 100):
            return {"entry": entry, "outcome": "target", "ret": tp, "pre_run": pre}
        last = c[4]
    if cs[-1][0] < end and (now if now is not None else time.time()) < end + 300:
        return None                                    # the hold isn't over yet
    return {"entry": entry, "outcome": "time", "ret": (last / entry - 1) * 100, "pre_run": pre}


async def _pool_for(client, addr: str) -> tuple[str, str] | None:
    """(pool address, token param) for a mint; a posted pair address is used as the pool itself."""
    r = await client.get_json(f"{GT}/tokens/{addr}/pools?page=1")
    if r and r.get("data"):
        return r["data"][0]["attributes"]["address"], addr
    r = await client.get_json(f"{GT}/pools/{addr}")
    if r and r.get("data"):
        return addr, "base"
    return None


async def backtest(calls: list[Call], client, latency_min=1.0, tp=30.0, sl=15.0, hold_min=60.0, cost_pct=2.0,
                   progress=None, now: float | None = None) -> list[dict]:
    out = []
    for i, c in enumerate(calls):
        row = {"addr": c.addr, "t": c.t, "text": c.text}
        try:
            if (now or time.time()) - c.t > 179 * 86400:
                row["skip"] = "older than 180 days (GeckoTerminal's free API keeps 6 months of 1-minute prices)"
                pool = False
            else:
                pool = await _pool_for(client, c.addr)
            if pool is False:
                pass
            elif pool is None:
                row["skip"] = "not a token GeckoTerminal knows"
            else:
                before = int(c.t + (latency_min + hold_min + 10) * 60)
                limit = int(latency_min + hold_min + 40)
                r = await client.get_json(f"{GT}/pools/{pool[0]}/ohlcv/minute?aggregate=1&limit={limit}"
                                          f"&before_timestamp={before}&currency=usd&token={pool[1]}")
                candles = ((r or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or []
                res = first_touch(candles, c.t, latency_min, tp, sl, hold_min, now=now)
                if res is None:
                    row["skip"] = "no price history around the post"
                else:
                    row.update(res, net=res["ret"] - cost_pct)
        except Exception as e:                        # one bad call never stops the batch
            row["skip"] = f"{type(e).__name__}: {e}"
        out.append(row)
        if progress:
            progress(i + 1, len(calls), row)
    return out


def summary(rows: list[dict], latency_min: float, tp: float, sl: float, hold_min: float, cost_pct: float) -> str:
    done = [r for r in rows if "net" in r]
    lines = [f"{len(rows)} calls · {len(done)} with price history · buy {latency_min:g} min after the post, "
             f"sell at +{tp:g}% / -{sl:g}% or after {hold_min:g} min · {cost_pct:g}% round trip"]
    if not done:
        return "\n".join(lines + ["nothing to measure"])

    def stats(rs, label):
        v = [r["net"] for r in rs]
        if not v:
            return f"  {label:<34} n=0"
        k = [r["outcome"] for r in rs]
        return (f"  {label:<34} n={len(v):<4} target {k.count('target') / len(k):>4.0%} · stop {k.count('stop') / len(k):>4.0%}"
                f" · avg net {statistics.mean(v):+6.2f}% · median {statistics.median(v):+6.2f}%")
    lines.append(stats(done, "all calls"))
    lines.append(stats([r for r in done if r.get("pre_run") is not None and r["pre_run"] >= 30],
                       "already up 30%+ before the post"))
    lines.append(stats([r for r in done if r.get("pre_run") is not None and r["pre_run"] < 30], "not yet run up"))
    lines.append(f"  for comparison, random entries on liquid Solana tokens averaged about -{cost_pct:g}% net "
                 f"(the cost) on our own tapes. A channel helps only if 'all calls' clearly beats that.")
    return "\n".join(lines)


def fmt_row(r: dict) -> str:
    when = datetime.fromtimestamp(r["t"], timezone.utc).astimezone().strftime("%m-%d %H:%M")
    if "net" not in r:
        return f"  {when}  {r['addr'][:6]}…  skipped: {r['skip']}"
    pre = f"{r['pre_run']:+.0f}%" if r.get("pre_run") is not None else "?"
    return f"  {when}  {r['addr'][:6]}…  {r['outcome']:<6} net {r['net']:+6.1f}%  pre-post run {pre:>6}  {r['text'][:40]}"
