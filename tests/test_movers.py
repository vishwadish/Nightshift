"""The CoinGecko top-movers experiment (nightshift/movers): paper only, kept apart from every other lane. No test touches the network."""
import argparse
import ast
import asyncio
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from nightshift.agents import Logger
from nightshift.agents.rugcheck import RugChecker
from nightshift.config import load_config
from nightshift.engine import Lane, run_lanes
from nightshift.feeds.http import ApiError
from nightshift.feeds.live import parse_rugcheck
from nightshift.models import Snapshot
from nightshift.movers import classify as cl
from nightshift.movers import forward
from nightshift.movers.classify import classify, valid_mint
from nightshift.movers.coingecko import Budget, Cache, CoinGecko, Unavailable, fetch_pages, parse_markets, parse_platforms, parse_tickers, rank_movers
from nightshift.movers.config import MoversCfg, load_cfg
from nightshift.movers.holders import BRIDGES, SET_ASIDE, _encode, apply_adjusted, classify_holders, on_curve, program_address, read_accounts
from nightshift.movers.lane import HolderBook, MoversFeed, PaperOnly, Reports, SavedPaperExecutor, assert_paper, assert_paper_lane, build_lanes, paper_config
from nightshift.movers.monitor import EventLog, Monitor, Store, StoreError, jupiter_roundtrip
from nightshift.movers.report import build as build_report, hindsight
from nightshift.movers.trail import TapeIndex, decisions, scanner_view, tape_rows, why_no_flag
from nightshift.picks import Picks

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "nightshift" / "movers"
NOON = time.mktime((2026, 10, 30, 12, 0, 0, 0, 0, -1))
MINT_A = "G7vQWurMkMMm2dU3iZpXYFTHT9Biio4F4gZCrwFpKNwG"
MINT_B = "DUKEjskPBoszW4xEowcSWptekuUZpwLFv6nTt5Cmpump"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
MAGNA = "magnaSHyv8zzKJJmr8NSz5JXmtdGDTTFPEADmvNAwbj"
OFF_CURVE = program_address([b"a wallet only a program can move"], MAGNA)
WALLET = next(a for a in (_encode(hashlib.sha256(b"an ordinary wallet %d" % i).digest()) for i in range(99)) if on_curve(a))


def row(cid, chg, vol=1e6, price=1.0, rank=100, updated="2026-10-30T16:00:00.000Z"):
    return {"id": cid, "symbol": cid[:5], "name": cid.title(), "current_price": price, "market_cap": 1e7, "market_cap_rank": rank, "total_volume": vol,
            "price_change_percentage_24h": chg, "price_change_percentage_24h_in_currency": chg, "price_change_percentage_1h_in_currency": 1.5, "last_updated": updated}


class Seq(list):
    """One answer per call, in order. The last one repeats."""


class FakeHTTP:
    """Answers by the first key found in the URL. An exception is raised; a Seq goes through its answers; anything else is the answer."""

    def __init__(self, answers):
        self.answers, self.calls = answers, []
        self.headers = {}

    async def get_json(self, url, retries=0):
        self.calls.append(url)
        for key, value in self.answers.items():
            if key in url:
                a = (value.pop(0) if len(value) > 1 else value[0]) if isinstance(value, Seq) else value
                if isinstance(a, Exception):
                    raise a
                return a
        raise AssertionError(f"unexpected call: {url}")


def client(answers, d=None, per_day=100, tickers=10, floor=30, clock=lambda: NOON, state=None):
    sleeps = []

    async def sleep(s):
        sleeps.append(s)
    http = FakeHTTP(answers)
    budget = Budget({} if state is None else state, per_day, tickers, floor, clock)
    return CoinGecko(http, budget, Cache(Path(d) / "cache.json") if d else Cache(), sleep=sleep, clock=clock), http, sleeps


class TestParsing(unittest.TestCase):
    def test_markets_keeps_what_the_brief_asks_for_and_drops_bad_rows(self):
        out = parse_markets([row("birb", 30.1, price=0.2), {"id": "noprice", "current_price": None}, {"current_price": 1.0}, row("zero", 5, price=0), "junk"])
        self.assertEqual([c["id"] for c in out], ["birb"])
        c = out[0]
        self.assertEqual((c["symbol"], c["name"], c["price"], c["mcap"], c["vol"], c["chg_24h"], c["chg_1h"], c["rank"]), ("BIRB", "Birb", 0.2, 1e7, 1e6, 30.1, 1.5, 100))
        self.assertAlmostEqual(c["source_t"], 1793376000.0)
        self.assertEqual(parse_markets({"status": {"error_code": 429}}), [])                # an error body isn't a list of coins
        self.assertIsNone(parse_markets([row("x", None)])[0]["chg_24h"])

    def test_ranking_matches_coingeckos_own_filters(self):
        coins = parse_markets([row("a", 50), row("b", 80), row("c", 90, vol=49_999), row("d", None), row("e", -5), row("a", 50)])   # c: too little volume; a: twice, pages overlap
        self.assertEqual([c["id"] for c in rank_movers(coins, 30, 50_000)], ["b", "a", "e"])
        self.assertEqual([c["id"] for c in rank_movers(coins, 1, 50_000)], ["b"])

    def test_platforms_drop_empty_addresses(self):
        doc = [{"id": "a", "platforms": {"solana": MINT_A, "ethereum": ""}}, {"id": "b", "platforms": {"": ""}}, {"id": "c"}, {"bad": 1}]
        self.assertEqual(parse_platforms(doc), {"a": {"solana": MINT_A}, "b": {}, "c": {}})
        self.assertEqual(parse_platforms({"error": "x"}), {})

    def test_tickers_tell_dex_from_exchange_by_how_they_name_the_pair(self):
        doc = {"tickers": [{"base": "0X3B4DE3C7855C03BB9F50EA252CD2C9FA1125AB07", "target": "0XBB4CDB9CBD36B01BD1CBAEBF2DE08D9173BC095C", "market": {"identifier": "pancakeswap-v3-bsc"}, "converted_volume": {"usd": 80}},
                           {"base": "IDOL", "target": "USDT", "market": {"identifier": "bitget"}, "converted_volume": {"usd": 20}},
                           {"base": "IDOL", "target": "USDT", "market": {"identifier": "scam"}, "converted_volume": {"usd": 9e9}, "is_anomaly": True},
                           {"base": "IDOL", "target": "BTC", "market": {"identifier": "old"}, "converted_volume": {"usd": 9e9}, "is_stale": True}]}
        self.assertEqual(parse_tickers(doc), {"dex_usd": 80, "cex_usd": 20, "cex_share_pct": 20.0, "top_market": "pancakeswap-v3-bsc", "tickers": 2})
        self.assertIsNone(parse_tickers({"tickers": []}))
        self.assertIsNone(parse_tickers(None))


class TestRateLimitsAndRetries(unittest.TestCase):
    def test_a_429_waits_longer_each_time_then_succeeds(self):
        cg, http, sleeps = client({"/x": Seq([ApiError(429, "slow", "u"), ApiError(429, "slow", "u"), ApiError(503, "busy", "u"), {"ok": 1}])})
        self.assertEqual(asyncio.run(cg.get("/x")), {"ok": 1})
        self.assertEqual(sleeps, [5, 10, 20])
        self.assertEqual(len(http.calls), 4)
        self.assertEqual(cg.budget.state["used"], 1)                     # one credit, however many tries

    def test_it_gives_up_after_its_retries(self):
        cg, http, sleeps = client({"/x": ApiError(500, "down", "u")})
        with self.assertRaises(Unavailable) as e:
            asyncio.run(cg.get("/x"))
        self.assertEqual((len(http.calls), len(sleeps)), (4, 3))
        self.assertIn("HTTP 500", str(e.exception))

    def test_network_errors_retry_and_a_refusal_doesnt(self):
        cg, http, _ = client({"/net": Seq([OSError("gone"), {"ok": 1}]), "/plan": ApiError(401, "limited to PRO", "u"), "/none": None})
        self.assertEqual(asyncio.run(cg.get("/net")), {"ok": 1})
        with self.assertRaises(Unavailable) as e:
            asyncio.run(cg.get("/plan"))
        self.assertIn("this plan can't use it", str(e.exception))
        self.assertEqual(sum("/plan" in u for u in http.calls), 1)
        with self.assertRaises(Unavailable):
            asyncio.run(cg.get("/none"))

    def test_an_answer_cut_off_mid_transfer_is_retried_not_a_crash(self):
        import http.client                                               # it stopped the experiment on 31 Oct
        cg, http_, sleeps = client({"/x": Seq([http.client.IncompleteRead(b"x" * 10, 50), {"ok": 1}])})
        self.assertEqual(asyncio.run(cg.get("/x")), {"ok": 1})
        self.assertEqual(sleeps, [5])
        cg, _, _ = client({"/y": http.client.IncompleteRead(b"x", 5)})
        with self.assertRaises(Unavailable) as e:
            asyncio.run(cg.get("/y"))
        self.assertIn("IncompleteRead", str(e.exception))

    def test_its_rate_limit_and_key_are_set_at_the_client(self):
        with tempfile.TemporaryDirectory() as d, mock.patch("nightshift.movers.__main__.find_key", return_value="SECRETKEY"):
            from nightshift.movers.__main__ import build
            m, pairs = build(MoversCfg(state_dir=f"{d}/state", log_dir=f"{d}/logs", tape_dir=f"{d}/tape"), False)
            self.assertEqual(m.cg.http.min_interval, 2.0)                # 30 a minute, well under the plan's 300
            self.assertEqual(m.cg.http.headers["x-cg-pro-api-key"], "SECRETKEY")
            self.assertIs(m.cg.budget.state, m.store.data["budget"])     # saved with the state: a restart can't refill the day
            self.assertEqual(pairs, [])
            m.log.close()

    def test_the_key_never_appears_in_a_url_or_an_error(self):
        cg, http, _ = client({"/x": ApiError(500, "down", "https://pro-api.coingecko.com/api/v3/x?secret=1")})
        with self.assertRaises(Unavailable) as e:
            asyncio.run(cg.get("/x?vs_currency=usd"))
        self.assertNotIn("secret", str(e.exception))
        self.assertTrue(all("key" not in u.lower() for u in http.calls))

    def test_the_budget_stops_it_and_a_new_day_refills_it(self):
        now = [NOON]
        cg, http, _ = client({"/x": {"ok": 1}}, per_day=2, clock=lambda: now[0])
        asyncio.run(cg.get("/x"))
        asyncio.run(cg.get("/x"))
        with self.assertRaises(Unavailable) as e:
            asyncio.run(cg.get("/x"))
        self.assertIn("today's 2 credits", str(e.exception))
        self.assertEqual(len(http.calls), 2)
        now[0] += 86400
        asyncio.run(cg.get("/x"))
        self.assertEqual(len(http.calls), 3)

    def test_venue_lookups_have_their_own_cap(self):
        cg, http, _ = client({"/t": {"tickers": []}}, tickers=1)
        asyncio.run(cg.get("/t", ticker=True))
        with self.assertRaises(Unavailable):
            asyncio.run(cg.get("/t2/t", ticker=True))
        asyncio.run(cg.get("/t3/t"))                                     # other calls still go through
        self.assertEqual(len(http.calls), 2)

    def test_it_gives_way_before_the_bots_when_the_month_runs_low(self):
        cg, http, _ = client({"/x": {"ok": 1}}, floor=30)
        cg.budget.check_month({"monthly_call_credit": 100_000, "current_remaining_monthly_calls": 29_999})
        with self.assertRaises(Unavailable) as e:
            asyncio.run(cg.get("/x"))
        self.assertIn("the bots keep the rest", str(e.exception))
        self.assertEqual(http.calls, [])
        cg.budget.check_month(None)                                      # no answer: stays as it was
        self.assertTrue(cg.budget.state["month_low"])
        cg.budget.check_month({"monthly_call_credit": 100_000, "current_remaining_monthly_calls": 50_000})
        self.assertEqual(asyncio.run(cg.get("/x")), {"ok": 1})


