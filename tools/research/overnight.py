"""Does the bot make more running only overnight (Eastern time)? The router rules on 30 days of CoinGecko candles.

  .venv/bin/python tools/research/overnight.py [days]        # -> logs/research/overnight.md / .json

Universe: every token the bot's tapes watched with at least $30k of liquidity (what the rules trade), its most liquid
pool (DexScreener). History: CoinGecko 5-minute pool candles (paid API, ~9 calls a token for 30 days; cached in
logs/research/ohlcv5/). On each token, the router's entry is emulated on 5-minute candles:
  a spike      the 5-minute volume is >= 2x the hour before's average 5-minute volume, and >= $3k (the bot asks
               for 40+ trades in 5 minutes; candles don't count trades)
  no chasing   the price rose no more than 3% in that candle (10% in pools of $133k+, the quick playbook)
  not too calm the last 15 minutes moved at least 2% per 10 minutes (the bot's "too calm to beat costs")
  pool age     at least 60 minutes
and the router's exits on the following candles: pools under $133k (today's liquidity) get the wild rules (30% stop,
a third at +50%, half the rest at +95%, trailing 30% after +50%, 4 hours at most), the rest the quick rules (+15%,
30% stop, 45 minutes). Bought at the signal candle's close, pool fee 1.1% a side (0.33% from $133k) plus 1% slippage.
One trade at a time per token, an hour's pause after each. No slot limit: every signal counts, so the hours compare
on equal terms. Then: results by Eastern-time hour of entry, overnight (21:00-07:00) against the day, night by night.
Caveats: today's liquidity stands in for the past; tokens alive today are survivors (better than the average token
was), which flatters every hour alike; candles hide the order of the high and the low (the stop is assumed first).
"""
import asyncio
import glob
import json
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from hold_and_launch import QUICK, WILD  # noqa: E402

from nightshift.feeds.coingecko import PRO, pro_client  # noqa: E402
from nightshift.feeds.http import RateLimitedClient  # noqa: E402

DAYS = float(sys.argv[1]) if len(sys.argv) > 1 else 30
CACHE = ROOT / "logs/research/ohlcv5"
OUT = ROOT / "logs/research/overnight"
NIGHT = lambda h: h >= 21 or h < 7


def universe() -> dict[str, float]:
    liq: dict[str, float] = {}
    for f in sorted(glob.glob(str(ROOT / "logs/dryrun/tape-2026*.jsonl"))):
        for line in open(f):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r["liq"] >= 30_000:
                liq[r["mint"]] = max(liq.get(r["mint"], 0), r["liq"])
    return liq


async def pools_for(mints: list[str]) -> dict[str, dict]:
    ds, out = RateLimitedClient(60), {}
    for i in range(0, len(mints), 30):
        doc = await ds.get_json("https://api.dexscreener.com/tokens/v1/solana/" + ",".join(mints[i:i + 30]), retries=2)
        for p in doc or []:
            m = p["baseToken"]["address"]
            liq = (p.get("liquidity") or {}).get("usd") or 0
            if m in mints and liq > out.get(m, {}).get("liq", 0):
                out[m] = {"pool": p["pairAddress"], "liq": liq, "sym": p["baseToken"].get("symbol"),
                          "created": (p.get("pairCreatedAt") or 0) / 1000}
    return out


