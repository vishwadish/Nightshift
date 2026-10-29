"""Download 1-minute candles for deep, cheap-to-trade Solana tokens (for the scalping study).

  .venv/bin/python tools/research/scalp_data.py      # -> logs/research/ohlcv/<SYM>.json

GeckoTerminal's free API (~30 requests/min): each token's deepest pool, then up to 3 pages of 1000 one-minute candles
(~2 days). Round-trip cost on these, quoted by Jupiter on 28 Oct for $10-50: 0.16-0.33% (BONK 0.19, WIF 0.24, RAY 0.16).
"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nightshift.feeds.http import RateLimitedClient  # noqa: E402

GT = "https://api.geckoterminal.com/api/v2/networks/solana"
TOKENS = {"BONK": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263", "WIF": "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm",
          "POPCAT": "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr", "RAY": "4k3Dyjzvzp8eMZWUXbBCjEvwSkkk59S5iCNLY3QrkX6R",
          "PENGU": "2zMMhcVQEXDtdE6vsFS7S7D5oUodfJHE8vd1gnBouauv", "TRUMP": "6p6xgHyF7AeE6TZkSmFsko444wqoP15icUSqi2jfGiPN",
          "FARTCOIN": "9BB6NFEcjBCtnNLFko2FqVQBq8HHM13kCyYcdQbgpump", "MEW": "MEW1gQWJ3nEXg2qgERiKu7FAFj79PHvQVREQUzScPP5",
          "BOME": "ukHH6c7mMyiWCf1b9pnWe25TSpkDDt3H5pQZgZ74J82", "PYTH": "HZ1JovNiVvGrGNiiYvEozEVgZ58xaU3RKwX8eACQBCt3",
          "JTO": "jtojtomepa8beP8AuQc6eXt5FriJwfFMwQx2v2f9mCL", "SOL": "So11111111111111111111111111111111111111112"}
OUT = ROOT / "logs/research/ohlcv"


async def main():
    OUT.mkdir(parents=True, exist_ok=True)
    http = RateLimitedClient(25, none_on=(404,))
    for sym, mint in TOKENS.items():
        path = OUT / f"{sym}.json"
        if path.exists():
            continue
        pools = await http.get_json(f"{GT}/tokens/{mint}/pools?page=1", retries=3)
        best = max((p for p in (pools or {}).get("data", [])),
                   key=lambda p: float(p["attributes"].get("reserve_in_usd") or 0), default=None)
        if not best:
            print(sym, "no pool", flush=True)
            continue
        pool = best["attributes"]["address"]
        base_is_token = best["relationships"]["base_token"]["data"]["id"].endswith(mint)
        candles, before = [], None
        for _ in range(3):
            q = f"{GT}/pools/{pool}/ohlcv/minute?aggregate=1&limit=1000&currency=usd&token={'base' if base_is_token else 'quote'}"
            if before:
                q += f"&before_timestamp={before}"
            d = await http.get_json(q, retries=3)
            rows = ((d or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or []
            if not rows:
                break
            candles += rows
            before = min(r[0] for r in rows)
        candles = sorted({r[0]: r for r in candles}.values())
        path.write_text(json.dumps({"sym": sym, "mint": mint, "pool": pool, "liq": best["attributes"].get("reserve_in_usd"),
                                    "candles": candles}))
        print(sym, pool, len(candles), "candles", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
