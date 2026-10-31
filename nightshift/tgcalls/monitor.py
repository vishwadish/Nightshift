"""The polling loop: new posts on the channel, the watch list, and lane A, which records what every first-time call did and never trades.

A Telegram failure only delays the next read. It waits longer each time and carries on, and nothing else waits for it. Everything is saved as it happens, and survives a restart.
"""
from __future__ import annotations

import asyncio
import json
import time

from ..feeds.telegram import _get
from ..movers import forward
from ..movers.monitor import evaluate_rules
from ..movers.trail import decisions, tape_rows
from .posts import malformed, parse_posts, triage
from .trades import PathLog

HORIZONS = (("1m", 60), ("5m", 300), ("15m", 900), ("30m", 1800), ("60m", 3600), ("4h", 14400), ("24h", 86400))
LATE_S = 600.0                                     # a call first seen later than this isn't scored at 1 or 5 minutes: we didn't see it in time


def empty_state() -> dict:
    return {"started_at": None, "last_id": 0, "backfilled": False, "known": {}, "calls": [], "kinds": {}, "malformed": 0, "turned_away": 0, "api": {}, "budget": {}, "warnings": []}


class TgMonitor:
    def __init__(self, cfg, store, log, tape, rules, feed, facts, pairs, quote, fetch=_get, lanes=(), clock=time.time, sleep=asyncio.sleep, jup_market=None):
        self.cfg, self.store, self.log, self.tape, self.rules, self.feed, self.facts = cfg, store, log, tape, rules, feed, facts
        self.pairs, self.quote, self.fetch, self.lanes, self.clock, self.sleep = pairs, quote, fetch, list(lanes), clock, sleep
        self.jup_market = jup_market
        self.paths = PathLog(cfg.log_path / "paths")
        self.fails, self.next_poll, self.next_price = 0, 0.0, 0.0
        for k, v in empty_state().items():
            store.data.setdefault(k, v)
        facts.api = store.data["api"]
        for c in self.active(clock()):
            feed.track([c["mint"]])

    def warn(self, now: float, text: str) -> None:
        self.store.data["warnings"] = (self.store.data["warnings"] + [[now, text]])[-200:]
        self.log.write({"e": "warning", "t": now, "text": text})

    def active(self, now: float) -> list[dict]:
        return [c for c in self.store.data["calls"] if now - c["t_detect"] < self.cfg.path_hours * 3600]

    async def _page(self, url: str) -> list[dict]:
        try:
            posts = parse_posts(await self.fetch(url))
            if not posts:
                raise ValueError("no posts on the page")   # blocked, or the page changed: never read that as "nothing new"
            self.facts.count("telegram", True)
            return posts
        except Exception:
            self.facts.count("telegram", False)
            raise

    async def backfill(self, stop: asyncio.Event | None = None) -> None:
        """First run only: older posts, read to learn which contracts were already called. None of them is ever scored. If it fails or is stopped, it starts again on the next start, and nothing is scored until it's done."""
        d, url, before, seen = self.store.data, f"https://t.me/s/{self.cfg.channel}", None, 0
        for _ in range(self.cfg.backfill_pages):
            if stop is not None and stop.is_set():
                return
            posts = await self._page(f"{url}?before={before}" if before else url)
            for p in posts:
                for a in p["cas"]:
                    d["known"].setdefault(a, {"t": p["t"], "id": p["num"], "pre_start": True})
                d["last_id"] = max(d["last_id"], p["num"])
            seen += len(posts)
            before = posts[0]["num"]
            if before <= 1:
                break
            await self.sleep(5)
        d["backfilled"], d["started_at"] = True, self.clock()
        self.log.write({"e": "backfill", "t": d["started_at"], "posts": seen, "contracts": len(d["known"]), "last_id": d["last_id"]})
        self.store.save()

    async def poll_channel(self) -> None:
        """One read of the page. A failure waits twice as long each time, up to the cap, and never reaches anything else."""
        now, c, d = self.clock(), self.cfg, self.store.data
        try:
            posts = await self._page(f"https://t.me/s/{c.channel}")
            first = min(p["num"] for p in posts)
            pages = 0
            while first > d["last_id"] + 1 and pages < 5:      # more than a page of posts since we last looked: read back to them
                await self.sleep(5)
                older = await self._page(f"https://t.me/s/{c.channel}?before={first}")
                posts, first, pages = older + posts, min(p["num"] for p in older), pages + 1
        except Exception as e:
            self.fails += 1
            wait = min(c.poll_seconds * 2 ** self.fails, c.backoff_max_seconds)
            self.next_poll = now + wait
            self.warn(now, f"couldn't read the channel ({type(e).__name__}), trying again in {wait:.0f} s")
            self.store.save()
            return
        self.fails, self.next_poll = 0, now + c.poll_seconds
        for p in sorted(posts, key=lambda x: x["num"]):
            if p["num"] > d["last_id"]:
                await self.process(p, now)
                d["last_id"] = p["num"]
        self.store.save()

    async def process(self, p: dict, now: float) -> None:
        d = self.store.data
        kind, new = triage(p, d["known"], now, self.cfg.edit_grace_seconds)
        d["kinds"][kind] = d["kinds"].get(kind, 0) + 1
        bad = malformed(p.get("text") or "")
        d["malformed"] += len(bad)
        for a in p["cas"]:
            d["known"].setdefault(a, {"t": p["t"], "id": p["num"], "kind": kind})
        self.log.write({"e": "post", "t": now, "id": p["num"], "url": p["url"], "time": p["time"], "kind": kind, "text": p["text"], "cas": p["cas"], "new": new, "reply": p.get("reply"), "edited": p.get("edited"), "forwarded": p.get("forwarded"), "malformed": bad})
        for mint in new:
            await self.on_call(mint, p, now)

    async def on_call(self, mint: str, p: dict, now: float) -> None:
        """A first-time call. It goes on the watch list, and that's all a post can do: nothing here can open a trade."""
        d, c = self.store.data, self.cfg
        t_msg = p["t"] or now
        call = {"mint": mint, "id": p["num"], "url": p["url"], "time": p["time"], "t_msg": t_msg, "t_detect": now, "delay_s": round(now - t_msg, 1), "late": now - t_msg > LATE_S, "text": p["text"], "reply": p.get("reply"),
                "edited": p.get("edited"), "forwarded": p.get("forwarded"), "category": None, "forward": forward.start(now, 0.0), "warnings": []}
        d["calls"].append(call)
        self.store.save()
        if len(self.active(now)) > c.max_watch:
            d["turned_away"] += 1
            call["warnings"].append(f"not given to the lanes: {c.max_watch} tokens already on their list")
        else:
            self.feed.track([mint])
        try:
            await self.first_look(call, now)
        except Exception as e:                     # a failed look-up must not lose the call or stop the loop
            call["warnings"].append(f"first look incomplete: {type(e).__name__}: {str(e)[:120]}")
        self.log.write({"e": "call", "t": now, **{k: v for k, v in call.items() if k != "forward"}})
        self.store.save()

    async def market_view(self, mints: list[str], now: float) -> tuple[dict, bool]:
        """DexScreener first, then Jupiter for whatever it lists no pool for. The second value says every token really was asked about: if Jupiter failed, a token
        missing here isn't a token with no market, and mustn't be recorded as one."""
        snaps = await self.pairs(mints, now)
        rest = [m for m in mints if m not in snaps]
        if not rest or self.jup_market is None:
            return snaps, True
        try:
            snaps.update(await self.jup_market(rest, now))
            self.facts.count("jupiter", True)
            return snaps, True
        except Exception:
            self.facts.count("jupiter", False)
            return snaps, False

    async def first_look(self, call: dict, now: float) -> None:
        mint = call["mint"]
        seen = self.tape.view(mint, now)
        call["nightshift_at_call"] = {**{k: seen.get(k) for k in ("seen", "first_t", "first_p", "in_watch", "tape_start_censored")}, "lead_s": round(seen["first_t"] - call["t_msg"], 1) if seen.get("first_t") else None}
        snap = (await self.market_view([mint], now))[0].get(mint)
        await self._market(call, snap, now)

    async def _market(self, call: dict, snap, now: float) -> None:
        """Runs once, the first time the token has a pool: everything read here is as it stood then, and is never read again."""
        if snap is None:
            call["category"] = call["category"] or "no_pool"
            return
        route = await self.quote(call["mint"])
        call["market"] = {"t": now, "price": snap.price, "liq": round(snap.liquidity_usd), "mcap": snap.mcap, "age_min": round(snap.age_min, 1), "pair": snap.pair, "txns_5m": snap.txns_5m, "source": "dexscreener" if snap.pair else "jupiter"}
        call["route"] = route
        cost = (route or {}).get("roundtrip_cost_pct")
        min_liq = self.rules.scanner.min_liquidity_usd
        call["category"] = ("thin_pool" if snap.liquidity_usd < min_liq else "route_unknown" if not route else "no_route" if not route.get("route")
                            else "route_too_costly" if cost is None or cost > self.cfg.max_roundtrip_loss_pct else "tradable")
        rows = await asyncio.to_thread(tape_rows, self.tape.dir, call["mint"], now - 3600, now)
        call["evaluation"] = await evaluate_rules(self.rules, self.feed, None, snap, rows, call["warnings"])
        call["facts"] = {k: v for k, v in (await self.facts.get(snap)).items() if k != "route"}
        call["decisions_at_call"] = await asyncio.to_thread(decisions, self.tape.dir, ["real_next", "router"], call["mint"], now - 7 * 86400)

    async def prices(self) -> None:
        """Every called token's price. A failed poll leaves a hole; a good poll with no pool for a token says so: those mean different things."""
        now, c = self.clock(), self.cfg
        live = self.active(now)
        for call in [x for x in live if now - x["t_detect"] >= c.watch_hours * 3600 and not x.get("unwatched")]:
            call["unwatched"] = True
            held = any(p.mint == call["mint"] for ln in self.lanes if ln.eng is not None for p in ln.eng.exec.positions.values())
            if not held:
                self.feed.watch.pop(call["mint"], None)
                self.feed.pinned.discard(call["mint"])
        if not live:
            return
        try:
            snaps, complete = await self.market_view(sorted({x["mint"] for x in live}), now)
            self.facts.count("dexscreener", True)
        except Exception as e:
            self.facts.count("dexscreener", False)
            self.warn(now, f"DexScreener: no prices this time ({type(e).__name__})")
            return
        for call in live:
            s = snaps.get(call["mint"])
            if s is None and not complete:
                continue                           # not asked, so nothing is known: a hole in our readings, not "no pool"
            self.paths.add(call["mint"], now, s.price if s else None, s.liquidity_usd if s else None)
            if s is None:
                forward.expire(call["forward"], now)
                continue
            if "market" not in call:
                try:
                    await self._market(call, s, now)
                except Exception as e:
                    call["warnings"].append(f"market look incomplete: {type(e).__name__}: {str(e)[:120]}")
            forward.update(call["forward"], now, s.price, s.liquidity_usd, self.rules.exec, c.size_usd, horizons=HORIZONS)
        self.store.save()

    async def run(self, stop: asyncio.Event) -> None:
        d = self.store.data
        while not d["backfilled"] and not stop.is_set():
            try:
                await self.backfill(stop)
            except Exception as e:
                self.warn(self.clock(), f"couldn't read the channel's history ({type(e).__name__}): nothing is scored until it's done")
                self.store.save()
                try:
                    await asyncio.wait_for(stop.wait(), self.cfg.backoff_max_seconds)
                except asyncio.TimeoutError:
                    pass
        while not stop.is_set():
            now = self.clock()
            if now >= self.next_poll:
                await self.poll_channel()
            if now >= self.next_price:
                self.next_price = now + self.cfg.price_every_s
                await self.prices()
            wait = max(min(self.next_poll, self.next_price) - self.clock(), 0.5)
            try:
                await asyncio.wait_for(stop.wait(), wait)
            except asyncio.TimeoutError:
                pass
