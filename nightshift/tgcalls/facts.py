"""What the added checks read, as it stood at the moment of the decision, and the checks themselves.

  market_cap_usd, liquidity_to_market_cap_pct           DexScreener's marketCap, never fully diluted value in its place
  buyers_5m, sellers_5m, top_buyer_pct, churn_pct       the pool's last 300 trades: distinct wallets, not transactions
  flow_window_covered                                   those trades reach back the whole 5 minutes
  price_change_6h_pct, _12h_pct, _24h_pct               hourly candles closed by the decision, against the price at the decision

A missing value never passes: every check on one refuses the trade and says "missing" (the pre-registered policy).
"""
from __future__ import annotations

import time
from http.client import HTTPException

from ..feeds.coingecko import PRO, parse_breadth
from ..feeds.http import ApiError
from ..feeds.live import DS, GT, parse_jup_stats
from ..models import Snapshot
from .posts import when

WINDOWS = ((6, "price_change_6h_pct"), (12, "price_change_12h_pct"), (24, "price_change_24h_pct"))
HOUR = 3600.0


def _pos(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def best_pair(doc, mint: str) -> dict | None:
    """DexScreener's most liquid Solana pair for this token, raw."""
    rows = [p for p in (doc if isinstance(doc, list) else []) if isinstance(p, dict) and p.get("chainId") == "solana" and (p.get("baseToken") or {}).get("address") == mint]
    return max(rows, key=lambda p: _pos((p.get("liquidity") or {}).get("usd")) or 0.0, default=None)


def jupiter_snapshots(doc, now: float) -> dict:
    """Jupiter's token search -> Snapshots, for tokens DexScreener lists no pool for: usually still on a launch curve. Only lane A reads these. The trading lanes
    see DexScreener's pools, as the real bot does."""
    stats, out = parse_jup_stats(doc), {}
    for r in doc if isinstance(doc, list) else []:
        st = stats.get(r.get("id")) if isinstance(r, dict) else None
        if st:
            created = when((r.get("firstPool") or {}).get("createdAt"))
            out[r["id"]] = Snapshot("$" + str(r.get("symbol") or r["id"][:4]).upper()[:10], r["id"], "", now, st["price"], _pos(r.get("liquidity")) or 0.0, st["vol_5m"], st["vol_1h"], st["buys_5m"], st["sells_5m"],
                                    max((now - created) / 60, 0.0) if created else 0.0, fdv=st["fdv"], mcap=st["mcap"])
    return out


def depth_fields(pair: dict | None) -> dict:
    """A missing or zero market cap gives no ratio, and so does liquidity above 100% of it: a figure like that says the market cap can't be relied on."""
    p = pair or {}
    mcap, liq = _pos(p.get("marketCap")), _pos((p.get("liquidity") or {}).get("usd"))
    ratio = liq / mcap * 100 if mcap and liq else None
    return {"market_cap_usd": mcap, "liquidity_usd": liq, "liquidity_to_market_cap_pct": round(ratio, 3) if ratio is not None and ratio <= 100 else None, "fdv_usd": _pos(p.get("fdv"))}


def flow_fields(doc, mint: str, now: float) -> dict:
    f = parse_breadth(doc, mint, now) if doc else {}
    return {"buyers_5m": f.get("buyers_5m"), "sellers_5m": f.get("sellers_5m"), "buy_usd_5m": f.get("buy_usd_5m"), "top_buyer_pct": f.get("top_buyer_pct"),
            "churn_pct": f.get("churn_pct"), "flow_window_covered": bool(f.get("covered"))}


def candles(doc) -> list[tuple[float, float]]:
    """GeckoTerminal hourly OHLCV -> [(start time, close)], oldest first."""
    rows = (((doc or {}).get("data") or {}).get("attributes") or {}).get("ohlcv_list") or []
    return sorted((float(r[0]), float(r[4])) for r in rows if len(r) >= 5 and r[4])


def change_at(rows: list[tuple[float, float]], price: float, t: float, hours: float) -> float | None:
    """The change from `hours` before t to the price at t, from a candle that had closed by that earlier moment and within the 2 hours before it. So a later
    candle in the list can't touch it, and a token that didn't trade then has no price to compare with."""
    target = t - hours * HOUR
    known = [(s, c) for s, c in rows if target - 2 * HOUR <= s + HOUR <= target]
    if not known or not price or price <= 0:
        return None
    return round((price / known[-1][1] - 1) * 100, 3)


def crash_fields(rows: list[tuple[float, float]], price: float, t: float, age_min: float) -> dict:
    out = {}
    for hours, name in WINDOWS:
        out[name] = change_at(rows, price, t, hours)
        out[name + "_applies"] = age_min >= hours * 60
    return out


def route_check(f: dict, c) -> list[tuple[str, bool, str]]:
    q = f.get("route")
    if not q:
        return [("sell route", False, "missing: Jupiter couldn't be asked for a route")]
    if not q.get("route"):
        return [("sell route", False, "no route on Jupiter")]
    cost = q.get("roundtrip_cost_pct")
    if cost is None or cost > c.max_roundtrip_loss_pct:
        return [("sell route", False, f"a round trip loses {cost}% (cap {c.max_roundtrip_loss_pct:g}%)")]
    return [("sell route", True, f"a round trip costs {cost}%")]


def flow_checks(f: dict, c) -> list[tuple[str, bool, str]]:
    buyers, top, churn = f.get("buyers_5m"), f.get("top_buyer_pct"), f.get("churn_pct")
    out = []
    if c.require_covered:
        out.append(("flow covered", bool(f.get("flow_window_covered")), "the trades cover the whole 5 minutes" if f.get("flow_window_covered") else "missing: the trades don't cover the whole 5 minutes"))
    out.append(("distinct buyers", False, "missing: no trade history") if buyers is None else ("distinct buyers", buyers >= c.min_buyers_5m, f"{buyers} distinct buying wallets (needs {c.min_buyers_5m})"))
    out.append(("largest buyer", False, "missing: no buy volume to measure") if top is None else ("largest buyer", top <= c.max_top_buyer_pct, f"largest buyer {top:g}% of buy volume (max {c.max_top_buyer_pct:g}%)"))
    out.append(("churn", False, "missing: no buy volume to measure") if churn is None else ("churn", churn <= c.max_churn_pct, f"{churn:g}% of buy volume from wallets that also sold (max {c.max_churn_pct:g}%)"))
    return out


def depth_checks(f: dict, c) -> list[tuple[str, bool, str]]:
    ratio = f.get("liquidity_to_market_cap_pct")
    out = [("depth", False, "missing: no reliable market cap") if ratio is None else ("depth", ratio >= c.min_liq_to_mcap_pct, f"liquidity {ratio:g}% of market cap (needs {c.min_liq_to_mcap_pct:g}%)")]
    for hours, name, limit in ((6, "price_change_6h_pct", c.max_drop_6h_pct), (12, "price_change_12h_pct", c.max_drop_12h_pct), (24, "price_change_24h_pct", c.max_drop_24h_pct)):
        v, applies = f.get(name), f.get(name + "_applies", True)
        if not applies:
            out.append((f"{hours}h crash", True, f"younger than {hours} hours: doesn't apply"))
        elif v is None:
            out.append((f"{hours}h crash", False, f"missing: no price from {hours} hours ago"))
        else:
            out.append((f"{hours}h crash", v >= -limit, f"{v:+g}% over {hours} hours (limit -{limit:g}%)"))
    return out


class Facts:
    """Fetches the facts about a token at most once a minute, whichever lane asks, from free sources first. A failure leaves that fact missing."""

    def __init__(self, ds, gt, jup_quote, pro=None, budget=None, api=None, clock=time.time, ttl_s: float = 60.0):
        self.ds, self.gt, self.jup_quote, self.pro, self.budget, self.clock, self.ttl_s = ds, gt, jup_quote, pro, budget, clock, ttl_s
        self.api = {} if api is None else api
        self.cache: dict[str, tuple[float, dict]] = {}

    def count(self, source: str, ok: bool) -> None:
        row = self.api.setdefault(source, {"calls": 0, "failures": 0})
        row["calls"] += 1
        row["failures"] += 0 if ok else 1

    async def _call(self, source: str, http, url: str):
        try:
            doc = await http.get_json(url, retries=0)
            self.count(source, doc is not None)
            return doc
        except (ApiError, OSError, TimeoutError, ValueError, HTTPException):    # HTTPException: an answer cut off mid-transfer
            self.count(source, False)
            return None

    async def _onchain(self, path: str):
        """GeckoTerminal's free tier first; the paid API only if it refused, within its small daily cap."""
        doc = await self._call("geckoterminal", self.gt, f"{GT}/networks/solana/{path}")
        if doc is None and self.pro is not None and self.budget is not None and not self.budget.why_not():
            self.budget.take()
            doc = await self._call("coingecko-paid", self.pro, f"{PRO}/networks/solana/{path}")
        return doc

    async def get(self, s) -> dict:
        now = self.clock()
        hit = self.cache.get(s.mint)
        if hit and now - hit[0] < self.ttl_s:
            return hit[1]
        pair = best_pair(await self._call("dexscreener", self.ds, f"{DS}/tokens/v1/solana/{s.mint}"), s.mint)
        trades, hours = None, []
        if s.pair:
            trades = await self._onchain(f"pools/{s.pair}/trades")
            hours = candles(await self._onchain(f"pools/{s.pair}/ohlcv/hour?aggregate=1&limit=30&before_timestamp={int(now)}"))
        f = {"t": now, **depth_fields(pair), **flow_fields(trades, s.mint, now), **crash_fields(hours, s.price, now, s.age_min), "txns_5m": s.txns_5m, "route": await self.jup_quote(s.mint)}
        self.cache[s.mint] = (now, f)
        return f
