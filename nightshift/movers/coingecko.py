"""The paid CoinGecko API, through this experiment's own budget, cache and retries.

The key goes in a header, never in a URL or a log (feeds/coingecko.py finds it). CoinGecko's own gainers endpoint needs the Analyst
plan and this key is on Basic, so the list is built from coins/markets. Which endpoints and why (checked against the docs, 30 Oct):
  coins/markets                       price, market cap, volume, 24h and 1h change, last_updated. 250 coins a page, 1 credit
  coins/list?include_platform=true    every coin's contract addresses. 1 credit, kept for a day
  coins/{id}/tickers                  where it trades. 1 credit, kept for a week, capped per day
  key                                 the month's credits. Free
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime
from http.client import HTTPException
from pathlib import Path

from ..feeds.http import ApiError

PRO = "https://pro-api.coingecko.com/api/v3"
DAY = 86400.0


class Unavailable(Exception):
    """CoinGecko didn't answer, or this experiment may not ask: the reason is safe to log (never holds the key)."""


class Budget:
    """Credits this experiment may spend, saved with its state, so a restart can't refill the day."""

    def __init__(self, state: dict, per_day: int, tickers_per_day: int, floor_pct: float, clock=time.time):
        self.state, self.per_day, self.tickers_per_day, self.floor_pct, self.clock = state, per_day, tickers_per_day, floor_pct, clock

    def _roll(self) -> None:
        today = time.strftime("%Y-%m-%d", time.localtime(self.clock()))
        if self.state.get("day") != today:
            self.state.update(day=today, used=0, tickers=0)

    def why_not(self, ticker: bool = False) -> str | None:
        self._roll()
        if self.state.get("month_low"):
            return f"under {self.floor_pct:g}% of the month's credits left: the bots keep the rest"
        if self.state["used"] >= self.per_day:
            return f"today's {self.per_day} credits are used"
        if ticker and self.state["tickers"] >= self.tickers_per_day:
            return f"today's {self.tickers_per_day} venue look-ups are used"
        return None

    def take(self, ticker: bool = False) -> None:
        self._roll()
        self.state["used"] += 1
        self.state["tickers"] += 1 if ticker else 0

    def check_month(self, usage: dict | None) -> None:
        """GET /key. Without an answer it stays as it was: an outage shouldn't change what may be spent."""
        total, left = (usage or {}).get("monthly_call_credit"), (usage or {}).get("current_remaining_monthly_calls")
        if total and left is not None:
            self.state["month_low"] = left < total * self.floor_pct / 100
            self.state["month_left"] = left


class Cache:
    """Answers kept on disk with the time they were fetched, so a restart doesn't pay for them again."""

    def __init__(self, path: Path | None = None):
        self.path, self.items, self.dirty = Path(path) if path else None, {}, False
        if self.path and self.path.exists():
            try:
                self.items = json.loads(self.path.read_text())
            except (OSError, ValueError):
                self.items = {}                    # only money to fetch it again: nothing's lost by starting empty

    def fresh(self, key: str, ttl: float, now: float):
        hit = self.items.get(key)
        return hit[1] if hit and now - hit[0] < ttl else None

    def stale(self, key: str):
        hit = self.items.get(key)
        return hit[1] if hit else None

    def put(self, key: str, value, now: float) -> None:
        self.items[key], self.dirty = [now, value], True

    def save(self) -> None:
        if not (self.path and self.dirty):
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.items, separators=(",", ":")))
        os.replace(tmp, self.path)
        self.dirty = False


