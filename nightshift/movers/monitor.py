"""The polling loop: which coins are moving, where they trade, what the bot made of them, and what happened next.

Every list poll: the Solana list (1 credit), ranked here. A new mover opens an episode, saved before anything else is asked, so a
failed look-up can't lose it. It records the coin's whole decision trail once, at detection, and from then on its forward prices come
from DexScreener (free). A failed call skips that step, says so, and the next poll carries on. Everything survives a restart.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import statistics
import time
from dataclasses import replace
from pathlib import Path

from ..agents import Logger
from ..engine import Engine
from ..feeds.http import ApiError
from ..feeds.live import DS, parse_ds_pairs
from ..models import Flag
from . import forward
from .classify import TRADABLE, classify, valid_mint
from .coingecko import DAY, Unavailable, fetch_pages, parse_platforms, parse_tickers, rank_movers
from .holders import apply_adjusted
from .lane import assert_paper_lane
from .trail import decisions, scanner_view, tape_rows

USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
JUP_QUOTE = "https://api.jup.ag/swap/v2/order"     # with no taker it's only a quote: no transaction exists to sign
SAFETY = ("lp_locked_pct", "lp_lock_days", "dev_wallet_pct", "top10_pct", "mint_revoked", "freeze_revoked", "rugcheck_score", "danger_flags",
          "risky_extensions", "insider_pct", "holders", "rugged", "launch_dev_pct", "launch_bundle_pct", "launch_sniper_pct", "safety_error")


class StoreError(Exception):
    pass


class Store:
    """All of the experiment's state, one JSON file written atomically. If it can't be read it stops rather than start again: the
    first-seen times and episodes in it can't be rebuilt."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.data: dict = {"polls": 0, "last_poll": 0.0, "last_global": 0.0, "coins": {}, "mints": {}, "episodes": [], "priority": {}, "outside": [],
                           "latest_list": [], "budget": {}, "index": {"value": 1.0, "prev": {}, "t": None}, "warnings": []}
        if self.path.exists():
            try:
                self.data.update(json.loads(self.path.read_text()))
            except (OSError, ValueError) as e:
                raise StoreError(f"{self.path} can't be read ({type(e).__name__}): fix or move it") from None

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, separators=(",", ":")))
        os.replace(tmp, self.path)


class EventLog:
    """This session's evidence, one JSON line per event, written as it happens. None = don't keep one (tests, `report`)."""

    def __init__(self, path: Path | None = None):
        self.fh = None
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.fh = open(path, "a", encoding="utf-8")

    def write(self, event: dict) -> None:
        if self.fh:
            self.fh.write(json.dumps(event, separators=(",", ":")) + "\n")
            self.fh.flush()

    def close(self) -> None:
        if self.fh:
            self.fh.close()
            self.fh = None


async def dexscreener_pairs(http, mints: list[str], now: float) -> dict:
    snaps: dict = {}
    for i in range(0, len(mints), 30):
        snaps.update(parse_ds_pairs(await http.get_json(f"{DS}/tokens/v1/solana/{','.join(mints[i:i + 30])}", retries=1), now))
    return snaps


async def jupiter_roundtrip(http, mint: str, usd: float) -> dict | None:
    """What a round trip of this size would cost at Jupiter's quotes right now, to check the cost model against. Read only: a quote
    with no taker has no transaction. {"route": False} = no route; None = it couldn't be asked."""
    if http is None:
        return None
    try:
        buy = await http.get_json(f"{JUP_QUOTE}?inputMint={USDC}&outputMint={mint}&amount={int(usd * 1e6)}", retries=0)
        if not buy or not buy.get("outAmount"):
            return {"route": False}
        sell = await http.get_json(f"{JUP_QUOTE}?inputMint={mint}&outputMint={USDC}&amount={buy['outAmount']}", retries=0)
        if not sell or not sell.get("outAmount"):
            return {"route": False, "why": "no route back"}
        return {"route": True, "roundtrip_cost_pct": round((1 - int(sell["outAmount"]) / 1e6 / usd) * 100, 3)}
    except ApiError as e:
        return {"route": False} if e.status in (400, 404) else None
    except Exception:
        return None