class TestCache(unittest.TestCase):
    def test_a_fresh_answer_costs_nothing(self):
        now = [NOON]
        cg, http, _ = client({"/x": Seq([{"n": 1}, {"n": 2}])}, clock=lambda: now[0])
        self.assertEqual(asyncio.run(cg.get("/x", ttl=100)), {"n": 1})
        self.assertEqual(asyncio.run(cg.get("/x", ttl=100)), {"n": 1})
        self.assertEqual((len(http.calls), cg.budget.state["used"]), (1, 1))
        now[0] += 101
        self.assertEqual(asyncio.run(cg.get("/x", ttl=100)), {"n": 2})
        self.assertEqual(cg.budget.state["used"], 2)

    def test_an_old_copy_beats_nothing_and_says_so(self):
        now = [NOON]
        cg, http, _ = client({"/x": Seq([{"n": 1}, ApiError(500, "down", "u")])}, clock=lambda: now[0])
        asyncio.run(cg.get("/x", ttl=100))
        now[0] += 101
        self.assertEqual(asyncio.run(cg.get("/x", ttl=100)), {"n": 1})
        self.assertIn("used an old copy", cg.notes[0])

    def test_the_cache_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            cg, http, _ = client({"/x": {"n": 1}}, d=d)
            asyncio.run(cg.get("/x", ttl=100))
            cg.cache.save()
            cg2, http2, _ = client({"/x": {"n": 2}}, d=d)
            self.assertEqual(asyncio.run(cg2.get("/x", ttl=100)), {"n": 1})
            self.assertEqual(http2.calls, [])

    def test_a_damaged_cache_only_costs_a_fresh_fetch(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "cache.json").write_text("{not json")
            cg, http, _ = client({"/x": {"n": 2}}, d=d)
            self.assertEqual(asyncio.run(cg.get("/x", ttl=100)), {"n": 2})


class TestClassify(unittest.TestCase):
    def go(self, platforms=None, venue=None, market=None):
        return classify(platforms, venue, market, 30_000, 80)[0]

    def test_every_category(self):
        good = {"liq": 500_000, "route": True}
        self.assertEqual(self.go({"solana": MINT_A}, None, good), cl.TRADABLE)
        self.assertEqual(self.go({"solana": MINT_A, "ethereum": "0xabc"}, None, good), cl.TRADABLE)     # on Solana too: tradable there
        self.assertEqual(self.go({"solana": MINT_A}, {"cex_share_pct": 99, "top_market": "binance"}, good), cl.TRADABLE)   # a real Solana market, whatever else trades it
        self.assertEqual(self.go({"solana": MINT_A}), cl.NOT_EXECUTABLE)                                # no pool
        self.assertEqual(self.go({"solana": MINT_A}, None, {"liq": 29_000, "route": True}), cl.NOT_EXECUTABLE)
        self.assertEqual(self.go({"solana": MINT_A}, None, {"liq": 500_000, "route": False}), cl.NOT_EXECUTABLE)
        self.assertEqual(self.go({"solana": USDC}, None, good), cl.NOT_EXECUTABLE)                      # what the bot trades from
        self.assertEqual(self.go({"ethereum": "0xabc"}, {"cex_share_pct": 95, "top_market": "upbit"}), cl.CEX)
        self.assertEqual(self.go({}, {"cex_share_pct": 95, "top_market": "upbit"}), cl.CEX)             # a coin on its own chain
        self.assertEqual(self.go({"sui": "0xabc"}, {"cex_share_pct": 10}), cl.UNSUPPORTED)
        self.assertEqual(self.go({"sui": "0xabc"}), cl.UNSUPPORTED)
        self.assertEqual(self.go({}, {"cex_share_pct": 10, "top_market": "x"}), cl.UNSUPPORTED)
        self.assertEqual(self.go({}), cl.UNRESOLVED)
        self.assertEqual(self.go(None), cl.UNRESOLVED)
        self.assertEqual(self.go({"solana": "not-a-mint"}), cl.UNRESOLVED)

    def test_the_archived_chains_arent_supported_any_more(self):
        for chain in ("ethereum", "base", "binance-smart-chain"):
            cat, why = classify({chain: "0xabc"}, {"cex_share_pct": 10}, None, 30_000, 80)
            self.assertEqual(cat, cl.UNSUPPORTED)
            self.assertIn("archived", why)

    def test_it_says_why(self):
        self.assertIn("$29k", classify({"solana": MINT_A}, None, {"liq": 29_000}, 30_000, 80)[1])
        self.assertIn("95%", classify({"sui": "x"}, {"cex_share_pct": 95, "top_market": "upbit"}, None, 30_000, 80)[1])


class TestMintValidation(unittest.TestCase):
    def test_real_mints_pass(self):
        for m in (MINT_A, MINT_B, USDC):
            self.assertTrue(valid_mint(m), m)

    def test_everything_else_fails(self):
        for bad in ("0x3b4de3c7855c03bb9f50ea252cd2c9fa1125ab07", "", None, 123, "short", MINT_A[:20], MINT_A + "1", MINT_A[:-1] + "0", "l" * 44, "O" * 32):
            self.assertFalse(valid_mint(bad), repr(bad))

    def test_well_formed_isnt_the_same_as_real(self):
        self.assertTrue(valid_mint(MINT_A[:-1]))                         # base58 has no checksum: a market look-up is what proves it exists


CLEAN = {"mint_revoked": True, "freeze_revoked": True, "lp_locked_pct": 100.0, "lp_lock_days": 9999.0, "dev_wallet_pct": 1.0, "top10_pct": 20.0, "rugcheck_score": 10.0, "danger_flags": [], "risky_extensions": [],
         "insider_pct": 1.0, "holders": 5000, "rugged": False, "na_checks": ["dev selling", "launch bundles", "creator's launch buy", "launch snipers"]}


class StubFeed:
    def __init__(self, fields):
        self.fields = fields

    async def enrich(self, s):
        for k, v in self.fields.items():
            setattr(s, k, v)
        return s


def snap(mint, t, price=1.0, liq=500_000):
    return Snapshot("$X", mint, "PAIR", t, price, liq, 5000, 20_000, 60, 20, 5000)