class CoinGecko:
    def __init__(self, http, budget: Budget, cache: Cache | None = None, retries: int = 3, sleep=asyncio.sleep, clock=time.time):
        self.http, self.budget, self.cache, self.retries, self.sleep, self.clock = http, budget, cache or Cache(), retries, sleep, clock
        self.notes: list[str] = []                 # answers that came from an old copy: data-quality warnings

    async def get(self, path: str, ttl: float = 0.0, ticker: bool = False):
        """One answer, or Unavailable. A cached answer costs nothing. 429, 5xx and network errors wait and retry, a refusal
        doesn't. Retries take no extra credit: CoinGecko doesn't charge for an error. An old copy is better than nothing."""
        now = self.clock()
        if ttl:
            hit = self.cache.fresh(path, ttl, now)
            if hit is not None:
                return hit
        why = self.budget.why_not(ticker)
        if why:
            return self._old_copy(path, why)
        self.budget.take(ticker)
        problem = "no answer"
        for attempt in range(self.retries + 1):
            try:
                doc = await self.http.get_json(PRO + path, retries=0)
            except ApiError as e:
                problem = f"HTTP {e.status}"
                if e.status in (401, 403):
                    problem += " (this plan can't use it)"
                if e.status != 429 and e.status < 500:
                    return self._old_copy(path, problem)
            except (OSError, TimeoutError, asyncio.TimeoutError, ValueError, HTTPException) as e:
                problem = type(e).__name__         # HTTPException: an answer cut off mid-transfer (IncompleteRead, 31 Oct)
            else:
                if doc is None:
                    return self._old_copy(path, "HTTP 404")
                if ttl:
                    self.cache.put(path, doc, self.clock())
                return doc
            if attempt < self.retries:
                await self.sleep(min(5 * 2 ** attempt, 60))
        return self._old_copy(path, problem)

    def _old_copy(self, path: str, why: str):
        old = self.cache.stale(path)
        name = path.split("?")[0]
        if old is None:
            raise Unavailable(f"{name}: {why}")
        self.notes.append(f"{name}: {why}; used an old copy")
        return old


def _num(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _when(text) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse_markets(rows) -> list[dict]:
    """coins/markets -> our fields. A row with no id or no price is left out. A missing change stays None: not ranked."""
    out = []
    for r in rows if isinstance(rows, list) else []:
        price = _num(r.get("current_price")) if isinstance(r, dict) else None
        if not price or price <= 0 or not r.get("id"):
            continue
        chg = r.get("price_change_percentage_24h_in_currency")
        out.append({"id": r["id"], "symbol": str(r.get("symbol") or "").upper(), "name": r.get("name") or r["id"], "price": price,
                    "mcap": _num(r.get("market_cap")), "rank": r.get("market_cap_rank"), "vol": _num(r.get("total_volume")),
                    "chg_24h": _num(chg if chg is not None else r.get("price_change_percentage_24h")),
                    "chg_1h": _num(r.get("price_change_percentage_1h_in_currency")), "source_t": _when(r.get("last_updated"))})
    return out


def rank_movers(coins: list[dict], top_n: int, min_volume: float) -> list[dict]:
    """The top gainers, with the filters of CoinGecko's own endpoint. Pages can overlap when ranks shift: each coin once."""
    once = {c["id"]: c for c in coins}
    ok = [c for c in once.values() if c["chg_24h"] is not None and (c["vol"] or 0) >= min_volume]
    return sorted(ok, key=lambda c: -c["chg_24h"])[:top_n]


async def fetch_pages(cg: CoinGecko, pages: int, category: str | None = None) -> list[dict]:
    """All the pages or none (Unavailable): a ranking of half a list would look like a real one."""
    coins: list[dict] = []
    for page in range(1, pages + 1):
        path = f"/coins/markets?vs_currency=usd&order=market_cap_desc&per_page=250&page={page}&price_change_percentage=1h,24h"
        coins += parse_markets(await cg.get(path + (f"&category={category}" if category else "")))
    return coins


def parse_platforms(doc) -> dict[str, dict[str, str]]:
    """coins/list?include_platform=true -> {coin: {chain: address}}, without the empty ones."""
    out = {}
    for c in doc if isinstance(doc, list) else []:
        if isinstance(c, dict) and c.get("id"):
            out[c["id"]] = {k: v for k, v in (c.get("platforms") or {}).items() if k and v}
    return out


def parse_tickers(doc) -> dict | None:
    """coins/{id}/tickers -> who trades it. The API doesn't say which markets are DEXes, but it names a DEX pair's tokens by
    contract address and an exchange's by symbol, so that's the test. Stale and anomalous tickers don't count."""
    rows = [t for t in (doc or {}).get("tickers") or [] if isinstance(t, dict) and not t.get("is_stale") and not t.get("is_anomaly")]
    dex, cex, top, best = 0.0, 0.0, None, -1.0
    for t in rows:
        usd = _num((t.get("converted_volume") or {}).get("usd")) or 0.0
        if len(str(t.get("base") or "")) >= 26 or len(str(t.get("target") or "")) >= 26:
            dex += usd
        else:
            cex += usd
        if usd > best:
            best, top = usd, (t.get("market") or {}).get("identifier")
    total = dex + cex
    if total <= 0:
        return None
    return {"dex_usd": round(dex), "cex_usd": round(cex), "cex_share_pct": round(cex / total * 100, 1), "top_market": top, "tickers": len(rows)}