async def evaluate_rules(rules, feed, holders, snap, rows: list[dict], warnings: list[str]) -> dict:
    """A token through the real rules, once, as they stand now: which playbook takes it, and every check it fails, not only the first one a
    lane's log would show. It never trades: this engine is thrown away."""
    eng = Engine(copy.deepcopy(rules), feed, Logger(None))
    for r in rows:
        eng.scanner.history[snap.mint].append((r["t"], r["p"]))
    f = Flag(snap=snap, kinds=["pick"], reason="evaluation only", chip="", score=0.5, vol_pct=eng.scanner.vol_pct(snap.mint))
    book = eng._route(f) if eng.books else None
    s = await feed.enrich(snap)
    rug = book.rug if book else eng.rug
    v = rug.evaluate(s)
    no_report = not s.safety_error and s.rugcheck_score is None and s.mint_revoked is None and s.top10_pct is None
    out = {"playbook": book.name if book else None, "passed": v.passed, "first_reason": v.reason, "failed": [{"check": n, "detail": d} for n, ok, d in v.checks if not ok],
           "no_safety_data": no_report or bool(s.safety_error), "gate": eng._book_gate(book, f) if book else None, "safety": {k: getattr(s, k, None) for k in SAFETY}, "flow": s.flow,
           "lines": [list(x) for x in await eng._grade_pick(s.t, s, "check")]}
    if no_report:
        warnings.append("RugCheck has no report for it, so every safety check reads unknown and it can't pass: that's missing data, not a failed check")
    if s.holders == 0:
        warnings.append("RugCheck says 0 holders, which can't be right for a coin with a market cap: a glitch that still fails the holders check")
    if (s.insider_pct or 0) > 100:
        warnings.append(f"RugCheck's insider figure is {s.insider_pct:.0f}%: over 100%, so its networks overlap and the number can't be taken at face value")
    if s.safety_error:
        warnings.append(f"safety data missing: {s.safety_error}")
    if holders is not None:
        view = await holders.view(snap.mint)
        if view:
            out["holders"] = view
            if view["owners_checked"]:
                a = replace(s)
                apply_adjusted(a, view)
                w = rug.evaluate(a)
                out["if_holders_classified"] = {"passed": w.passed, "failed": [d for _, ok, d in w.checks if not ok]}
            else:
                warnings.append("holders' on-chain owners couldn't be read: RugCheck's labels only")
    return out