class Harness:
    """A real Monitor, CoinGecko client, store and tape index around a fake network and a moved clock."""

    def __init__(self, d, cfg_over=None, fields=CLEAN, lanes=(), answers=None):
        self.d, self.now = Path(d), NOON
        self.cfg = MoversCfg(state_dir=f"{d}/state", log_dir=f"{d}/logs", tape_dir=f"{d}/tape", global_every_hours=1e9, **(cfg_over or {}))
        (self.d / "tape").mkdir(exist_ok=True)
        self.rows = [row("birb", 30.0)]
        self.platforms = [{"id": "birb", "platforms": {"solana": MINT_A}}, {"id": "other", "platforms": {"sui": "0xabc"}}, {"id": "twin", "platforms": {"solana": MINT_A}}, {"id": "b", "platforms": {"solana": MINT_B}}]
        self.prices = {MINT_A: (1.0, 500_000)}
        self.fields, self.lanes = fields, lanes
        self.answers = answers
        self.build()

    def build(self):
        self.store = Store(self.cfg.state_path / "movers.json")
        budget = Budget(self.store.data["budget"], self.cfg.credits_per_day, self.cfg.tickers_per_day, self.cfg.monthly_floor_pct, clock=lambda: self.now)
        self.http = FakeHTTP(self.answers if self.answers is not None else {"/key": {"monthly_call_credit": 100000, "current_remaining_monthly_calls": 90000}, "/coins/markets": lambda: None, "/coins/list": None, "tickers": {"tickers": []}})
        harness = self

        class H(FakeHTTP):
            async def get_json(s, url, retries=0):
                if harness.answers is None:
                    if "/coins/markets" in url:
                        s.calls.append(url)
                        return harness.rows
                    if "/coins/list" in url:
                        s.calls.append(url)
                        return harness.platforms
                return await FakeHTTP.get_json(s, url, retries)
        self.http = H(self.http.answers)

        async def nosleep(_):
            return None
        cg = CoinGecko(self.http, budget, Cache(self.cfg.state_path / "cache.json"), sleep=nosleep, clock=lambda: self.now)

        class M(Monitor):
            async def pairs(s, mints, now):
                return {m: snap(m, now, *harness.prices[m]) for m in mints if m in harness.prices}

            async def quote(s, mint):
                return {"route": True, "roundtrip_cost_pct": 1.2}
        self.rules = paper_config(f"{self.cfg.state_path}-signal")
        self.log = EventLog(self.d / "logs" / "monitor.jsonl")
        self.m = M(self.cfg, self.store, cg, self.log, TapeIndex(self.cfg.tape_path, self.cfg.state_path / "tape-index.json"), self.rules, StubFeed(self.fields), lanes=self.lanes, clock=lambda: self.now)

    def poll(self, minutes=15):
        asyncio.run(self.m.poll())
        self.now += minutes * 60

    def events(self):
        return [json.loads(x) for x in (self.d / "logs" / "monitor.jsonl").read_text().splitlines()]

    def close(self):
        self.log.close()


class WithHarness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.d = self._tmp.name

    def harness(self, **k):
        h = Harness(self.d, **k)
        self.addCleanup(h.close)
        return h


class TestEpisodes(WithHarness):
    def test_a_mover_opens_an_episode_with_every_field_asked_for(self):
        h = self.harness()
        h.poll()
        ep = h.store.data["episodes"][0]
        self.assertEqual((ep["coin"], ep["name"], ep["symbol"], ep["price"], ep["mcap"], ep["vol_24h"], ep["chg_24h"]), ("birb", "Birb", "BIRB", 1.0, 1e7, 1e6, 30.0))
        self.assertEqual(ep["platforms"], {"solana": MINT_A})
        self.assertEqual((ep["first_seen"], ep["t"]), (NOON, NOON))
        self.assertAlmostEqual(ep["source_t"], 1793376000.0)
        self.assertEqual((ep["mint"], ep["mint_ok"], ep["category"]), (MINT_A, True, cl.TRADABLE))

    def test_what_isnt_a_mover_opens_nothing(self):
        h = self.harness()
        h.rows = [row("birb", 19.9), row("b", 50, vol=10), row("other", 90)]    # under the gain, too little volume, not on Solana
        h.poll()
        self.assertEqual(h.store.data["episodes"], [])
        self.assertEqual(len(h.store.data["latest_list"]), 2)            # still on the list, still recorded

    def test_the_same_coin_on_the_next_poll_is_the_same_episode(self):
        h = self.harness()
        h.poll()
        h.rows = [row("birb", 45.0)]
        h.poll()
        self.assertEqual(len(h.store.data["episodes"]), 1)
        self.assertEqual((h.store.data["episodes"][0]["chg_24h"], h.store.data["episodes"][0]["peak_chg"]), (30.0, 45.0))

    def test_back_within_a_day_is_the_same_episode_and_after_a_day_a_new_one(self):
        h = self.harness()
        h.poll()
        h.rows = []
        h.poll()
        h.now += 23 * 3600
        h.rows = [row("birb", 30.0)]
        h.poll()
        self.assertEqual([e["key"] for e in h.store.data["episodes"]], ["birb#1"])
        h.rows = []
        h.now += 24 * 3600
        h.rows = [row("birb", 30.0)]
        h.poll()
        self.assertEqual([e["key"] for e in h.store.data["episodes"]], ["birb#1", "birb#2"])

    def test_two_coingecko_ids_for_one_mint_are_one_episode(self):
        h = self.harness()
        h.rows = [row("birb", 40.0), row("twin", 30.0)]
        h.poll()
        self.assertEqual([e["coin"] for e in h.store.data["episodes"]], ["birb"])
        self.assertEqual(h.store.data["coins"]["twin"]["duplicate_of"], "birb")
        self.assertTrue(any(e["e"] == "duplicate" and e["of"] == "birb" for e in h.events()))

    def test_only_tradable_coins_go_to_the_lanes_list(self):
        h = self.harness()
        h.prices = {}                                                    # no pool
        h.poll()
        self.assertEqual(h.store.data["episodes"][0]["category"], cl.NOT_EXECUTABLE)
        self.assertEqual(h.store.data["priority"], {})
        h2 = Harness(tempfile.mkdtemp(dir=self.d))
        self.addCleanup(h2.close)
        h2.poll()
        self.assertIn(MINT_A, h2.store.data["priority"])

    def test_the_lanes_list_has_a_limit(self):
        h = self.harness(cfg_over={"max_priority": 1})
        h.rows = [row("birb", 40.0), row("b", 30.0)]
        h.prices = {MINT_A: (1.0, 500_000), MINT_B: (1.0, 500_000)}
        h.poll()
        self.assertEqual(list(h.store.data["priority"]), [MINT_A])
        self.assertIn("not handed to the lanes", h.store.data["episodes"][1]["warnings"][0])


class TestRestart(WithHarness):
    def test_everything_survives_a_restart(self):
        h = self.harness()
        h.poll()
        asyncio.run(h.m.prices())
        h.now += 120
        asyncio.run(h.m.prices())
        used = h.store.data["budget"]["used"]
        h.close()
        h2 = self.harness()
        h2.now = h.now
        d = h2.store.data
        self.assertEqual((len(d["episodes"]), d["coins"]["birb"]["first_seen"], d["budget"]["used"], d["polls"]), (1, NOON, used, 1))
        self.assertIsNotNone(d["episodes"][0]["forward"]["entry_t"])
        h2.rows = [row("birb", 33.0)]
        h2.poll()
        self.assertEqual(len(h2.store.data["episodes"]), 1)              # not a new one
        self.assertEqual(h2.store.data["budget"]["used"], used + 1)      # the day's spending carried on; the platforms list came from the cache

    def test_a_restart_doesnt_pay_for_an_extra_poll(self):
        h = self.harness(cfg_over={"price_every_s": 0.01})
        h.poll(minutes=1)
        calls = len(h.http.calls)

        async def go():
            stop = asyncio.Event()
            task = asyncio.ensure_future(h.m.run(stop))
            await asyncio.sleep(0.05)
            stop.set()
            await task
        asyncio.run(go())
        self.assertEqual(len(h.http.calls), calls)

    def test_a_forward_clock_carries_on_through_a_restart(self):
        h = self.harness()
        h.poll(minutes=2)
        asyncio.run(h.m.prices())
        entry = h.store.data["episodes"][0]["forward"]["entry_t"]
        h.close()
        h2 = self.harness()
        h2.now = entry + 301
        h2.prices = {MINT_A: (1.1, 500_000)}
        asyncio.run(h2.m.prices())
        fw = h2.store.data["episodes"][0]["forward"]
        self.assertEqual(fw["entry_t"], entry)
        self.assertAlmostEqual(fw["marks"]["5m"]["gross_pct"], 10.0)

    def test_a_damaged_state_file_stops_it_rather_than_start_again(self):
        path = Path(self.d) / "movers.json"
        path.write_text("{broken")
        with self.assertRaises(StoreError):
            Store(path)
        self.assertEqual(path.read_text(), "{broken")                    # left there to be looked at

    def test_only_one_copy_can_run(self):
        from nightshift.movers.__main__ import lock
        cfg = MoversCfg(state_dir=f"{self.d}/state")
        first = lock(cfg)
        self.addCleanup(first.close)
        with self.assertRaises(SystemExit):
            lock(cfg)

    def test_the_tape_index_resumes_where_it_stopped(self):
        tape = Path(self.d) / "tape"
        tape.mkdir()
        f = tape / "tape-20261030-090000.jsonl"
        f.write_text(json.dumps({"t": 1.0, "mint": "M", "p": 2.0}) + "\n" + '{"t": 2.0, "mi')       # the last line is still being written
        idx = TapeIndex(tape, Path(self.d) / "i.json")
        self.assertEqual(idx.update(), 1)
        idx.save()
        again = TapeIndex(tape, Path(self.d) / "i.json")
        self.assertEqual(again.update(), 0)                              # nothing read twice
        with open(f, "a") as fh:
            fh.write('nt": "M", "p": 3.0}\n')
        self.assertEqual(again.update(), 1)
        self.assertEqual((again.first["M"]["p"], again.last["M"]), (2.0, 2.0))


