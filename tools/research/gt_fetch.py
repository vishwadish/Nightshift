"""GeckoTerminal 1-minute candles (and LP lock %) for the pools in logs/research/launch/universe.json.

  .venv/bin/python tools/research/gt_fetch.py [per_minute]      # cache: logs/research/launch/ohlcv/*.json

Order: the wild-rule trades first (1000 minutes from entry), then each young token's launch pool (1000 minutes from
its creation), shuffled so whatever has been fetched is a random sample. LP lock % only with --locks. GeckoTerminal's free tier allows 30 calls a minute for everyone on this machine,
and the bots' discovery uses it too, so this stays well under (default 16).
"""
import asyncio
import json
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nightshift.feeds.http import RateLimitedClient  # noqa: E402

GT = "https://api.geckoterminal.com/api/v2/networks/solana"
DIR = ROOT / "logs/research/launch"
OHLCV = DIR / "ohlcv"
RATE = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 16


def launch_pool(r, pairs):
    created = r["t"] - r["age"] * 60
    ps = pairs.get(r["mint"]) or []
    return min(ps, key=lambda p: abs(p["created"] - created)) if ps else None


async def main():
    u = json.loads((DIR / "universe.json").read_text())
    OHLCV.mkdir(parents=True, exist_ok=True)
    gt = RateLimitedClient(RATE)
    now = time.time()

    locks_f = DIR / "locks.json"
    locks = json.loads(locks_f.read_text()) if locks_f.exists() else {}
    young = [(m, launch_pool(r, u["pairs"])) for m, r in u["young"].items()]
    young = [(m, p) for m, p in young if p]
    if "--pumpgrad" in sys.argv:              # only pump.fun graduations (PumpSwap pool, LP burned)
        young = [(m, p) for m, p in young if m.endswith("pump") and p["dex"] == "pumpswap"]
    todo = [p["pair"] for _, p in young if p["pair"] not in locks] if "--locks" in sys.argv else []
    for i in range(0, len(todo), 30):
        try:
            doc = await gt.get_json(f"{GT}/pools/multi/{','.join(todo[i:i + 30])}", retries=3)
        except Exception as e:
            print("locks:", str(e)[:100], flush=True)
            continue
        for d in (doc or {}).get("data", []):
            a = d["attributes"]
            locks[a["address"]] = {"locked": a.get("locked_liquidity_percentage"),
                                   "dex": d["relationships"]["dex"]["data"]["id"], "created": a.get("pool_created_at")}
        locks_f.write_text(json.dumps(locks))
    print("locks", len(locks), flush=True)

    jobs = []
    for x in u["trades"]:
        ps = sorted(u["pairs"].get(x["mint"]) or [], key=lambda p: -(p["liq"] or 0))
        if ps:
            jobs.append((f"trade-{ps[0]['pair']}-{int(x['t_entry'])}", ps[0]["pair"], x["mint"], x["t_entry"] - 120))
    random.Random(29).shuffle(young)          # a random sample first: any prefix of the list is a fair sample
    jobs += [(f"launch-{p['pair']}", p["pair"], m, p["created"] - 60) for m, p in young]
    done = 0
    for name, pool, mint, t0 in jobs:
        f = OHLCV / f"{name}.json"
        if f.exists():
            continue
        before = int(min(t0 + 1000 * 60, now))
        try:
            doc = await gt.get_json(f"{GT}/pools/{pool}/ohlcv/minute?aggregate=1&limit=1000&before_timestamp={before}"
                                    f"&currency=usd&token={mint}", retries=3)
        except Exception as e:
            print(pool, str(e)[:100], flush=True)
            continue
        rows = sorted(((doc or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or [])
        f.write_text(json.dumps({"pool": pool, "mint": mint, "from": t0, "before": before, "rows": rows}))
        done += 1
        if done % 25 == 0:
            print(time.strftime("%H:%M:%S"), done, "of", len(jobs), flush=True)
    print("done", done, flush=True)


if __name__ == "__main__":
    asyncio.run(main())