class Monitor:
    def __init__(self, cfg, store: Store, cg, log: EventLog, tape, rules, feed, holders=None, ds=None, jup=None, lanes=(), clock=time.time):
        self.cfg, self.store, self.cg, self.log, self.tape, self.rules, self.feed, self.holders = cfg, store, cg, log, tape, rules, feed, holders
        self.ds, self.jup, self.clock = ds, jup, clock
        self.lanes = list(lanes)
        for ln in self.lanes:
            assert_paper_lane(ln)

    # ---- things tests replace
    async def pairs(self, mints: list[str], now: float) -> dict:
        return await dexscreener_pairs(self.ds, mints, now)

    async def quote(self, mint: str) -> dict | None:
        return await jupiter_roundtrip(self.jup, mint, self.cfg.size_usd)

    # ----
    def warn(self, now: float, text: str) -> None:
        self.store.data["warnings"] = (self.store.data["warnings"] + [[now, text]])[-200:]
        self.log.write({"e": "warning", "t": now, "text": text})

    async def _check_month(self, now: float) -> None:
        d = self.store.data["budget"]
        if now - d.get("month_checked", 0) < 3600:
            return
        d["month_checked"] = now
        try:
            self.cg.budget.check_month(await self.cg.http.get_json("https://pro-api.coingecko.com/api/v3/key", retries=0))
        except Exception as e:
            self.warn(now, f"couldn't read the month's credits ({type(e).__name__})")

    def _update_index(self, coins: list[dict], now: float) -> None:
        """The list's own median move between polls, chained: what a random coin on it did, to judge the movers against."""
        idx = self.store.data["index"]
        moves = [c["price"] / idx["prev"][c["id"]] - 1 for c in coins if idx["prev"].get(c["id"])]
        if moves:
            idx["value"] *= 1 + statistics.median(moves)
        idx["prev"], idx["t"] = {c["id"]: c["price"] for c in coins}, now

    async def _platforms(self, now: float) -> dict | None:
        try:
            return parse_platforms(await self.cg.get("/coins/list?include_platform=true", ttl=DAY))
        except Unavailable as e:
            self.warn(now, f"no contract addresses this poll, so no new episodes: {e}")
            return None

    async def _venue(self, coin: str, now: float) -> dict | None:
        try:
            return parse_tickers(await self.cg.get(f"/coins/{coin}/tickers?order=volume_desc&page=1", ttl=7 * DAY, ticker=True))
        except Unavailable as e:
            self.log.write({"e": "venue_unknown", "t": now, "coin": coin, "why": str(e)})
            return None

    def _coin(self, m: dict, now: float) -> dict:
        rec = self.store.data["coins"].setdefault(m["id"], {"first_seen": now, "symbol": m["symbol"], "name": m["name"], "episodes": 0})
        rec["last_listed"] = now
        return rec

    def _episode(self, coin: str) -> dict | None:
        return next((e for e in reversed(self.store.data["episodes"]) if e["coin"] == coin), None)

    async def poll(self) -> None:
        """One poll of the lists. Half a list is no list: if a page fails, this poll opens nothing."""
        now, c, d = self.clock(), self.cfg, self.store.data
        d["last_poll"], d["polls"] = now, d["polls"] + 1
        await self._check_month(now)
        try:
            await asyncio.to_thread(self.tape.update)
            self.tape.save()
        except OSError as e:
            self.warn(now, f"couldn't read the bot's tapes ({type(e).__name__})")
        try:
            coins = await fetch_pages(self.cg, c.solana_pages, c.category)
        except Unavailable as e:
            self.warn(now, f"the Solana list: {e}")
            coins = None
        if coins is not None:
            self._update_index(coins, now)
            platforms = await self._platforms(now)
            if platforms is not None:
                await self._scan(coins, platforms, now)
                if now - d["last_global"] >= c.global_every_hours * 3600:
                    await self._global(platforms, now)
        for note in self.cg.notes:
            self.warn(now, note)
        self.cg.notes.clear()
        self.cg.cache.save()
        self.store.save()

    async def _scan(self, coins: list[dict], platforms: dict, now: float) -> None:
        c, listed = self.cfg, []
        movers = rank_movers(coins, c.top_n, c.min_volume_usd)
        for rank, m in enumerate(movers, 1):
            self._coin(m, now)
            plat = platforms.get(m["id"], {})
            if m["chg_24h"] >= c.min_gain_pct and plat.get("solana"):
                await self._signal(m, plat, rank, "solana", now)
            listed.append({"coin": m["id"], "sym": m["symbol"], "rank": m["rank"], "chg_24h": m["chg_24h"], "chg_1h": m["chg_1h"], "vol": m["vol"], "price": m["price"],
                           "solana": bool(plat.get("solana"))})
        self.store.data["latest_list"] = listed
        self.log.write({"e": "list", "t": now, "source": "solana", "coins": len(coins), "movers": listed})

    async def _global(self, platforms: dict, now: float) -> None:
        """The whole top 1,000, now and then: what's outside Solana, and any Solana coin the Solana list didn't have."""
        c, d = self.cfg, self.store.data
        try:
            coins = await fetch_pages(self.cg, c.global_pages)
        except Unavailable as e:
            self.warn(now, f"the global list: {e}")
            return
        d["last_global"], rows = now, []
        for rank, m in enumerate(rank_movers(coins, c.top_n, c.min_volume_usd), 1):
            self._coin(m, now)
            plat, big = platforms.get(m["id"], {}), m["chg_24h"] >= c.min_gain_pct
            venue, cat, why = None, None, None
            if plat.get("solana"):
                if big:
                    await self._signal(m, plat, rank, "global", now)
                ep = self._episode(m["id"])
                cat, why = (ep.get("category"), ep.get("why")) if ep else ("solana_below_signal", "on Solana, under the signal's gain")
            else:
                venue = await self._venue(m["id"], now) if big else None
                cat, why = classify(plat, venue, None, self.rules.scanner.min_liquidity_usd, c.cex_share_pct)
            rows.append({"coin": m["id"], "sym": m["symbol"], "chg_24h": m["chg_24h"], "vol": m["vol"], "rank": m["rank"], "chains": sorted(plat)[:6], "category": cat, "why": why,
                         "cex_share_pct": (venue or {}).get("cex_share_pct"), "top_market": (venue or {}).get("top_market"), "source_t": m["source_t"]})
        d["outside"] = (d["outside"] + [{"t": now, "coins": len(coins), "rows": rows}])[-120:]
        self.log.write({"e": "global", "t": now, "coins": len(coins), "rows": rows})

    async def _signal(self, m: dict, plat: dict, rank: int, source: str, now: float) -> None:
        """A coin on the signal. Still on it, or back within rearm_hours: the same episode. Two CoinGecko ids for one mint: one episode."""
        c, d = self.cfg, self.store.data
        rec, rearm = d["coins"][m["id"]], c.rearm_hours * 3600
        last = rec.get("last_signal")
        rec["last_signal"] = now
        if last is not None and now - last < rearm:
            ep = self._episode(m["id"])
            if ep:
                ep["peak_chg"] = max(ep.get("peak_chg", m["chg_24h"]), m["chg_24h"])
            return
        mint = plat["solana"]
        holder = d["mints"].get(mint)
        if holder and holder != m["id"] and now - d["coins"].get(holder, {}).get("last_signal", 0) < rearm:
            rec["duplicate_of"] = holder
            self.log.write({"e": "duplicate", "t": now, "coin": m["id"], "of": holder, "mint": mint})
            return
        d["mints"][mint] = m["id"]
        rec["episodes"] = rec.get("episodes", 0) + 1
        ep = {"key": f"{m['id']}#{rec['episodes']}", "coin": m["id"], "symbol": m["symbol"], "name": m["name"], "t": now, "source": source, "list_rank": rank, "rank": m["rank"],
              "source_t": m["source_t"], "first_seen": rec["first_seen"], "price": m["price"], "mcap": m["mcap"], "vol_24h": m["vol"], "chg_24h": m["chg_24h"], "chg_1h": m["chg_1h"],
              "peak_chg": m["chg_24h"], "platforms": plat, "mint": mint, "mint_ok": valid_mint(mint), "category": None, "warnings": []}
        if m["source_t"] and now - m["source_t"] > 1800:
            ep["warnings"].append(f"CoinGecko's price was {(now - m['source_t']) / 60:.0f} min old")
        d["episodes"].append(ep)
        self.store.save()
        try:
            await self._resolve(ep, now)
        except Exception as e:                     # a bug or an outage in one look-up must not stop the loop or lose the episode
            ep["warnings"].append(f"decision trail incomplete: {type(e).__name__}: {str(e)[:120]}")
        self.log.write({"e": "episode", "t": now, **{k: v for k, v in ep.items() if k != "forward"}})
        self.store.save()

    async def _resolve(self, ep: dict, now: float) -> None:
        c = self.cfg
        mint, snap, market, rows = ep["mint"], None, None, []
        ep["venue"] = await self._venue(ep["coin"], now)
        if ep["mint_ok"]:
            try:
                snap = (await self.pairs([mint], now)).get(mint)
            except Exception as e:
                ep["warnings"].append(f"DexScreener failed at detection ({type(e).__name__})")
        if snap:
            market = {"liq": round(snap.liquidity_usd), "price": snap.price, "pair": snap.pair, "age_min": round(snap.age_min, 1), "route": None}
            q = await self.quote(mint)
            if q:
                market["route"], market["quote"] = q.get("route"), q
            else:
                ep["warnings"].append("Jupiter couldn't be asked for a route")
            ep["market"] = market
            ep["forward"] = forward.start(now, c.delay_s)
        ep["category"], ep["why"] = classify(ep["platforms"], ep["venue"], market, self.rules.scanner.min_liquidity_usd, c.cex_share_pct)
        if ep["mint_ok"]:
            ep["nightshift"] = self.tape.view(mint, now)
            if ep["nightshift"].get("tape_start_censored"):
                ep["warnings"].append("first seen as the tapes began: the bot may have seen it earlier")
            rows = await asyncio.to_thread(tape_rows, self.tape.dir, mint, now - 3600, now)
            ep["scanner"] = scanner_view(rows, self.rules.scanner)
            ep["decisions"] = await asyncio.to_thread(decisions, self.tape.dir, c.compare_lanes, mint, now - 7 * DAY)
        if snap:
            ep["evaluation"] = await self.evaluate(snap, rows, ep)
        if ep["category"] == TRADABLE:
            self._prioritise(ep, now)

    async def evaluate(self, snap, rows: list[dict], ep: dict) -> dict:
        return await evaluate_rules(self.rules, self.feed, self.holders, snap, rows, ep["warnings"])
    def _prioritise(self, ep: dict, now: float) -> None:
        """Hand a coin to the paper lanes' watch list. Never to a running lane elsewhere: these are the only lanes this can reach."""
        pr = self.store.data["priority"]
        for mint in [m for m, v in pr.items() if v["until"] <= now]:
            del pr[mint]
        if len(pr) >= self.cfg.max_priority:
            ep["warnings"].append(f"not handed to the lanes: {self.cfg.max_priority} coins already on their list")
            return
        pr[ep["mint"]] = {"coin": ep["coin"], "key": ep["key"], "t": now, "until": now + DAY}
        for ln in self.lanes:
            ln.picks.add(ep["mint"], "buy", now)

    async def prices(self) -> None:
        """Forward prices for every Solana coin still being followed. Free, so this runs far more often than the lists."""
        now, c, d = self.clock(), self.cfg, self.store.data
        live = [e for e in d["episodes"] if e.get("forward") and not e["forward"]["done"]]
        if not live:
            return
        try:
            snaps = await self.pairs(sorted({e["mint"] for e in live}), now)
        except Exception as e:
            self.warn(now, f"DexScreener: no forward prices this time ({type(e).__name__})")
            snaps = {}
        for e in live:
            fw, s = e["forward"], snaps.get(e["mint"])
            if forward.expire(fw, now):
                e["warnings"].append("no price for the last hour of the 24: its pool may have gone, so it's left out of the averages and counted as vanished")
            elif s is None:
                fw["misses"] = fw.get("misses", 0) + 1
            else:
                forward.update(fw, now, s.price, s.liquidity_usd, self.rules.exec, c.size_usd, d["index"]["value"])
        if snaps:
            self.log.write({"e": "prices", "t": now, "p": {m: [s.price, round(s.liquidity_usd)] for m, s in snaps.items()}})
        self.store.save()

    async def run(self, stop: asyncio.Event) -> None:
        c, d = self.cfg, self.store.data
        while not stop.is_set():
            if self.clock() - d["last_poll"] >= c.poll_minutes * 60:    # a restart doesn't pay for an extra poll
                await self.poll()
            await self.prices()
            try:
                await asyncio.wait_for(stop.wait(), c.price_every_s)
            except asyncio.TimeoutError:
                pass