class TestApiFailures(WithHarness):
    def failing(self, **answers):
        base = {"/key": {"monthly_call_credit": 100000, "current_remaining_monthly_calls": 90000}, "/coins/list": [{"id": "birb", "platforms": {"solana": MINT_A}}], "tickers": {"tickers": []}}
        return self.harness(answers={**answers, **{k: v for k, v in base.items() if k not in answers}})

    def test_a_failed_list_skips_the_poll_and_keeps_everything(self):
        h = self.failing(**{"/coins/markets": ApiError(500, "down", "u")})
        h.poll()
        self.assertEqual(h.store.data["episodes"], [])
        self.assertEqual(h.store.data["polls"], 1)
        self.assertIn("the Solana list", h.store.data["warnings"][0][1])
        self.assertTrue((h.cfg.state_path / "movers.json").exists())

    def test_half_a_list_is_no_list(self):
        h = self.failing(**{"page=1": [row("birb", 90.0)], "page=2": ApiError(500, "down", "u")})
        h.cfg.solana_pages = 2
        h.poll()
        self.assertEqual(h.store.data["episodes"], [])
        self.assertEqual(h.store.data["latest_list"], [])

    def test_fetch_pages_asks_for_each_page_and_the_category(self):
        cg, http, _ = client({"/coins/markets": [row("a", 1)]})
        asyncio.run(fetch_pages(cg, 2, "solana-ecosystem"))
        self.assertEqual(len(http.calls), 2)
        self.assertIn("page=2", http.calls[1])
        self.assertIn("category=solana-ecosystem", http.calls[0])

    def test_no_contract_list_means_no_new_episodes_not_wrong_ones(self):
        h = self.failing(**{"/coins/markets": [row("birb", 40.0)], "/coins/list": ApiError(500, "down", "u")})
        h.poll()
        self.assertEqual(h.store.data["episodes"], [])
        self.assertIn("no contract addresses", h.store.data["warnings"][0][1])

    def test_a_refused_venue_lookup_leaves_the_episode_standing(self):
        h = self.failing(**{"/coins/markets": [row("birb", 40.0)], "tickers": ApiError(401, "limited", "u")})
        h.poll()
        ep = h.store.data["episodes"][0]
        self.assertIsNone(ep["venue"])
        self.assertEqual(ep["category"], cl.TRADABLE)

    def test_a_bug_in_a_lookup_cant_lose_the_episode(self):
        h = self.harness()

        async def boom(*a):
            raise RuntimeError("look-up failed")
        h.m.quote = boom
        h.poll()
        self.assertEqual(len(h.store.data["episodes"]), 1)
        self.assertIn("decision trail incomplete", h.store.data["episodes"][0]["warnings"][0])

    def test_dexscreener_down_counts_as_missing_not_a_crash(self):
        h = self.harness()
        h.poll(minutes=2)

        async def down(*a):
            raise OSError("gone")
        h.m.pairs = down
        asyncio.run(h.m.prices())
        self.assertIn("DexScreener", h.store.data["warnings"][-1][1])
        self.assertIsNone(h.store.data["episodes"][0]["forward"]["entry_t"])

    def test_a_pool_that_vanishes_is_counted_apart(self):
        h = self.harness()
        h.poll(minutes=2)
        asyncio.run(h.m.prices())
        h.prices = {}
        h.now += 26 * 3600
        asyncio.run(h.m.prices())
        fw = h.store.data["episodes"][0]["forward"]
        self.assertTrue(fw["done"] and fw["vanished"])
        self.assertEqual(forward.summarize(h.store.data["episodes"], "1h")["vanished"], 1)

    def test_jupiter_answers(self):
        async def run(answers):
            return await jupiter_roundtrip(FakeHTTP(answers), MINT_A, 3.0)
        got = asyncio.run(run({f"outputMint={MINT_A}": {"outAmount": "500"}, f"outputMint={USDC}": {"outAmount": "2910000"}}))
        self.assertEqual(got, {"route": True, "roundtrip_cost_pct": 3.0})
        self.assertEqual(asyncio.run(run({"order": ApiError(400, "no route", "u")})), {"route": False})
        self.assertEqual(asyncio.run(run({"order": None})), {"route": False})
        self.assertIsNone(asyncio.run(run({"order": ApiError(500, "down", "u")})))
        self.assertIsNone(asyncio.run(jupiter_roundtrip(None, MINT_A, 3.0)))


class TestForward(unittest.TestCase):
    ec = load_config(ROOT / "config" / "live.toml").exec

    def path(self, *points, liq=1_000_000.0):
        fw = forward.start(1000.0, 60.0)
        for t, p in points:
            forward.update(fw, t, p, liq, self.ec, 3.0)
        return fw

    def test_entry_waits_out_the_execution_delay(self):
        fw = self.path((1030, 2.0), (1059, 3.0), (1060, 4.0))
        self.assertEqual((fw["entry_t"], fw["entry_p"]), (1060, 4.0))    # never the prices during the delay

    def test_returns_at_each_horizon(self):
        fw = self.path((1060, 100.0), (1360, 110.0), (1960, 90.0), (2860, 120.0), (4660, 80.0), (15460, 150.0), (87460, 200.0))
        got = {k: fw["marks"][k]["gross_pct"] for k, _ in forward.HORIZONS}
        self.assertEqual(got, {"5m": 10.0, "15m": -10.0, "30m": 20.0, "1h": -20.0, "4h": 50.0, "24h": 100.0})
        self.assertTrue(fw["done"])

    def test_best_and_worst_are_up_to_each_horizon_only(self):
        fw = self.path((1060, 100.0), (1100, 130.0), (1200, 70.0), (1360, 105.0), (1500, 500.0), (1960, 100.0))
        m5, m15 = fw["marks"]["5m"], fw["marks"]["15m"]
        self.assertEqual((m5["mfe_pct"], m5["mae_pct"]), (30.0, -30.0))
        self.assertEqual((m15["mfe_pct"], m15["mae_pct"]), (400.0, -30.0))

    def test_net_is_a_round_trip_through_the_paper_fill_model(self):
        from nightshift import amm
        from nightshift.agents.executor import dex_fee
        fw = self.path((1060, 100.0), (1360, 110.0), liq=100_000.0)
        fee = dex_fee(self.ec, 100_000.0)
        self.assertEqual(fee, 1.1)                                       # a small pool's fee tier
        buy = amm.buy(3.0, 100.0, 100_000.0, fee, self.ec.network_fee_usd)
        sell = amm.sell(buy.qty, 110.0, 100_000.0, fee, self.ec.network_fee_usd)
        want = (sell.usd / 3.0 - 1) * 100
        self.assertAlmostEqual(fw["marks"]["5m"]["net_pct"], want, places=3)
        self.assertLess(fw["marks"]["5m"]["net_pct"], 10.0 - 2 * fee)    # fees, impact, and $0.06 of network fee on $3

    def test_a_flat_price_loses_the_costs(self):
        fw = self.path((1060, 100.0), (1360, 100.0), liq=100_000.0)
        self.assertLess(fw["marks"]["5m"]["net_pct"], -4.0)

    def test_a_late_mark_says_so_and_isnt_averaged(self):
        fw = self.path((1060, 100.0), (2000, 110.0))                     # down for 15 minutes: the 5m mark is 640 s late
        self.assertTrue(fw["marks"]["5m"]["stale"])
        self.assertFalse(fw["marks"]["15m"]["stale"])
        self.assertEqual(fw["max_gap_s"], 940)
        s = forward.summarize([{"forward": fw}], "5m")
        self.assertEqual((s["n"], s["stale"]), (0, 1))

    def test_excess_is_against_the_list_over_the_same_window(self):
        fw = forward.start(1000.0, 60.0)
        forward.update(fw, 1060, 100.0, 1e6, self.ec, 3.0, index=1.00)
        forward.update(fw, 1360, 110.0, 1e6, self.ec, 3.0, index=1.00)
        self.assertIsNone(fw["marks"]["5m"]["excess_pct"])               # the list hadn't been polled again: unknown, not zero
        forward.update(fw, 1960, 110.0, 1e6, self.ec, 3.0, index=1.04)
        self.assertAlmostEqual(fw["marks"]["15m"]["excess_pct"], 6.0, places=3)

    def test_a_bad_price_is_ignored(self):
        fw = self.path((1060, 100.0), (1100, 0.0), (1101, -1.0))
        self.assertEqual(fw["points"], 1)

    def test_the_four_gains_are_kept_apart(self):
        fw = self.path((1060, 1.3), (1360, 1.56), (1960, 1.43))
        ep = {"t": 1000.0, "price": 1.25, "chg_24h": 25.0, "peak_chg": 70.0, "forward": fw, "nightshift": {"first_t": 1000.0 - 7200, "first_p": 1.1}}
        b = forward.breakdown(ep)
        self.assertEqual((b["shown_24h_pct"], b["at_detection_pct"]), (70.0, 25.0))
        self.assertEqual(b["remaining_best_pct"], 20.0)                  # 1.30 -> 1.56
        self.assertEqual((b["remaining_end_pct"], b["measured_to"]), (10.0, "15m"))
        self.assertLess(b["after_costs_pct"], b["remaining_end_pct"])
        self.assertEqual(b["nightshift_lead_h"], 2.0)
        self.assertAlmostEqual(b["gone_when_nightshift_saw_it_pct"], 10.0)   # 24h ago: 1.00. The bot first saw it at 1.10

    def test_a_coin_first_seen_before_the_move_had_nothing_gone(self):
        ep = {"t": 200000.0, "price": 1.25, "chg_24h": 25.0, "nightshift": {"first_t": 1000.0, "first_p": 0.9}}
        self.assertIsNone(forward.breakdown(ep)["gone_when_nightshift_saw_it_pct"])

    def test_averages(self):
        eps = [{"forward": self.path((1060, 100.0), (1360, p))} for p in (120.0, 110.0, 90.0)]
        s = forward.summarize(eps, "5m")
        self.assertEqual((s["n"], s["mean_gross"], s["hit_pct"]), (3, 6.67, 67))
        self.assertIsNotNone(s["ci95"])
        self.assertEqual(forward.summarize([], "5m")["n"], 0)


