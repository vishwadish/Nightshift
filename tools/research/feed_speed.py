"""Which market data source sees a move first: DexScreener (what the bot polls) or Jupiter's token stats?

  .venv/bin/python tools/research/feed_speed.py [minutes] [tokens]     # -> logs/research/feed_speed.md

Polls the same busy tokens from the newest tape every 5 s on both:
  DexScreener  GET /tokens/v1/solana/{30 mints}        price, 5-min volume
  Jupiter      GET /tokens/v2/search?query={mints}     price (with the block it's from), 5-min buy + sell volume
and reports how often each one's numbers change, and for each DexScreener price move of 1% or more, how many seconds
earlier Jupiter's price had already gone past the halfway point of that move (raw samples: logs/research/feed_speed.json).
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
from nightshift.chain.jupiter import find_api_key  # noqa: E402
from nightshift.feeds.http import RateLimitedClient  # noqa: E402

MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 4
N = int(sys.argv[2]) if len(sys.argv) > 2 else 40
EVERY = 5.0


def busy_tokens(n):
    """The n tokens with the most 5-min volume in the newest tape's last ten minutes."""
    tape = max((t for t in glob.glob(str(ROOT / "logs/dryrun/tape-*.jsonl")) if Path(t).stat().st_size > 0),
               key=lambda t: Path(t).stat().st_mtime)
    rows = [json.loads(line) for line in open(tape) if line.strip().endswith("}")]
    t1 = rows[-1]["t"]
    vol = defaultdict(float)
    for r in rows:
        if r["t"] > t1 - 600 and r["liq"] < 5_000_000:
            vol[r["mint"]] = max(vol[r["mint"]], r["v5"])
    return sorted(vol, key=vol.get, reverse=True)[:n]


async def main():
    mints = busy_tokens(N)
    key, _ = find_api_key()
    ds, jup = RateLimitedClient(60), RateLimitedClient(60, headers={"x-api-key": key})
    seen = {"ds": defaultdict(list), "jup": defaultdict(list)}     # mint -> [(t, price, vol5)]
    end = time.time() + MINUTES * 60
    while time.time() < end:
        t = time.time()

        async def poll_ds():
            for i in range(0, len(mints), 30):
                doc = await ds.get_json(f"https://api.dexscreener.com/tokens/v1/solana/{','.join(mints[i:i + 30])}", retries=0)
                best = {}
                for p in doc or []:
                    m = p["baseToken"]["address"]
                    if m in mints and (m not in best or (p.get("liquidity") or {}).get("usd", 0) > best[m][2]):
                        best[m] = (float(p["priceUsd"]), float((p.get("volume") or {}).get("m5") or 0),
                                   (p.get("liquidity") or {}).get("usd", 0))
                for m, (px, v, _) in best.items():
                    seen["ds"][m].append((time.time(), px, v))

        async def poll_jup():
            doc = await jup.get_json(f"https://api.jup.ag/tokens/v2/search?query={','.join(mints)}", retries=0)
            for r in doc or []:
                s5 = r.get("stats5m") or {}
                if r.get("usdPrice"):
                    seen["jup"][r["id"]].append((time.time(), float(r["usdPrice"]),
                                                 float(s5.get("buyVolume") or 0) + float(s5.get("sellVolume") or 0)))

        try:
            await asyncio.gather(poll_ds(), poll_jup())
        except Exception as e:                                            # one bad poll: carry on
            print("poll error:", str(e)[:120])
        await asyncio.sleep(max(EVERY - (time.time() - t), 0))

    def changes(rows, i):
        out = [rows[0]]
        for r in rows[1:]:
            if r[i] != out[-1][i]:
                out.append(r)
        return out

    lines = [f"{len(mints)} busy tokens, {MINUTES:g} min, both polled every {EVERY:g} s ({time.strftime('%Y-%m-%d %H:%M')})"]
    for src in ("ds", "jup"):
        for i, what in ((1, "price"), (2, "5-min volume")):
            gaps = [b[0] - a[0] for rows in seen[src].values() for a, b in zip(changes(rows, i), changes(rows, i)[1:])]
            if gaps:
                lines.append(f"  {('DexScreener' if src == 'ds' else 'Jupiter'):12} {what:13} changes every "
                             f"{statistics.median(gaps):4.0f} s (median), {len(gaps)} changes")
    leads, later = [], 0
    for m, rows in seen["ds"].items():
        jrows = seen["jup"].get(m, [])
        moves = changes(rows, 1)
        for a, b in zip(moves, moves[1:]):
            if abs(b[1] / a[1] - 1) < 0.01:
                continue
            half = (a[1] + b[1]) / 2
            up = b[1] > a[1]
            first = next((jt for jt, jp, _ in jrows if a[0] < jt and (jp >= half if up else jp <= half)), None)
            if first is None:
                continue
            if first <= b[0]:
                leads.append(b[0] - first)
            else:
                later += 1
    if leads or later:
        lines.append(f"  DexScreener price moves of 1%+: {len(leads) + later}. Jupiter showed the move first in {len(leads)}, "
                     f"by {statistics.median(leads) if leads else 0:.0f} s (median; p75 "
                     f"{sorted(leads)[len(leads) * 3 // 4] if leads else 0:.0f} s); DexScreener first in {later}")
    (ROOT / "logs/research/feed_speed.json").write_text(json.dumps({k: dict(v) for k, v in seen.items()}))
    print("\n".join(lines))
    (ROOT / "logs/research/feed_speed.md").write_text("```\n" + "\n".join(lines) + "\n```\n")


if __name__ == "__main__":
    asyncio.run(main())
