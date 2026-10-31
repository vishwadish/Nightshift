"""CoinGecko's paid API: the same GeckoTerminal data, from https://pro-api.coingecko.com/api/v3/onchain.

The key lives outside the project: $NIGHTSHIFT_COINGECKO_KEY, else "coingecko_api_key" in
~/.config/nightshift/settings.json. It goes in a header, never in a URL, so it can't end up in a log.

The Basic plan (29 Oct) allows 300 calls a minute but only 100,000 a month, about 2.3 a minute around the clock.
So it's never the first choice: the bots ask the free API first and use the paid one only when the free one refuses
(429) or is parked after refusing, up to a daily cap each (run.coingecko_per_day). Batch jobs (the morning
hindsight report, Telegram backtests, research) use it first, up to a cap per run, because they need every answer.
  discovery fallback  ETH, BASE, BNB 300 a day each; Solana paper 200; real money 200     <= 1,300 a day
  who's buying        each flagged token's last trades (parse_breadth): Solana paper 300,
                      real money 200, ETH, BASE, BNB 100 each                                 <=   800 a day
  batch jobs          hindsight 600 a run (daily), backtests 300 a run
  => about 81,000 a month at most. And a guard: below 10% of the month's calls left, the bots stop using it.
ETH, BASE and BNB were archived on 30 Oct (tools/chains.sh is stopped), which takes 1,200 a day off those caps.
`python -m nightshift coingecko` shows the plan and this month's use.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .http import RateLimitedClient

FREE = "https://api.geckoterminal.com/api/v2"
PRO = "https://pro-api.coingecko.com/api/v3/onchain"
SETTINGS = Path("~/.config/nightshift/settings.json")
KEY_ENV = "NIGHTSHIFT_COINGECKO_KEY"


def find_key(settings: Path = SETTINGS) -> str | None:
    if os.environ.get(KEY_ENV):
        return os.environ[KEY_ENV]
    try:
        return json.loads(Path(os.path.expanduser(str(settings))).read_text()).get("coingecko_api_key") or None
    except (OSError, ValueError, AttributeError):
        return None


def pro_client(key: str | None = None) -> RateLimitedClient | None:
    key = key or find_key()
    return RateLimitedClient(250, headers={"x-cg-pro-api-key": key}) if key else None


class DailyBudget:
    """Paid calls allowed per local day."""
    def __init__(self, per_day: int):
        self.per_day, self.day, self.used = per_day, time.strftime("%Y-%m-%d"), 0

    def take(self) -> bool:
        today = time.strftime("%Y-%m-%d")
        if today != self.day:
            self.day, self.used = today, 0
        if self.used >= self.per_day:
            return False
        self.used += 1
        return True


class Gecko:
    """GeckoTerminal for batch jobs: `url` on the free API; the paid API answers it while `cap` calls last."""
    def __init__(self, cap: int, free: RateLimitedClient | None = None, key: str | None = None):
        self.free = free or RateLimitedClient(25)
        self.pro = pro_client(key) if cap > 0 else None
        self.cap, self.used = cap, 0

    async def get_json(self, url: str, retries: int = 3):
        if self.pro is not None and self.used < self.cap and url.startswith(FREE):
            self.used += 1
            return await self.pro.get_json(PRO + url[len(FREE):], retries=retries)
        return await self.free.get_json(url, retries=retries)


def parse_breadth(doc: dict | None, mint: str, now: float, window_s: float = 300.0) -> dict:
    """A pool's latest trades (GET /networks/{n}/pools/{pool}/trades: the last 300, newest first) -> who is buying.

    A DexScreener "buys in 5 min" count is transactions: one bot making 50 buys looks like 50 people. This counts
    wallets. buyers / sellers: distinct wallets in the window; top_buyer_pct: the biggest buyer's share of the buy
    volume; churn_pct: the share of buy volume from wallets that also sold in the window (bots trading with themselves
    look like volume); covered: the 300 trades reach back the whole window (on a very busy pool they may not)."""
    from datetime import datetime
    same = (lambda a, b: a == b) if not mint.startswith("0x") else (lambda a, b: a.lower() == b.lower())
    rows = []
    for d in (doc or {}).get("data") or []:
        a = d.get("attributes") or {}
        try:
            t = datetime.fromisoformat(a["block_timestamp"].replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError, AttributeError):
            continue
        rows.append((t, a))
    if not rows:
        return {}
    recent = [(t, a) for t, a in rows if now - t <= window_s]
    buy_usd: dict[str, float] = {}
    sellers: set[str] = set()
    for _, a in recent:
        who, usd = a.get("tx_from_address") or "", float(a.get("volume_in_usd") or 0)
        if same(a.get("to_token_address") or "", mint):
            buy_usd[who] = buy_usd.get(who, 0.0) + usd
        elif same(a.get("from_token_address") or "", mint):
            sellers.add(who)
    total = sum(buy_usd.values())
    return {"buyers_5m": len(buy_usd), "sellers_5m": len(sellers), "buy_usd_5m": round(total),
            "top_buyer_pct": round(max(buy_usd.values()) / total * 100, 1) if total else None,
            "churn_pct": round(sum(v for w, v in buy_usd.items() if w in sellers) / total * 100, 1) if total else None,
            "covered": min(t for t, _ in rows) <= now - window_s}


async def usage(key: str | None = None) -> dict | None:
    """The plan and this month's calls (CoinGecko's GET /key)."""
    c = pro_client(key)
    return None if c is None else await c.get_json("https://pro-api.coingecko.com/api/v3/key", retries=1)