class TestDecisionTrail(WithHarness):
    def tape(self, rows):
        with open(Path(self.d) / "tape" / "tape-20261030-090000.jsonl", "a") as fh:
            for r in rows:
                fh.write(json.dumps(r) + "\n")

    def test_the_whole_trail_is_recorded_and_logged(self):
        fails = {**CLEAN, "top10_pct": 89.0, "insider_pct": 106.0, "rugcheck_score": 54.0, "danger_flags": ["Top 10 holders high ownership"]}
        h = self.harness(fields=fails)
        first = NOON - 3 * 3600
        self.tape([{"t": first, "mint": MINT_A, "sym": "$BIRB", "p": 0.8, "liq": 700000, "v5": 100, "v1h": 12000, "b": 5, "s": 5, "age": 9000}]
                  + [{"t": NOON - 1200 + i * 60, "mint": MINT_A, "sym": "$BIRB", "p": 1.0, "liq": 770000, "v5": 500, "v1h": 12000, "b": 30, "s": 20, "age": 9000} for i in range(20)])
        with open(Path(self.d) / "tape" / "real_next-20261030-090000.jsonl", "w") as fh:
            for e in ({"e": "flag", "t": 100.0, "mint": MINT_A, "chip": "spike 2.3×"}, {"e": "filter", "t": 100.0, "mint": MINT_A, "reason": "top 10 wallets hold 89%", "check": "top-10 holders"},
                      {"e": "skip", "t": 200.0, "mint": MINT_B, "reason": f"someone else, mentioning {MINT_A}"}, {"e": "tick", "t": 300.0}):
                fh.write(json.dumps(e) + "\n")
        h.poll()
        ep = h.store.data["episodes"][0]
        # discovered by the existing feeds, when, and what it looked like
        ns = ep["nightshift"]
        self.assertEqual((ns["seen"], ns["first_t"], ns["first_p"], ns["in_watch"]), (True, first, 0.8, True))
        # volume spike, liquidity, trades, age, history, price-chasing
        sc = ep["scanner"]
        self.assertEqual((sc["spike"], sc["liq"], sc["txns_5m"], sc["age_min"], sc["history_points"]), (0.5, 770000, 50, 9000, 20))
        self.assertEqual(sc["run_up_pct"], 0.0)
        self.assertEqual(sc["vol_status"], "measured")
        self.assertFalse(sc["flagged"])
        self.assertIn("volume spike 0.5×", sc["not_flagged_because"][0])
        # every lane's decision, this token's only
        real = ep["decisions"]["real_next"]
        self.assertEqual((real["flags"], real["first_flag"], real["last_block"], real["entered"]), (1, "spike 2.3×", "top 10 wallets hold 89%", 0))
        self.assertEqual(real["blocks"], [("top 10 wallets hold 89%", 1)] if isinstance(real["blocks"][0], tuple) else [["top 10 wallets hold 89%", 1]])
        # the playbook, and every check it fails: not only the first
        ev = ep["evaluation"]
        self.assertEqual((ev["playbook"], ev["passed"], ev["first_reason"]), ("quick", False, "top 10 wallets hold 89%"))
        self.assertEqual([x["detail"] for x in ev["failed"]], ["top 10 wallets hold 89%", "insider networks hold 106%", "rugcheck score 54", "rugcheck: top 10 holders high ownership"])
        self.assertEqual(ev["safety"]["rugcheck_score"], 54.0)
        self.assertTrue(any(x[0] == "no chase" for x in ev["lines"]))
        self.assertTrue(any("over 100%" in w for w in ep["warnings"]))
        # and it's in the log as it happened
        logged = next(e for e in h.events() if e["e"] == "episode")
        self.assertEqual(logged["evaluation"]["first_reason"], "top 10 wallets hold 89%")

    def test_no_recent_trades_is_a_reason_not_a_crash(self):
        h = self.harness()
        h.m.pairs = lambda mints, now: self._quiet(mints, now)
        h.poll()
        ev = h.store.data["episodes"][0]["evaluation"]
        self.assertIn("buyers 0% of 0 trades", ev["gate"])
        self.assertEqual(h.store.data["episodes"][0]["warnings"], [])

    @staticmethod
    async def _quiet(mints, now):
        return {m: Snapshot("$X", m, "PAIR", now, 1.0, 500_000, 0, 20_000, 0, 0, 5000) for m in mints}

    def test_missing_safety_data_isnt_called_a_failed_check(self):
        h = self.harness(fields={"na_checks": []})                       # RugCheck answered 400: every field stays unknown
        h.poll()
        ep = h.store.data["episodes"][0]
        self.assertTrue(ep["evaluation"]["no_safety_data"])
        self.assertFalse(ep["evaluation"]["passed"])                     # it still can't pass: it fails closed
        self.assertTrue(any("missing data, not a failed check" in w for w in ep["warnings"]))
        self.assertIn("no report from RugCheck", build_report(h.store.data, Path(self.d) / "logs", now=h.now))

    def test_a_real_failed_check_isnt_called_missing_data(self):
        h = self.harness(fields={**CLEAN, "top10_pct": 89.0})
        h.poll()
        self.assertFalse(h.store.data["episodes"][0]["evaluation"]["no_safety_data"])

    def test_a_holder_count_of_zero_is_flagged_as_a_glitch(self):
        h = self.harness(fields={**CLEAN, "holders": 0})
        h.poll()
        ep = h.store.data["episodes"][0]
        self.assertEqual(ep["evaluation"]["failed"][0]["detail"], "only 0 holders")
        self.assertTrue(any("a glitch" in w for w in ep["warnings"]))

    def test_a_token_the_bot_never_saw_says_so(self):
        h = self.harness()
        h.poll()
        ep = h.store.data["episodes"][0]
        self.assertEqual((ep["nightshift"], ep["scanner"]), ({"seen": False, "in_watch": False}, {"measured": False}))
        self.assertEqual(ep["decisions"]["real_next"]["flags"], 0)

    def test_a_token_first_seen_as_the_tapes_began_is_flagged(self):
        h = self.harness()
        self.tape([{"t": NOON - 3600, "mint": MINT_A, "p": 1.0}, {"t": NOON - 60, "mint": MINT_B, "p": 1.0}])
        h.poll()
        self.assertIn("first seen as the tapes began", h.store.data["episodes"][0]["warnings"][0])

    def test_why_no_flag_agrees_with_the_real_scanner(self):
        from nightshift.agents.scanner import Scanner
        c = paper_config(f"{self.d}/s").scanner
        for kw in ({"vol_5m": 5000, "buys_5m": 60, "sells_5m": 20}, {"vol_5m": 100, "buys_5m": 60, "sells_5m": 20}, {"vol_5m": 5000, "buys_5m": 5, "sells_5m": 2},
                   {"vol_5m": 5000, "buys_5m": 10, "sells_5m": 60}, {"vol_5m": 5000, "buys_5m": 60, "sells_5m": 20, "liquidity_usd": 100}, {"vol_5m": 5000, "buys_5m": 60, "sells_5m": 20, "age_min": 5}):
            s = Snapshot(**{"sym": "$X", "mint": "M", "pair": "", "t": 1000.0, "price": 1.0, "liquidity_usd": 500000, "vol_1h": 20000, "age_min": 5000, **kw})
            sc = Scanner(c)
            sc.observe([s])
            self.assertEqual(bool(sc.flag([s], set())), not why_no_flag(s, sc.change_pct("M", 1000.0, c.run_up_window_min), c), kw)

    def test_a_running_coin_is_stopped_by_the_chase_rule_in_both(self):
        c = paper_config(f"{self.d}/s").scanner
        rows = [{"t": 1000.0 + i * 60, "mint": "M", "p": 1.0 + i * 0.05, "liq": 500000, "v5": 5000, "v1h": 20000, "b": 60, "s": 20, "age": 5000} for i in range(10)]
        v = scanner_view(rows, c)
        self.assertFalse(v["flagged"])
        self.assertIn("already up", v["not_flagged_because"][0])

    def test_tape_rows_and_decisions_only_read_this_token(self):
        self.harness()
        self.tape([{"t": NOON - 10, "mint": MINT_A, "p": 1.0}, {"t": NOON - 9, "mint": MINT_B, "p": 2.0}])
        self.assertEqual([r["p"] for r in tape_rows(Path(self.d) / "tape", MINT_B)], [2.0])
        self.assertEqual(decisions(Path(self.d) / "tape", ["nope"], MINT_A)["nope"]["flags"], 0)


def report_doc(top=None, accounts=None):
    return {"token": {"supply": 1_000_000, "decimals": 6, "mintAuthority": None, "freezeAuthority": None}, "score_normalised": 10, "risks": [], "lpLockedPct": 100, "creatorBalance": 100,
            "topHolders": top or [{"owner": WALLET, "address": "acct1", "pct": 5.0}], "markets": [], "insiderNetworks": [], "totalHolders": 5000, "rugged": False, "knownAccounts": {}, "lockers": {}}


