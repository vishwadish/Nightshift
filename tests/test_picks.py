"""Your picks: pasted addresses are graded on the bot's own rules, and bought only when every check passes."""
import asyncio
import json
import re
import tempfile
import time
import unittest
from pathlib import Path

from nightshift.agents import Logger
from nightshift.config import load_config
from nightshift.engine import Engine
from nightshift.models import Snapshot
from nightshift.picks import Picks, parse_address

ROOT = Path(__file__).resolve().parent.parent
PUMP = "FhkWVS7xSCUrnJwVhtv5vzxXVnnKF8J8qoYxm5LRpump"
POOL = "5FYtVFTpxNpqwsqJSeonbuZZ8D19UtoKZU63FD3n5DeY"
SAFE = dict(lp_locked_pct=100, lp_lock_days=9999, dev_wallet_pct=0, top10_pct=10, mint_revoked=True,
            freeze_revoked=True, rugcheck_score=1, insider_pct=0, holders=1000, rugged=False, dev_sold_pct_15m=0)


class TestParseAddress(unittest.TestCase):
    def test_addresses_and_links(self):
        self.assertEqual(parse_address(f"  {PUMP} "), PUMP)
        self.assertEqual(parse_address(f"https://pump.fun/coin/{PUMP}"), PUMP)
        self.assertEqual(parse_address(f"https://dexscreener.com/solana/{POOL}?maker=x"), POOL)
        self.assertIsNone(parse_address("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"))     # USDC itself
        self.assertIsNone(parse_address("z" * 44))
        self.assertIsNone(parse_address("<script>alert(1)</script>"))

    def test_saved_and_expired(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "picks.json"
            a = Picks(p)
            a.add(PUMP, "buy")
            a.add(POOL, "check", now=time.time() - 3600)                     # a 30-min check, an hour ago
            self.assertEqual(list(Picks(p).items), [PUMP])
            with self.assertRaises(ValueError):
                a.add(PUMP, "yolo")


class FakeFeed:
    def __init__(self, safety=None, pools=None):
        self.safety = {**SAFE, **(safety or {})}
        self.pools = pools or {}
        self.tracked, self.resolved = set(), []

    def track(self, mints):
        self.tracked |= set(mints)

    def untrack(self, mints):
        self.tracked -= set(mints)

    async def enrich(self, s):
        for k, v in self.safety.items():
            setattr(s, k, v)
        return s

    async def resolve_pair(self, addr):
        self.resolved.append(addr)
        return self.pools.get(addr)


def snap(mint, t, i, age=120.0):
    price = 1.0 + (0.005 if i % 2 else -0.005)          # ~6% per 10 min: inside the 2-14% band
    return Snapshot("$" + mint[:4], mint, "P", t, price, 80_000, 9_000, 20_000, 80, 40, age + t / 60)


def run(feed, picks, ticks=44, mint=PUMP, age=120.0, listed=True):
    cfg = load_config(ROOT / "config/live.toml", {"exec": {"latency_ticks": 0}, "run": {"start_balance": 100}})
    eng = Engine(cfg, feed, Logger(None))
    eng.picks = picks
    eng.start(0.0)
    for i in range(ticks):
        t = 15.0 * i
        asyncio.run(eng.step(t, [snap(mint, t, i, age)] if listed else []))
    return eng, [e for e in eng.log.events if e["e"] == "pick"]


class TestPicksInTheEngine(unittest.TestCase):
    def test_buy_once_every_check_passes(self):
        picks = Picks()
        picks.add(PUMP, "buy")
        eng, evs = run(FakeFeed(), picks)
        self.assertEqual(len(eng.exec.positions), 1)
        p = next(iter(eng.exec.positions.values()))
        self.assertTrue(p.entry_reason.startswith("your pick"))
        self.assertEqual(evs[0]["status"], "waiting")                     # volatility still being measured
        self.assertEqual(evs[-1]["status"], "bought")
        self.assertEqual(picks.items, {})                                  # one buy per pick

    def test_check_only_never_buys(self):
        picks = Picks()
        picks.add(PUMP, "check")
        eng, evs = run(FakeFeed(), picks)
        self.assertEqual(len(eng.exec.positions), 0)
        self.assertEqual(evs[-1]["status"], "safe")
        names = {n for n, state, _ in evs[-1]["checks"] if state == "ok"}
        self.assertTrue({"pool", "liquidity", "age", "mint authority", "insiders", "volatility", "no chase"} <= names)

    def test_unsafe_token_is_not_bought(self):
        picks = Picks()
        picks.add(PUMP, "buy")
        eng, evs = run(FakeFeed({"mint_revoked": False}), picks)
        self.assertEqual(len(eng.exec.positions), 0)
        self.assertEqual(evs[-1]["status"], "unsafe")
        self.assertEqual(evs[-1]["reason"], "mint authority still enabled")

    def test_young_token_waits_for_the_age_rule(self):
        picks = Picks()
        picks.add(PUMP, "buy")
        eng, evs = run(FakeFeed(), picks, age=5.0)
        self.assertEqual(len(eng.exec.positions), 0)
        self.assertEqual(evs[-1]["status"], "waiting")
        self.assertIn("min old (needs 60", evs[-1]["reason"])

    def test_prelaunch_waits_and_pool_address_resolves(self):
        picks = Picks()
        picks.add(POOL, "buy")
        feed = FakeFeed(pools={POOL: PUMP})
        eng, evs = run(feed, picks, ticks=3, listed=False)
        self.assertEqual(feed.resolved, [POOL])
        self.assertEqual(list(picks.items), [PUMP])
        self.assertIn(PUMP, feed.tracked)
        self.assertNotIn(POOL, feed.tracked)
        picks2 = Picks()
        picks2.add(PUMP, "buy")
        eng, evs = run(FakeFeed(), picks2, ticks=3, listed=False)
        self.assertEqual(evs[-1]["status"], "waiting")
        self.assertIn("no trading pool", evs[-1]["reason"])

    def test_removed_pick_is_untracked(self):
        picks = Picks()
        picks.add(PUMP, "check")
        feed = FakeFeed()
        eng, _ = run(feed, picks, ticks=2)
        self.assertIn(PUMP, feed.tracked)
        picks.remove(PUMP)
        asyncio.run(eng.step(45.0, [snap(PUMP, 45.0, 3)]))
        self.assertNotIn(PUMP, feed.tracked)


class TestPickEndpoint(unittest.TestCase):
    def test_add_remove_and_validation(self):
        from test_server import free_port, request
        from nightshift.server import serve

        async def go():
            port = free_port()
            picks, lg = Picks(), Logger(None)
            server = await serve(lg, port=port, picks=picks)
            try:
                page = (await request(port, "GET", "/"))[2]
                token = re.search(rb'name="ns-token" content="([^"]*)"', page).group(1).decode()
                self.assertIn(b'name="ns-picks" content="on"', page)
                h = {"Origin": f"http://127.0.0.1:{port}", "X-NS-Token": token, "Content-Type": "application/json"}
                post = lambda body, hh=h: request(port, "POST", "/api/pick", hh, json.dumps(body).encode())
                out = [(await post({"address": f"https://pump.fun/coin/{PUMP}", "mode": "buy"}))[0],
                       (await post({"address": "not an address", "mode": "buy"}))[0],
                       (await post({"address": PUMP, "mode": "yolo"}))[0],
                       (await post({"address": PUMP, "mode": "buy"}, {**h, "X-NS-Token": "wrong"}))[0],
                       (await post({"address": PUMP, "mode": "buy"}, {**h, "Origin": "https://evil.example"}))[0]]
                added = dict(picks.items)
                out.append((await post({"address": PUMP, "action": "remove"}))[0])
                return out, added, picks.items, [e for e in lg.events if e["e"] == "pick"]
            finally:
                server.close()
        codes, added, after, evs = asyncio.run(go())
        self.assertEqual(codes, [200, 400, 400, 403, 403, 200])
        self.assertEqual(added[PUMP]["mode"], "buy")
        self.assertEqual(after, {})
        self.assertEqual([e["status"] for e in evs], ["waiting", "removed"])


if __name__ == "__main__":
    unittest.main()


class TestFastPickWithoutVolatility(unittest.TestCase):
    def test_buys_on_the_first_clean_poll_when_volatility_isnt_required(self):
        picks = Picks()
        picks.add(PUMP, "buy")
        cfg = load_config(ROOT / "config/live.toml", {"exec": {"latency_ticks": 0}, "run": {"start_balance": 100},
                                                      "scanner": {"require_vol": False}})
        eng = Engine(cfg, FakeFeed(), Logger(None))
        eng.picks = picks
        eng.start(0.0)
        for i in range(3):
            asyncio.run(eng.step(15.0 * i, [snap(PUMP, 15.0 * i, i)]))
        enters = [e for e in eng.log.events if e["e"] == "enter"]
        self.assertEqual(len(enters), 1)
        self.assertLessEqual(enters[0]["t"], 15.0)                        # not after an 8-minute measurement
        self.assertEqual(enters[0]["stop_pct"], 15.0)                     # the fixed fallback stop