async def candles(client, pool: str, created: float, since: float) -> list:
    f = CACHE / f"{pool}.json"
    if f.exists():
        return json.loads(f.read_text())
    rows, before = {}, int(time.time())
    while before > max(since, created):
        try:
            r = await client.get_json(f"{PRO}/networks/solana/pools/{pool}/ohlcv/minute?aggregate=5&limit=1000"
                                      f"&before_timestamp={before}&currency=usd", retries=2)
        except Exception:
            break
        got = ((r or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or []
        if not got:
            break
        for c in got:
            rows[int(c[0])] = c
        oldest = min(int(c[0]) for c in got)
        if oldest >= before:
            break
        before = oldest
    out = sorted(rows.values())
    f.write_text(json.dumps(out))
    return out


def sim(rows, i, entry_mid, rules, limit_min, fee, slip=0.01):
    """The trade bought at rows[i]'s close, on the candles after it. -> (net %, reason, exit index)."""
    entry = entry_mid * (1 + slip)
    qty, cash = (1 - fee) / entry, 0.0                 # per $1
    stop = entry * (1 - rules["stop"] / 100)
    high, trailing, steps = entry_mid, False, 0
    ladder, tp = rules.get("ladder") or [], rules.get("tp")
    t0 = rows[i][0]
    sell = lambda q, px: q * px * (1 - fee)
    for j in range(i + 1, len(rows)):
        ts, o, h, lo, c = rows[j][:5]
        if (ts - t0) / 60 >= limit_min:
            return (cash + sell(qty, o) - 1) * 100, "time", j
        if lo <= stop:
            return (cash + sell(qty, min(o, stop)) - 1) * 100, "stop", j
        if trailing and lo <= high * (1 - rules["trail"] / 100):
            return (cash + sell(qty, min(o, high * (1 - rules["trail"] / 100))) - 1) * 100, "trail", j
        if tp and h >= entry * (1 + tp / 100):
            return (cash + sell(qty, max(o, entry * (1 + tp / 100))) - 1) * 100, "target", j
        while steps < len(ladder) and h >= entry * (1 + ladder[steps][0] / 100):
            q = qty * ladder[steps][1]
            cash += sell(q, entry * (1 + ladder[steps][0] / 100))
            qty -= q
            steps += 1
            stop = max(stop, entry * 1.02)
        high = max(high, h)
        if rules.get("trail_after") and high >= entry * (1 + rules["trail_after"] / 100):
            trailing = True
    return None


def trades_for(rows, liq, created) -> list[dict]:
    wild = liq < 133_000
    rules, limit, run_up, fee = (WILD, 240, 3.0, 0.011) if wild else (QUICK, 45, 10.0, 0.0033)
    out, i, pause_until = [], 13, 0
    while i < len(rows):
        ts, o, h, lo, c, v = rows[i][:6]
        prev = [r[5] for r in rows[i - 12:i] if ts - r[0] <= 3600]
        if ts < pause_until or ts - created < 3600 or len(prev) < 6 or c <= 0 or o <= 0:
            i += 1
            continue
        avg = sum(prev) / 12                          # minutes with no trades are zero volume
        rets = [abs(rows[k][4] / rows[k - 1][4] - 1) for k in range(i - 2, i + 1) if rows[k - 1][4] > 0]
        vol10 = (sum(x * x for x in rets) / len(rets)) ** 0.5 * 2 ** 0.5 * 100 if rets else 0
        if v >= 3000 and avg > 0 and v >= 2 * avg and (c / o - 1) * 100 <= run_up and vol10 >= 2:
            res = sim(rows, i, c, rules, limit, fee)
            if res is None:
                break
            net, why, j = res
            out.append({"t": ts, "net": net, "why": why, "book": "wild" if wild else "quick"})
            pause_until = rows[j][0] + 3600
            i = j + 1
            continue
        i += 1
    return out


def stats(v):
    return (f"{len(v):5} trades · avg {statistics.mean(v):+6.2f}% · median {statistics.median(v):+6.2f}% · "
            f"won {sum(x > 0 for x in v) / len(v):4.0%}") if v else "    0 trades"


async def main():
    since = time.time() - DAYS * 86400
    liq = universe()
    info = await pools_for(list(liq))
    print(f"{len(liq)} tokens with $30k+ liquidity in the tapes · {len(info)} with a pool now", flush=True)
    CACHE.mkdir(parents=True, exist_ok=True)
    client = pro_client()
    allt, vol_by_hour, done = [], defaultdict(list), 0
    from nightshift.engine import _looks_pegged
    info = {m: p for m, p in info.items() if p["liq"] >= 30_000 and not _looks_pegged("$" + str(p["sym"] or "").upper())}
    print(f"{len(info)} still at $30k+ and not a stablecoin · up to ~{len(info) * 9:,} CoinGecko calls (cached after)", flush=True)
    sem = asyncio.Semaphore(12)                    # 12 tokens at a time; the client keeps it under 250 calls a minute

    async def one(p):
        async with sem:
            return await candles(client, p["pool"], p["created"], since)
    got = await asyncio.gather(*(one(p) for p in info.values()))
    print(time.strftime("%H:%M:%S"), "candles fetched", flush=True)
    for (m, p), rows in zip(info.items(), got):
        rows = [r for r in rows if r[0] >= since]
        if len(rows) < 30:
            continue
        for r in rows:
            vol_by_hour[time.localtime(r[0]).tm_hour].append(r[5])
        for t in trades_for(rows, p["liq"], p["created"]):
            t["sym"] = p["sym"]
            allt.append(t)
        done += 1
        if done % 50 == 0:
            print(time.strftime("%H:%M:%S"), done, "tokens,", len(allt), "trades", flush=True)

    hour = lambda t: time.localtime(t["t"]).tm_hour
    lines = [f"{done} tokens · {DAYS:g} days of 5-minute candles · {len(allt)} trades · Eastern time (EDT) · net % a trade "
             "after fees and 1% slippage", ""]
    night = [t["net"] for t in allt if NIGHT(hour(t))]
    day = [t["net"] for t in allt if not NIGHT(hour(t))]
    lines += [f"overnight 21:00-07:00  {stats(night)}", f"daytime   07:00-21:00  {stats(day)}", ""]
    for name, sel in (("21:00-06:00", lambda h: h >= 21 or h < 6), ("00:00-07:00", lambda h: h < 7),
                      ("US market hours 09:30-16:00 (as 09-16)", lambda h: 9 <= h < 16),
                      ("Asia day 20:00-04:00", lambda h: h >= 20 or h < 4), ("Europe day 03:00-11:00", lambda h: 3 <= h < 11)):
        lines.append(f"{name:40} {stats([t['net'] for t in allt if sel(hour(t))])}")
    lines += ["", "by hour of entry (Eastern):"]
    for h in range(24):
        v = [t["net"] for t in allt if hour(t) == h]
        mv = statistics.median(vol_by_hour[h]) if vol_by_hour[h] else 0
        lines.append(f"  {h:02d}:00  {stats(v)} · median 5-min volume ${mv:,.0f}")
    # night by night: the night starting on day d (21:00 d -> 07:00 d+1) against that day (07:00-21:00 d)
    by_night, by_day = defaultdict(list), defaultdict(list)
    for t in allt:
        lt = time.localtime(t["t"])
        if NIGHT(lt.tm_hour):
            key = time.strftime("%m-%d", time.localtime(t["t"] - (0 if lt.tm_hour >= 21 else 86400)))
            by_night[key].append(t["net"])
        else:
            by_day[time.strftime("%m-%d", lt)].append(t["net"])
    lines += ["", "day by day (the night starts that evening): avg % a trade, trades"]
    better = both = 0
    for d in sorted(set(by_night) | set(by_day)):
        n, dd = by_night.get(d, []), by_day.get(d, [])
        if n and dd:
            both += 1
            better += statistics.mean(n) > statistics.mean(dd)
        lines.append(f"  {d}  day {statistics.mean(dd) if dd else 0:+6.2f}% ({len(dd):3})   night "
                     f"{statistics.mean(n) if n else 0:+6.2f}% ({len(n):3})")
    lines.append(f"nights better than their day: {better} of {both}")
    for book in ("wild", "quick"):
        lines.append(f"{book:5}  night {stats([t['net'] for t in allt if t['book'] == book and NIGHT(hour(t))])}")
        lines.append(f"{'':5}  day   {stats([t['net'] for t in allt if t['book'] == book and not NIGHT(hour(t))])}")
    out = "\n".join(lines)
    print(out)
    OUT.with_suffix(".md").write_text("```\n" + out + "\n```\n")
    OUT.with_suffix(".json").write_text(json.dumps(allt))


if __name__ == "__main__":
    asyncio.run(main())