class TestHolders(unittest.TestCase):
    def birb(self):
        top = [{"owner": f"M{i}", "address": f"a{i}", "pct": p} for i, p in enumerate((25.0, 10.0, 10.0, 10.0, 9.5, 7.0))]
        top += [{"owner": WALLET, "address": "w", "pct": 6.24}, {"owner": OFF_CURVE, "address": "t", "pct": 5.0}, {"owner": "CREATOR", "address": "c", "pct": 3.96},
                {"owner": "Whale", "address": "e", "pct": 2.0}, {"owner": "1nc1nerator11111111111111111111111111111111", "address": "b", "pct": 1.5},
                {"owner": "PoolOwner", "address": "p", "pct": 1.0}, {"owner": "GugU1tP7doLeTw9hQP51xRJyS8Da1fWxuiy2rVrnMD2m", "address": "g", "pct": 0.9},
                {"owner": "Insider", "address": "i", "pct": 0.8, "insider": True}, {"owner": "Locked", "address": "l", "pct": 0.7}, {"owner": "Squad", "address": "s", "pct": 0.6}, {"owner": "Prog", "address": "x", "pct": 0.5}]
        doc = report_doc(top)
        doc["knownAccounts"] = {"CREATOR": {"type": "CREATOR", "name": "Creator"}, "PoolOwner": {"type": "AMM", "name": "Orca AMM"}, "Locked": {"type": "LOCKER", "name": "Raydium Locker"}}
        accounts = {f"M{i}": {"program": MAGNA, "sol": 0.05} for i in range(6)}
        accounts.update({WALLET: {"program": "11111111111111111111111111111111", "sol": 0.5}, OFF_CURVE: None, "CREATOR": {"program": "11111111111111111111111111111111", "sol": 0.2},
                         "Whale": {"program": "11111111111111111111111111111111", "sol": 339_484.0}, "Squad": {"program": "SQDS4ep65T869zMMBKyuUq6aD6EgTu8psMjkvj52pCf", "sol": 0.1},
                         "Prog": {"program": "tbg7LYoHuCogZ54p6z6BaALBiyXy9b7hN368EHGh3EE", "sol": 0.1}, "Insider": {"program": "11111111111111111111111111111111", "sol": 1.0}})
        return doc, accounts

    def test_each_kind_of_holder_and_its_evidence(self):
        doc, accounts = self.birb()
        v = classify_holders(doc, accounts)
        kinds = {r["owner"]: r["kind"] for r in v["rows"]}
        self.assertEqual(kinds["M0"], "vesting")
        self.assertIn("Magna", next(r["why"] for r in v["rows"] if r["owner"] == "M0"))
        self.assertIn("not confirmed", next(r["why"] for r in v["rows"] if r["owner"] == "M0"))
        self.assertEqual((kinds[WALLET], kinds[OFF_CURVE], kinds["CREATOR"], kinds["Whale"]), ("holder", "treasury", "insider", "exchange"))
        self.assertEqual((kinds["PoolOwner"], kinds["Insider"], kinds["Locked"], kinds["Squad"], kinds["Prog"]), ("pool", "insider", "vesting", "treasury", "program"))
        self.assertEqual(kinds["1nc1nerator11111111111111111111111111111111"], "burn")
        self.assertEqual(kinds["GugU1tP7doLeTw9hQP51xRJyS8Da1fWxuiy2rVrnMD2m"], "bridge")

    def test_the_share_with_set_asides_left_out(self):
        doc, accounts = self.birb()
        v = classify_holders(doc, accounts)
        self.assertEqual(v["by_kind"]["vesting"], 72.2)
        want = sum(r["pct"] for r in [x for x in v["rows"] if x["kind"] not in SET_ASIDE][:10])
        self.assertAlmostEqual(v["adjusted_pct"], want)
        self.assertLess(v["adjusted_pct"], 30)
        self.assertGreater(v["raw_pct"], 80)
        self.assertEqual(v["raw_pct"], parse_rugcheck(doc)["top10_pct"])   # the raw number is exactly the live rule's

    def test_what_cant_be_pinned_down_stays_counted(self):
        for kind in ("treasury", "program", "insider", "holder"):
            self.assertNotIn(kind, SET_ASIDE)
        doc, _ = self.birb()
        v = classify_holders(doc, None)                                  # no on-chain owners: only RugCheck's labels
        self.assertFalse(v["owners_checked"])
        self.assertEqual(sum(1 for r in v["rows"] if r["owner"].startswith("M") and r["kind"] == "holder"), 6)

    def test_no_holder_list_is_no_answer(self):
        self.assertIsNone(classify_holders(None))
        self.assertIsNone(classify_holders({"topHolders": []}))

    def test_the_curve_check(self):
        self.assertIs(on_curve(WALLET), True)
        self.assertIs(on_curve(OFF_CURVE), False)
        self.assertIsNone(on_curve("not an address"))
        self.assertIsNone(on_curve("short"))

    def test_the_bridge_address_is_the_one_the_bridge_derives(self):
        self.assertEqual(program_address([b"custody_signer"], "wormDTUJ6AWPNvk59vGQbDvGJmqbDTdgWgAqcLBCgUb"), "GugU1tP7doLeTw9hQP51xRJyS8Da1fWxuiy2rVrnMD2m")
        self.assertIn("GugU1tP7doLeTw9hQP51xRJyS8Da1fWxuiy2rVrnMD2m", BRIDGES)

    def test_reading_accounts_is_one_read_only_call(self):
        class Rpc:
            calls = []

            async def call(self, method, params=None):
                self.calls.append(method)
                return {"value": [{"owner": MAGNA, "lamports": 5e7}, None]}
        got = asyncio.run(read_accounts(Rpc(), ["A", "B", "A", None]))
        self.assertEqual(got, {"A": {"program": MAGNA, "sol": 0.05}, "B": None})
        self.assertEqual(Rpc.calls, ["getMultipleAccounts"])

    def test_the_adjustment_only_moves_the_top_10_share_and_flags_that_restate_it(self):
        cfg = paper_config("/tmp/unused")
        s = Snapshot("$X", "M", "", 0.0, 1.0, 500000, 1, 1, 1, 1, 5000, **{k: v for k, v in CLEAN.items()})
        s.top10_pct, s.insider_pct, s.rugcheck_score = 89.0, 106.0, 54.0
        s.danger_flags = ["Top 10 holders high ownership", "High ownership", "Single holder ownership", "Freeze authority"]
        apply_adjusted(s, {"adjusted_pct": 21.0})
        self.assertEqual((s.top10_pct, s.insider_pct, s.rugcheck_score, s.danger_flags), (21.0, 106.0, 54.0, ["Freeze authority"]))
        v = RugChecker(cfg.rug).evaluate(s)
        self.assertFalse(v.passed)                                       # the other checks still stop it
        self.assertEqual(cfg.rug.max_top10_pct, 30)
        self.assertEqual([d for _, ok, d in v.checks if not ok], ["insider networks hold 106%", "rugcheck score 54", "rugcheck: freeze authority"])

    def test_a_token_that_passes_only_with_holders_classified(self):
        cfg = paper_config("/tmp/unused")
        s = Snapshot("$X", "M", "", 0.0, 1.0, 500000, 1, 1, 1, 1, 5000, **CLEAN)
        s.top10_pct = 89.0
        self.assertFalse(RugChecker(cfg.rug).evaluate(s).passed)
        apply_adjusted(s, {"adjusted_pct": 21.0})
        self.assertTrue(RugChecker(cfg.rug).evaluate(s).passed)


class TestReport(WithHarness):
    def test_it_shows_each_thing_asked_for(self):
        fails = {**CLEAN, "top10_pct": 89.0}
        h = self.harness(fields=fails)
        h.poll(minutes=2)
        asyncio.run(h.m.prices())
        h.now += 301
        h.prices = {MINT_A: (1.2, 500_000)}
        asyncio.run(h.m.prices())
        h.store.data["outside"] = [{"t": NOON, "coins": 1000, "rows": [{"coin": "meet48", "sym": "IDOL", "chg_24h": 77.4, "vol": 6e7, "chains": ["binance-smart-chain"], "category": cl.UNSUPPORTED, "why": "on binance-smart-chain (BNB Chain: archived 30 Oct)"}]}]
        text = build_report(h.store.data, Path(self.d) / "logs", now=h.now)
        for needed in ("BIRB", "Solana, tradable", "never", "top 10 wallets hold 89%", "+20.0%", "Four different gains", "Hypothetical $3 trade", "movers_signal", "Holder concentration", "IDOL",
                       "BNB Chain: archived", "Data-quality warnings", "What this can't tell you", "not enough data yet"):
            self.assertIn(needed, text)
        self.assertIn("Paper only", text)

    def test_an_empty_experiment_still_reports(self):
        text = build_report({}, Path(self.d), now=NOON)
        self.assertIn("none yet", text)
        self.assertIn("not enough data yet", text)

    def test_hindsight_starts_at_the_bots_own_first_flag_and_says_what_it_isnt(self):
        tape = Path(self.d) / "tape"
        tape.mkdir()
        with open(tape / "tape-20261030-090000.jsonl", "w") as fh:
            for i, p in enumerate((1.0, 2.0, 3.0, 3.0, 3.6)):            # before the flag, then entry (at 60 s), then 5 minutes on
                fh.write(json.dumps({"t": NOON + (i - 1) * 60 if i < 3 else NOON + 60 + (i - 2) * 300, "mint": MINT_A, "p": p, "liq": 500000}) + "\n")
        ep = {"symbol": "BIRB", "mint": MINT_A, "decisions": {"real_next": {"first_flag_t": NOON, "first_flag": "spike 2.3×", "first_block": "top 10 wallets hold 89%"}, "main": {"first_flag_t": None}}}
        text = "\n".join(hindsight([ep], tape, paper_config(f"{self.d}/s").exec, 3.0))
        self.assertIn("can't judge any rule", text)
        self.assertIn("real_next, spike 2.3×", text)
        self.assertIn("top 10 wallets hold 89%", text)
        self.assertIn("+0.0% /", text)                                   # entered at $3, not at the $1 before the flag
        self.assertEqual(hindsight([{"symbol": "X", "mint": MINT_B, "decisions": {}}], tape, None, 3.0), [])

    def test_it_spends_nothing(self):
        h = self.harness()
        h.poll()
        calls = len(h.http.calls)
        build_report(h.store.data, Path(self.d) / "logs", now=h.now)
        self.assertEqual(len(h.http.calls), calls)


class TestPaperOnly(unittest.TestCase):
    def test_anything_but_paper_is_refused(self):
        cfg = paper_config("/tmp/unused")
        assert_paper(cfg)
        for mode in ("real", "dry-run", "", None):
            cfg.run.trade = mode
            with self.assertRaises(PaperOnly):
                assert_paper(cfg)

    def test_the_config_file_cant_turn_on_real_money(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.toml"
            p.write_text('[signal]\ntrade = "real"\n')
            with self.assertRaises(ValueError):
                load_cfg(p)

    def test_the_command_line_has_no_way_to_ask(self):
        from nightshift.movers.__main__ import main
        for argv in (["run", "--trade", "real"], ["run", "--confirm", "x"], ["--trade", "real", "run"], ["trade"]):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                main(argv)

    def test_a_lane_with_any_other_executor_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = paper_config(d)
            ok = Lane("a", "A", cfg, Logger(None), SavedPaperExecutor(cfg.exec, d, 100.0))
            assert_paper_lane(ok)
            for ex in (None, object(), type("Live", (SavedPaperExecutor,), {"live": True})(cfg.exec, d, 100.0), type("Funded", (SavedPaperExecutor,), {"funded": True})(cfg.exec, d, 100.0)):
                with self.assertRaises(PaperOnly):
                    assert_paper_lane(Lane("a", "A", cfg, Logger(None), ex))
            cfg.run.trade = "real"
            with self.assertRaises(PaperOnly):
                assert_paper_lane(ok)

    def test_the_monitor_wont_take_a_lane_that_isnt_paper(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = paper_config(d)
            cfg.run.trade = "real"
            with self.assertRaises(PaperOnly):
                Monitor(MoversCfg(), Store(Path(d) / "s.json"), None, EventLog(), None, cfg, None, lanes=[Lane("a", "A", cfg, Logger(None), SavedPaperExecutor(cfg.exec, d, 100.0))])

    def test_every_lane_it_builds_is_paper(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = MoversCfg(state_dir=f"{d}/state", log_dir=f"{d}/logs")
            r = Reports()
            pairs = build_lanes(cfg, "20261030-120000", r, HolderBook(r))
            for ln, feed in pairs:
                self.addCleanup(ln.logger.close)
                self.assertEqual(ln.cfg.run.trade, "paper")
                self.assertIs(type(ln.executor), SavedPaperExecutor)
                self.assertFalse(ln.executor.live or ln.executor.funded)
                self.assertIsNone(ln.executor.address)
                self.assertIsInstance(feed, MoversFeed)
            self.assertEqual([f.adjust for _, f in pairs], [False, True])  # only the holder lane sees the adjusted number


class TestNoRealOrders(unittest.TestCase):
    FORBIDDEN_MODULES = ("live_executor", "keystore", "chain.jupiter", "chain.tx", "chain.transfer", "wallet_cli", "wallet_console")

    def sources(self):
        return {p.name: p.read_text(encoding="utf-8") for p in PKG.glob("*.py")}

    def test_running_it_loads_no_wallet_or_swap_code(self):
        code = ("import sys, asyncio, nightshift.movers.__main__ as m\n"
                "from nightshift.chain.rpc import Rpc\n"                # what build() and the launch look-ups read through
                "import nightshift.feeds.launch\n"
                f"bad = [n for n in sys.modules if n.startswith('nightshift') and any(k in n for k in {self.FORBIDDEN_MODULES!r})]\n"
                "print(bad)\nsys.exit(1 if bad else 0)\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_no_file_imports_a_wallet_or_a_swap_client(self):
        for name, src in self.sources().items():
            for node in ast.walk(ast.parse(src)):
                mods = []
                if isinstance(node, ast.Import):
                    mods = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    mods = [node.module or ""] + [a.name for a in node.names]
                for m in mods:
                    self.assertFalse(any(k in m for k in (*self.FORBIDDEN_MODULES, "solders")), f"{name} imports {m}")

    def test_nothing_here_can_send_sign_or_execute(self):
        for name, src in self.sources().items():
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, ("send", "execute", "sign", "simulate", "post_json", "confirm"), f"{name}:{node.lineno}")
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    self.assertNotIn("sendTransaction", node.value, name)
                    self.assertNotIn("/execute", node.value, name)

    def test_its_only_rpc_call_is_a_read(self):
        calls = [n for src in self.sources().values() for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "call"]
        self.assertEqual([c.args[0].value for c in calls], ["getMultipleAccounts"])

    def test_a_jupiter_quote_names_no_wallet(self):
        calls = []

        class Http:
            async def get_json(self, url, retries=0):
                calls.append(url)
                return {"outAmount": "1000"}
        asyncio.run(jupiter_roundtrip(Http(), MINT_A, 3.0))
        self.assertEqual(len(calls), 2)
        self.assertTrue(all("taker" not in u for u in calls))            # no taker: Jupiter builds no transaction

    def test_the_real_money_profile_isnt_touched(self):
        src = (ROOT / "config" / "real_profile.toml").read_text()
        self.assertNotIn("movers", src)
        self.assertNotIn("run.trade", src)


class TestKeptApart(unittest.TestCase):
    def test_nothing_else_imports_it(self):
        for p in (ROOT / "nightshift").rglob("*.py"):
            if PKG in p.parents or ROOT / "nightshift" / "tgcalls" in p.parents:      # the Telegram experiment is built on it, and just as separate
                continue
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = [a.name for a in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) else []
                mod = node.module or "" if isinstance(node, ast.ImportFrom) else ""
                self.assertFalse(any("movers" in x for x in [mod, *names]), f"{p} imports it")

    def test_no_running_lane_is_one_of_its_lanes(self):
        for f in ("compare.toml", "compare-chains.toml"):
            self.assertNotIn("movers", (ROOT / "config" / f).read_text())
        for script in ("dryrun.sh", "real.sh", "chains.sh"):
            self.assertNotIn("movers", (ROOT / "tools" / script).read_text())

    def test_it_writes_only_under_its_own_folders(self):
        cfg = load_cfg()
        self.assertEqual((cfg.state_dir, cfg.log_dir), ("state-movers", "logs/movers"))
        self.assertNotEqual(cfg.log_dir, cfg.tape_dir)
        from nightshift.experiments import runs_from
        taken = {f"state-{rid}" for rid, _ in runs_from()}
        self.assertFalse({"state-movers", "state-movers-signal", "state-movers-holders"} & taken)

    def test_reading_the_bots_tapes_changes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "tape-20261030-090000.jsonl"
            f.write_text(json.dumps({"t": 1.0, "mint": "M", "p": 2.0}) + "\n")
            os.chmod(f, 0o444)                                           # read only, and it still works
            before = (f.read_bytes(), f.stat().st_mtime)
            idx = TapeIndex(Path(d))
            idx.update()
            tape_rows(Path(d), "M")
            decisions(Path(d), ["x"], "M")
            self.assertEqual((f.read_bytes(), f.stat().st_mtime), before)

    def test_no_paid_calls_or_discovery_from_the_lanes_feed(self):
        feed = MoversFeed(Reports())
        self.assertFalse(feed.use_coingecko(200, 200))
        self.assertIsNone(feed.cg_pro)
        asyncio.run(feed._discover(all_sources=True))
        self.assertEqual(feed.watch, {})
        self.assertEqual(asyncio.run(feed.step(0.0)), [])               # nothing watched: nothing asked of anyone
        c = paper_config("/tmp/unused")
        self.assertEqual((c.run.coingecko_per_day, c.run.coingecko_trades_per_day, c.run.pumpportal), (0, 0, False))
        self.assertEqual(c.telegram.channels, [])

    def test_rugcheck_is_asked_once_per_token_however_many_lanes_ask(self):
        http = FakeHTTP({"report": report_doc()})
        r = Reports(http=http, clock=lambda: 1000.0)
        asyncio.run(r.report(MINT_A))
        asyncio.run(r.get_json(f"https://api.rugcheck.xyz/v1/tokens/{MINT_A}/report"))
        self.assertEqual(len(http.calls), 1)


class CannedFeed(MoversFeed):
    """The real lanes' feed with its market data canned: real RugCheck parsing, real engine."""

    def __init__(self, reports, snaps_for, holders=None, adjust=False, stop=None, polls=8):
        super().__init__(reports, holders, adjust)
        self.snaps_for, self.stop, self.polls, self.jup = snaps_for, stop, polls, None
        self.n = 0

    async def step(self, t):
        self.n += 1
        if self.stop and self.n >= self.polls:
            self.stop.set()
        out = [self.snaps_for(m, t) for m in self.watch]
        self.by_source = {"dexscreener": out}
        return out

    async def _launch_fields(self, mint):
        return {"na_checks": ["launch bundles", "creator's launch buy", "launch snipers"]}


class TestPaperLanes(unittest.TestCase):
    """The real engine, run_lanes, rules and paper fills, end to end."""

    def good(self, m, t):
        return Snapshot("$GOOD", m, "PAIR", t, 1.0, 500_000, 5000, 20_000, 60, 20, 5000)

    def lane(self, d, lane_id, feed_kw=None, doc=None, accounts=None):
        cfg = paper_config(f"{d}/state-{lane_id}")
        cfg.run.tick_seconds, cfg.run.fast_price_s, cfg.scanner.require_vol = 0.01, 0.01, False
        ex = SavedPaperExecutor(cfg.exec, cfg.live.state_dir, cfg.run.start_balance)
        return Lane(lane_id, lane_id, cfg, Logger(Path(d) / f"{lane_id}-{time.strftime('%Y%m%d-%H%M%S')}.jsonl"), ex, Picks(Path(cfg.live.state_dir) / "picks.json"))

    def session(self, d, lane_id, doc, adjust=False, accounts=None, polls=8, broken_rpc=False):
        ln = self.lane(d, lane_id)
        self.addCleanup(ln.logger.close)
        stop = asyncio.Event()
        reports = Reports(http=FakeHTTP({"report": doc}))

        class Rpc:
            async def call(self, method, params=None):
                if broken_rpc:
                    raise OSError("rpc down")
                return {"value": [{"owner": accounts[o]["program"], "lamports": accounts[o]["sol"] * 1e9} if o in accounts else None for o in params[0]]}
        holders = HolderBook(reports, Rpc()) if accounts is not None else None
        feed = CannedFeed(reports, self.good, holders, adjust, stop, polls)
        if not ln.picks.items:
            ln.picks.add(MINT_A, "buy")
        asyncio.run(run_lanes([ln], stop, feed=feed))
        ln.logger.close()
        return ln

    def kinds(self, ln):
        return [e["e"] for e in ln.logger.events]

    def test_a_clean_token_is_bought_on_paper(self):
        with tempfile.TemporaryDirectory() as d:
            ln = self.session(d, "a", report_doc())
            enter = next(e for e in ln.logger.events if e["e"] == "enter")
            self.assertEqual((enter["mint"], enter["usd"], enter["playbook"], enter["sig"]), (MINT_A, 3.0, "quick", None))
            self.assertEqual(next(e for e in ln.logger.events if e["e"] == "start")["mode"], "paper")

    def test_the_30_percent_rule_still_stops_it_and_says_why(self):
        with tempfile.TemporaryDirectory() as d:
            ln = self.session(d, "a", report_doc([{"owner": WALLET, "address": "a", "pct": 89.0}]))
            self.assertNotIn("enter", self.kinds(ln))
            pick = [e for e in ln.logger.events if e["e"] == "pick"][-1]
            self.assertEqual(pick["status"], "unsafe")
            self.assertEqual(pick["reason"], "top 10 wallets hold 89%")
            self.assertIn(["top-10 holders", "fail", "top 10 wallets hold 89%"], pick["checks"])

    def test_no_safety_check_is_skipped(self):
        for field, value, words in (("freezeAuthority", "X", "freeze authority still enabled"), ("score_normalised", 90, "rugcheck score 90"), ("rugged", True, "rugcheck: rugged")):
            with self.subTest(field), tempfile.TemporaryDirectory() as d:
                doc = report_doc()
                (doc["token"] if field == "freezeAuthority" else doc)[field] = value
                ln = self.session(d, "a", doc)
                self.assertNotIn("enter", self.kinds(ln))
                self.assertEqual([e for e in ln.logger.events if e["e"] == "pick"][-1]["reason"], words)

    def test_no_safety_data_no_trade(self):
        with tempfile.TemporaryDirectory() as d:
            ln = self.session(d, "a", ApiError(500, "down", "u"))
            self.assertNotIn("enter", self.kinds(ln))

    def test_only_the_holder_lane_sees_the_adjusted_number(self):
        doc = report_doc([{"owner": f"M{i}", "address": f"a{i}", "pct": 15.0} for i in range(6)])
        accounts = {f"M{i}": {"program": MAGNA, "sol": 0.05} for i in range(6)}
        with tempfile.TemporaryDirectory() as d:
            plain = self.session(d, "plain", doc, adjust=False, accounts=accounts)
            adjusted = self.session(d, "held", doc, adjust=True, accounts=accounts)
            self.assertNotIn("enter", self.kinds(plain))
            self.assertIn("enter", self.kinds(adjusted))
            self.assertEqual(plain.cfg.rug.max_top10_pct, adjusted.cfg.rug.max_top10_pct)     # the limit itself is 30 in both

    def test_unread_owners_leave_the_raw_number_in_force(self):
        doc = report_doc([{"owner": f"M{i}", "address": f"a{i}", "pct": 15.0} for i in range(6)])
        doc["knownAccounts"] = {f"M{i}": {"type": "LOCKER", "name": "a locker"} for i in range(6)}   # labels alone would set all of it aside
        with tempfile.TemporaryDirectory() as d:
            ln = self.session(d, "held", doc, adjust=True, accounts={}, broken_rpc=True)
            self.assertNotIn("enter", self.kinds(ln))

    def test_a_token_with_no_recent_trades_cant_crash_the_lane(self):
        with tempfile.TemporaryDirectory() as d:
            ln = self.lane(d, "a")
            self.addCleanup(ln.logger.close)
            ln.picks.add(MINT_A, "buy")
            stop = asyncio.Event()
            feed = CannedFeed(Reports(http=FakeHTTP({"report": report_doc()})), lambda m, t: Snapshot("$QUIET", m, "PAIR", t, 1.0, 500_000, 0, 20_000, 0, 0, 5000), stop=stop)
            asyncio.run(run_lanes([ln], stop, feed=feed))
            self.assertNotIn("enter", self.kinds(ln))
            self.assertTrue(any(e["e"] == "skip" and "of 0 trades" in e["reason"] for e in ln.logger.events))

    def test_a_position_is_saved_the_moment_it_changes_so_a_crash_cant_lose_it(self):
        from nightshift.models import SizeDecision
        with tempfile.TemporaryDirectory() as d:
            cfg = paper_config(d)
            ex = SavedPaperExecutor(cfg.exec, d, 100.0)
            s = Snapshot("$X", MINT_A, "P", 1000.0, 1.0, 500_000, 1, 1, 1, 1, 5000)
            res = asyncio.run(ex.aenter(s, SizeDecision(True, usd=3.0, pct=3.0), "test"))
            self.assertEqual(len(json.loads(ex.state_path.read_text())["positions"]), 1)
            again = SavedPaperExecutor(cfg.exec, d, 100.0)
            self.assertEqual((list(again.positions), again._next_id), ([res.position.id], res.position.id + 1))
            asyncio.run(ex.aclose(res.position, s, "test"))
            self.assertEqual(json.loads(ex.state_path.read_text())["positions"], [])

    def test_a_paper_position_and_balance_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            ln = self.session(d, "a", report_doc())
            self.assertEqual(len(ln.executor.positions), 1)
            saved = json.loads(ln.executor.state_path.read_text())["positions"]
            self.assertEqual(saved[0]["mint"], MINT_A)
            time.sleep(1.1)                                              # log file names are by the second
            again = self.session(d, "a", report_doc())
            self.assertEqual(len(again.executor.positions), 1)
            self.assertIn("restore", self.kinds(again))
            self.assertEqual(self.kinds(again).count("enter"), 0)        # not bought twice
            self.assertEqual(next(e for e in again.logger.events if e["e"] == "start")["balance"], next(e for e in ln.logger.events if e["e"] == "start")["balance"])

    def test_a_loss_pause_carries_through_a_restart_here_too(self):
        with tempfile.TemporaryDirectory() as d:
            ln = self.lane(d, "a")
            self.addCleanup(ln.logger.close)
            self.assertEqual(ln.cfg.risk.loss_streak, 4)
            ln.logger.write({"e": "exit", "t": 1.0, "mint": "M", "pnl_usd": -1.0})
            ln.logger.close()
            time.sleep(1.1)
            from nightshift.engine import _carried_memory
            next_session = self.lane(d, "a")
            self.addCleanup(next_session.logger.close)
            self.assertEqual(_carried_memory(next_session)[0], [-1.0])


class TestShipped(unittest.TestCase):
    def test_the_shipped_settings_load_and_fit_the_credit_plan(self):
        cfg = load_cfg()
        per_day = 24 * 60 / cfg.poll_minutes * cfg.solana_pages + 24 / cfg.global_every_hours * cfg.global_pages + cfg.tickers_per_day + 1
        self.assertLessEqual(per_day, cfg.credits_per_day)               # a full day of polling fits the cap it's held to
        self.assertLessEqual(cfg.credits_per_day * 31, 5000)             # 5% of the 100,000-credit month
        self.assertGreater(cfg.monthly_floor_pct, 10)                    # gives way before the bots, which stop at 10%
        self.assertEqual((cfg.min_gain_pct, cfg.top_n, cfg.min_volume_usd, cfg.delay_s, cfg.size_usd), (20.0, 30, 50000.0, 60.0, 3.0))

    def test_unknown_settings_are_refused(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "m.toml"
            p.write_text("[signal]\nmin_gain = 5\n")
            with self.assertRaises(ValueError):
                load_cfg(p)


if __name__ == "__main__":
    unittest.main()
