"""Live trading: keystore, signing, guards, sends and the LiveExecutor, against a fake chain + fake Jupiter.

Needs the live dependencies:  .venv/bin/python -m unittest discover -s tests
(skipped automatically under a plain python without solders/cryptography).
"""
import asyncio
import base64
import json
import math
import os
import stat
import struct
import tempfile
import unittest
from pathlib import Path

try:
    from solders.hash import Hash
    from solders.instruction import AccountMeta, Instruction
    from solders.keypair import Keypair
    from solders.message import MessageV0
    from solders.pubkey import Pubkey
    from solders.signature import Signature
    from solders.system_program import TransferParams, transfer
    from solders.transaction import VersionedTransaction

    from nightshift.agents.live_executor import LiveExecutor
    from nightshift.chain import jupiter, keystore, spl
    from nightshift.chain import transfer as xfer
    from nightshift.chain.rpc import LAMPORTS, guard_swap
    HAVE_LIVE = True
except ImportError:
    HAVE_LIVE = False

from nightshift.agents import Logger, Scanner
from nightshift.config import ScannerCfg, load_config
from nightshift.engine import run_sim
from nightshift.feeds.live import parse_rugcheck
from nightshift.models import SizeDecision, Snapshot

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures"
MEME = "MemeMint1111111111111111111111111111111111"


def run(coro):
    return asyncio.run(coro)


class TestVolatility(unittest.TestCase):
    def test_vol_estimate_matches_known_sigma(self):
        import random
        rng = random.Random(1)
        sc = Scanner(ScannerCfg(vol_window_min=15, vol_horizon_min=10, breakout_lookback_min=60))
        sigma_15s = 0.02                          # 2% per 15 s -> 2% * sqrt(40) = 12.6% per 10 min
        price, t = 1.0, 0.0
        for _ in range(240):
            price *= math.exp(rng.gauss(0, sigma_15s))
            t += 15
            sc.observe([Snapshot("$X", "X", "P", t, price, 50_000, 0, 0, 0, 0, 60)])
        v = sc.vol_pct("X")
        self.assertAlmostEqual(v, (math.exp(sigma_15s * math.sqrt(40)) - 1) * 100, delta=2.5)

    def test_no_estimate_without_history(self):
        sc = Scanner(ScannerCfg())
        sc.observe([Snapshot("$X", "X", "P", 0, 1.0, 50_000, 0, 0, 0, 0, 60)])
        self.assertIsNone(sc.vol_pct("X"))


class TestRugcheckToken2022(unittest.TestCase):
    def test_real_report_with_changeable_fee_and_insiders(self):
        f = parse_rugcheck(json.loads((FIX / "rugcheck_token2022_risky.json").read_text()))
        self.assertIn("changeable transfer fee", f["risky_extensions"])
        self.assertGreater(f["insider_pct"], 0)
        self.assertEqual(f["decimals"], 6)
        self.assertEqual(f["token_program"], "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb")
        from nightshift.agents import RugChecker
        from nightshift.config import RugCfg
        snap = Snapshot("$RULES", "M", "P", 0, 1.0, 50_000, 0, 0, 0, 0, 120, lp_locked_pct=100, lp_lock_days=9999,
                        dev_wallet_pct=0, top10_pct=10, mint_revoked=True, freeze_revoked=True)
        for k, v in f.items():
            setattr(snap, k, v)
        v = RugChecker(RugCfg()).evaluate(snap)
        self.assertFalse(v.passed)
        self.assertIn(("token extension", False, "token-2022 changeable transfer fee"), v.checks)


class TestFeedResilience(unittest.TestCase):
    """Found in the live test: GeckoTerminal 429s inside discovery stalled price polls for 45 s at a time."""

    class Client:
        def __init__(self, delay=0.0, status=None, doc=None):
            self.delay, self.status, self.doc, self.calls = delay, status, doc, 0

        async def get_json(self, url, retries=3):
            from nightshift.feeds.http import ApiError
            self.calls += 1
            await asyncio.sleep(self.delay)
            if self.status:
                raise ApiError(self.status, "slow down", url)
            return self.doc

    def feed(self):
        from nightshift.feeds.live import LiveFeed
        f = LiveFeed()
        f.ds_pairs = self.Client(doc=[])
        f.ds_profiles = self.Client(doc=[])
        return f

    def test_slow_discovery_never_delays_prices(self):
        import time as _t

        async def go():
            f = self.feed()
            f.gt = self.Client(delay=3.0, doc={"data": []})
            f._started, f.watch = True, {"MintA": 0.0}
            t0 = _t.perf_counter()
            await f.step(1_000.0)                       # discovery due, but it runs in the background
            took = _t.perf_counter() - t0
            f._discovery.cancel()
            return took
        self.assertLess(asyncio.run(go()), 1.0)

    def test_429_parks_the_source(self):
        async def go():
            f = self.feed()
            f.gt = self.Client(status=429)
            await f._discover()
            await f._discover()                         # parked: not called again
            return f
        f = asyncio.run(go())
        self.assertEqual(f.gt.calls, 1)
        self.assertIn("geckoterminal", f.health()["backoff_s"])
        self.assertEqual(f.health()["errors"]["geckoterminal"], 1)

    def test_rugcheck_down_means_no_trade(self):
        from nightshift.agents import RugChecker
        from nightshift.config import RugCfg

        async def go():
            f = self.feed()
            f.rc = self.Client(status=429)
            s = Snapshot("$X", "X", "P", 0, 1.0, 50_000, 0, 0, 0, 0, 120)
            return await RugChecker(RugCfg(), enricher=f.enrich).check(s), f
        v, f = asyncio.run(go())
        self.assertFalse(v.passed)
        self.assertEqual(v.reason, "safety data unavailable: RugCheck HTTP 429")
        self.assertIn("rugcheck", f.health()["backoff_s"])


class TestJupiterPrices(unittest.TestCase):
    """run.prices = "jupiter": Jupiter's fresher price, volume and buys/sells; DexScreener's liquidity and age."""
    DS = [{"chainId": "solana", "baseToken": {"address": m, "symbol": m}, "pairAddress": "P" + m, "priceUsd": "1.0",
           "liquidity": {"usd": 90_000}, "volume": {"m5": 1_000, "h1": 12_000}, "txns": {"m5": {"buys": 10, "sells": 5}},
           "pairCreatedAt": 0, "marketCap": 1_000_000} for m in ("A", "B")]
    JUP = [{"id": "A", "usdPrice": 1.05, "liquidity": 60_000, "mcap": 1_050_000, "organicScore": 70.0,
            "stats5m": {"buyVolume": 1_200, "sellVolume": 400, "numBuys": 30, "numSells": 9},
            "stats1h": {"buyVolume": 11_000, "sellVolume": 8_000}}]

    def feed(self, sources):
        from nightshift.feeds.live import LiveFeed
        f = LiveFeed()
        f.ds_pairs = TestFeedResilience.Client(doc=self.DS)
        f.jup = TestFeedResilience.Client(doc=self.JUP)
        f._started, f.watch, f.sources = True, {"A": 0.0, "B": 0.0}, sources
        return f

    def test_jupiter_view_keeps_dexscreener_liquidity(self):
        f = self.feed({"dexscreener", "jupiter"})
        ds = {s.mint: s for s in asyncio.run(f.step(1_000.0))}
        jv = {s.mint: s for s in f.by_source["jupiter"]}
        self.assertEqual(ds["A"].price, 1.0)                                   # DexScreener's own list is untouched
        a = jv["A"]
        self.assertEqual((a.price, a.vol_5m, a.vol_1h, a.buys_5m, a.sells_5m), (1.05, 1_600, 19_000, 30, 9))
        self.assertEqual((a.liquidity_usd, a.pair, a.mcap), (90_000, "PA", 1_050_000))   # liquidity, pool: DexScreener
        self.assertEqual(jv["B"].price, 1.0)                                   # Jupiter didn't return B: DexScreener's
        self.assertEqual(f.health()["jupiter_missing"], 1)

    def test_no_jupiter_calls_unless_a_lane_wants_them(self):
        f = self.feed({"dexscreener"})
        asyncio.run(f.step(1_000.0))
        self.assertEqual(f.jup.calls, 0)
        self.assertNotIn("jupiter", f.by_source)

    def test_unknown_source_refused(self):
        from nightshift.engine import Lane, run_lanes
        cfg = load_config(ROOT / "config/live.toml", {"run": {"prices": "birdeye"}})
        with self.assertRaises(ValueError):
            asyncio.run(run_lanes([Lane("x", "x", cfg, Logger(None))], feed=self.feed({"dexscreener"})))


def clean_snap(mint="M", price=1.0, t=0.0, liq=80_000, **kw):
    base = dict(lp_locked_pct=100, lp_lock_days=9999, dev_wallet_pct=0, top10_pct=10, mint_revoked=True,
                freeze_revoked=True, rugcheck_score=1, insider_pct=0, holders=1000, rugged=False, dev_sold_pct_15m=0)
    base.update(kw)
    return Snapshot("$" + mint, mint, "P", t, price, liq, 9_000, 20_000, 80, 40, 120, **base)


class TestConfirmationEntry(unittest.TestCase):
    """Found in the live test: both trades bought the top of the spike. Confirmation waits for the move to hold."""

    def engine(self, **exec_over):
        from nightshift.engine import Engine
        from nightshift.models import Flag
        cfg = load_config(ROOT / "config/live.toml", {"exec": {"latency_ticks": 0, "confirm_polls": 2,
                                                               "confirm_max_dip_pct": 2.0, "confirm_window_polls": 4,
                                                               **exec_over}})
        eng = Engine(cfg, None, Logger(None))
        s0 = clean_snap(price=1.0, t=0.0)
        asyncio.run(eng._consider(0.0, Flag(s0, ["spike"], "spike 3.5×", "spike 3.5×", 0.6, vol_pct=6.0)))
        return eng

    def steps(self, eng, prices):
        for i, p in enumerate(prices, 1):
            asyncio.run(eng.step(15.0 * i, [clean_snap(price=p, t=15.0 * i)] if p else []))

    def test_buys_after_the_move_holds(self):
        eng = self.engine()
        self.assertIn("M", eng.armed)
        self.assertEqual(len(eng.exec.positions), 0)                      # not on the signal poll
        self.steps(eng, [1.01])
        self.assertEqual(len(eng.exec.positions), 0)                      # held 1 of 2 polls
        self.steps(eng, [1.015])
        self.assertEqual(len(eng.exec.positions), 1)
        self.assertTrue(any(e["e"] == "confirm" for e in eng.log.events))

    def test_fade_cancels(self):
        eng = self.engine()
        self.steps(eng, [0.97])                                           # -3% < -2% max dip
        self.assertEqual((len(eng.armed), len(eng.exec.positions)), (0, 0))
        self.assertIn("faded", [e for e in eng.log.events if e["e"] == "skip"][-1]["reason"])

    def test_falling_on_the_buying_poll_waits_then_times_out(self):
        eng = self.engine()
        self.steps(eng, [1.02, 1.01, 1.005, 1.0])                         # holds, but drifting down every poll
        self.assertEqual(len(eng.exec.positions), 0)
        self.assertIn("no confirmation", [e for e in eng.log.events if e["e"] == "skip"][-1]["reason"])

    def test_armed_signal_reserves_a_slot(self):
        eng = self.engine()
        self.assertLess(eng.free_cash(), eng.equity.closed)


class TestEntrySignals(unittest.TestCase):
    """From the overnight tapes: breakouts and spikes after the price already ran had no edge; flushes did."""

    def scan(self, prices, step_s=15.0, **cfg):
        sc = Scanner(ScannerCfg(**cfg))
        for i, p in enumerate(prices):
            sc.observe([clean_snap(price=p, t=i * step_s)])
        return sc, sc.flag([clean_snap(price=prices[-1], t=(len(prices) - 1) * step_s)], set())

    def test_spike_after_the_run_up_is_ignored(self):
        flat = [1.0] * 40
        _, flags = self.scan(flat, max_run_up_pct=3)
        self.assertIn("spike", flags[0].kinds)
        _, flags = self.scan(flat + [1.02, 1.05, 1.08], max_run_up_pct=3, enable_breakout=False)
        self.assertEqual(flags, [])                                       # +8% in 5 min: too late

    def test_breakout_can_be_switched_off(self):
        rising = [1.0] * 150 + [1.1]
        _, flags = self.scan(rising, min_vol_spike=1e9)
        self.assertEqual(flags[0].kinds, ["breakout"])
        _, flags = self.scan(rising, min_vol_spike=1e9, enable_breakout=False)
        self.assertEqual(flags, [])

    def test_dip_needs_a_flush_in_a_falling_token(self):
        quiet = dict(min_vol_spike=1e9, enable_breakout=False, enable_dip=True, dip_min_pct=6)
        down = [1.10] * 200 + [1.0] * 40 + [0.95, 0.92]                  # down on the hour, -8% from the 10m high
        sc, flags = self.scan(down, **quiet)
        self.assertEqual(flags[0].kinds, ["dip"])
        self.assertIn("flush 8%", flags[0].reason)
        self.assertGreaterEqual(len(sc.history["M"]), 240)                 # history covers the hour
        up = [0.80] * 200 + [1.0] * 40 + [0.95, 0.92]                     # same flush, but up on the hour
        _, flags = self.scan(up, **quiet)
        self.assertEqual(flags, [])
        _, flags = self.scan([1.10] * 200 + [1.0] * 42, **quiet)          # no flush
        self.assertEqual(flags, [])


class TestBreadth(unittest.TestCase):
    def test_risk_off_vetoes_new_longs(self):
        from nightshift.engine import Engine
        from nightshift.models import Flag
        cfg = load_config(ROOT / "config/live.toml", {"risk": {"breadth_min_up": 0.45, "breadth_window_min": 30,
                                                               "breadth_min_tokens": 8},
                                                      "scanner": {"min_vol_spike": 1e9, "breakout_min_spike": 1e9},
                                                      "exec": {"latency_ticks": 0}})
        eng = Engine(cfg, None, Logger(None))
        mints = [f"T{i}" for i in range(10)]
        for step in range(0, 31):                                        # 30 min: 3 tokens rise, 7 fall
            t = step * 60.0
            snaps = [clean_snap(m, price=(1 + 0.004 * step) if i < 3 else (1 - 0.004 * step), t=t)
                     for i, m in enumerate(mints)]
            asyncio.run(eng.step(t, snaps))
        self.assertIsNotNone(eng.risk_off)
        self.assertIn("30% of 10 liquid tokens up", eng.risk_off)
        f = Flag(clean_snap("NEW", t=1800.0), ["spike"], "spike 4×", "spike 4×", 0.6, vol_pct=6.0)
        asyncio.run(eng._consider(1800.0, f))
        self.assertEqual(len(eng.exec.positions) + len(eng.armed), 0)
        self.assertIn("risk-off", [e for e in eng.log.events if e["e"] == "skip"][-1]["reason"])
        self.assertTrue(any(e["e"] == "regime" for e in eng.log.events))


class TestWatchListAndReplay(unittest.TestCase):
    def test_rediscovered_tokens_are_not_evicted(self):
        from nightshift.feeds.live import LiveFeed

        class Gt:
            def __init__(self):
                self.round = 0

            async def get_json(self, url, retries=3):
                self.round += 1
                ids = ["Trend"] + [f"New{self.round}_{i}" for i in range(3)]      # "Trend" listed every round
                return {"data": [{"relationships": {"base_token": {"data": {"id": f"solana_{m}"}},
                                                    "quote_token": {"data": {"id": "solana_x"}}}} for m in ids]}

        async def go():
            f = LiveFeed(max_watch=5)
            f.gt, f.ds_profiles = Gt(), TestFeedResilience.Client(doc=[])
            for _ in range(4):
                await f._discover()
            return f
        f = asyncio.run(go())
        self.assertIn("Trend", f.watch)                                   # first seen earliest, still kept
        self.assertEqual(len(f.watch), 5)

    def test_replay_missing_token_is_not_a_rug(self):
        from nightshift.replay import load_tape, replay
        rug = {"M": {"history": [{"fetched_at": 0.0, **{k: v for k, v in clean_snap().__dict__.items()
                     if k in ("lp_locked_pct", "lp_lock_days", "dev_wallet_pct", "top10_pct", "mint_revoked",
                              "freeze_revoked", "rugcheck_score", "insider_pct", "holders", "rugged",
                              "dev_sold_pct_15m")}}]}}               # a point-in-time report, fetched before the tape
        with tempfile.TemporaryDirectory() as d:
            tape = Path(d) / "t.jsonl"
            rows = []
            for i in range(80):                                          # 20 min of polls; M missing after poll 50
                t = 1000.0 + 15 * i
                price = 1.0 + (0.02 if i >= 40 else 0.0) + 0.001 * (i % 2)
                vol5 = 30_000 if i >= 40 else 3_000
                if i < 50:
                    rows.append({"t": t, "mint": "M", "sym": "$M", "p": price, "liq": 80_000, "v5": vol5,
                                 "v1h": 36_000, "b": 90, "s": 30, "age": 120})
                rows.append({"t": t, "mint": "Z", "sym": "$Z", "p": 1.0, "liq": 80_000, "v5": 1000, "v1h": 36_000,
                             "b": 10, "s": 10, "age": 120})
            tape.write_text("\n".join(json.dumps(r) for r in rows))
            cfg = load_config(ROOT / "config/live.toml", {"run": {"start_balance": 100, "feed": "live"},
                                                          "scanner": {"min_txns_5m": 10}})
            res = replay(cfg, [load_tape(tape)], rug)
        self.assertGreaterEqual(res["trades"], 1)
        self.assertGreater(min(e["pnl_pct"] for e in res["trade_list"]), -50)   # not booked as a -100% rug


class TestVanishGrace(unittest.TestCase):
    """A feed gap must not dump a position; a pair gone for good must. 12 Nov: three failed DexScreener polls sold
    every open position in 12 lanes as "liquidity pulled", and the exits booked 5% of 5% of the last price."""

    def _engine(self, feed=None):
        from nightshift.engine import Engine
        cfg = load_config(ROOT / "config/live.toml", {"exec": {"latency_ticks": 0}})
        eng = Engine(cfg, feed, Logger(None))
        s = Snapshot("$X", "X", "P", 0.0, 1.0, 80_000, 5_000, 20_000, 80, 40, 120)
        r = eng.exec.enter(s, SizeDecision(True, usd=5, pct=5), "test", 15, 10)
        self.assertTrue(r.ok)
        return eng, r.position

    @staticmethod
    def _others(n, t, with_x=False):
        quiet = [Snapshot(f"$O{i}", f"O{i}", "P", t, 1.0, 80_000, 0, 20_000, 0, 0, 120) for i in range(n)]
        return ([Snapshot("$X", "X", "P", t, 1.0, 80_000, 5_000, 20_000, 80, 40, 120)] if with_x else []) + quiet

    def test_missing_pair_needs_more_than_grace_polls(self):
        eng, p = self._engine()
        for i in (1, 2, 3):                                  # 2 grace polls, then "pulled?" asked once: not yet
            asyncio.run(eng.step(15.0 * i, []))
            self.assertEqual(len(eng.exec.positions), 1, f"sold after {i} missed polls")
            self.assertEqual(p.last_price, 1.0)              # mark not wiped by the missing data
        asyncio.run(eng.step(60.0, []))                      # the 4th: gone, on two healthy polls in a row
        self.assertEqual(len(eng.exec.positions), 0)
        exit_ev = [e for e in eng.log.events if e["e"] == "exit"][0]
        self.assertTrue(exit_ev["reason"].startswith("liquidity pulled"))
        self.assertAlmostEqual(exit_ev["mid"], 0.05)         # 5% of the last real price, not 5% of 5%

    def test_a_failed_price_call_is_a_gap_not_a_rug(self):
        import types
        feed = types.SimpleNamespace(unfetched={"X"})        # the feed's price call for X's batch raised
        eng, p = self._engine(feed)
        for i in range(1, 9):                                # two minutes of failed calls
            asyncio.run(eng.step(15.0 * i, []))
        self.assertEqual(len(eng.exec.positions), 1)
        self.assertEqual(p.last_price, 1.0)
        feed.unfetched = set()                               # the calls work again, and the pair is really gone
        for i in range(9, 13):
            asyncio.run(eng.step(15.0 * i, []))
        self.assertEqual(len(eng.exec.positions), 0)

    def test_a_poll_that_loses_most_of_the_market_is_a_gap(self):
        eng, p = self._engine()
        asyncio.run(eng.step(15.0, self._others(9, 15.0, with_x=True)))        # a healthy poll: 10 tokens
        for i in range(2, 10):                               # polls with 2 of the 10: the feed is broken, not X
            asyncio.run(eng.step(15.0 * i, self._others(2, 15.0 * i)))
        self.assertEqual(len(eng.exec.positions), 1)
        self.assertEqual(p.last_price, 1.0)
        for i in range(10, 14):                              # healthy polls (9 of 10) without X: really gone
            asyncio.run(eng.step(15.0 * i, self._others(9, 15.0 * i)))
        self.assertEqual(len(eng.exec.positions), 0)

    def test_one_low_liquidity_poll_doesnt_sell(self):
        from nightshift.agents.executor import PaperExecutor
        ex = PaperExecutor(load_config(ROOT / "config/live.toml").exec)       # liquidity_pull_exit_pct = 30
        s = Snapshot("$X", "X", "P", 0.0, 1.0, 80_000, 5_000, 20_000, 80, 40, 120)
        self.assertTrue(ex.enter(s, SizeDecision(True, usd=5, pct=5), "test", 15, 10).ok)
        low = lambda t: {"X": Snapshot("$X", "X", "P", t, 1.0, 20_000, 5_000, 20_000, 80, 40, 120)}   # 75% gone
        back = lambda t: {"X": Snapshot("$X", "X", "P", t, 1.0, 80_000, 5_000, 20_000, 80, 40, 120)}
        self.assertEqual(ex.check_exits(low(15.0), 15.0), [])             # one bad value
        self.assertEqual(ex.check_exits(back(30.0), 30.0), [])            # it came back: forgotten
        self.assertEqual(ex.check_exits(low(45.0), 45.0), [])
        self.assertEqual(ex.check_exits(low(60.0), 60.0)[0][1:], ("liquidity pulled (75% gone)", 1.0))

    def test_exit_due_on_a_missed_poll_fills_at_last_price(self):
        from nightshift.engine import Engine
        eng = Engine(load_config(ROOT / "config/live.toml"), None, Logger(None))     # latency 1: fill next poll
        s = Snapshot("$X", "X", "P", 0.0, 1.0, 80_000, 5_000, 20_000, 80, 40, 120)
        self.assertTrue(eng.exec.enter(s, SizeDecision(True, usd=5, pct=5), "test", 15, 10).ok)
        asyncio.run(eng.step(15.0, [Snapshot("$X", "X", "P", 15.0, 0.8, 80_000, 5_000, 20_000, 80, 40, 120)]))
        asyncio.run(eng.step(30.0, []))                                   # stop decided, then the feed skips a poll
        exit_ev = [e for e in eng.log.events if e["e"] == "exit"][0]
        self.assertIn("stop", exit_ev["reason"])
        self.assertGreater(exit_ev["pnl_pct"], -30)                       # ~-21%, not -95% at a "rugged" price

    def test_failed_price_batch_marks_its_tokens_unfetched(self):
        async def go():
            f = TestFeedResilience().feed()
            f.ds_pairs = TestFeedResilience.Client(status=500)
            f._started, f._last_discovery, f.watch = True, 1_000.0, {"A": 0.0, "B": 0.0}
            out = await f.step(1_000.0)
            gone = set(f.unfetched)
            f.ds_pairs = TestFeedResilience.Client(doc=[])                # back up: an empty answer is a verdict
            await f.step(1_015.0)
            return out, gone, set(f.unfetched)
        out, gone, after = asyncio.run(go())
        self.assertEqual(out, [])
        self.assertEqual(gone, {"A", "B"})
        self.assertEqual(after, set())


class TestFixedTakeProfit(unittest.TestCase):
    def test_percent_target_overrides_r_multiple(self):
        from nightshift.agents.executor import PaperExecutor
        c = load_config(ROOT / "config/live.toml", {"exec": {"take_profit_pct": 30, "tp1_r": 0}}).exec
        ex = PaperExecutor(c)
        s = Snapshot("$X", "X", "P", 0.0, 1.0, 80_000, 5_000, 20_000, 80, 40, 120)
        p = ex.enter(s, SizeDecision(True, usd=5, pct=5), "test", 12, 10).position
        self.assertAlmostEqual(p.tp_price / p.entry_price, 1.30)          # not 1 + 5R x 12% = +60%
        up = Snapshot("$X", "X", "P", 60.0, p.entry_price * 1.31, 80_000, 5_000, 20_000, 80, 40, 120)
        self.assertEqual(ex.check_exits({"X": up}, 60.0)[0][1:], ("take-profit +30%", 1.0))


class TestLadder(unittest.TestCase):
    """Sell in steps: a third at +50% (the stake back), half the rest at +95%, the rest on the trailing stop."""

    def setUp(self):
        from nightshift.agents.executor import PaperExecutor
        c = load_config(ROOT / "config/live.toml", {"exec": {"ladder": [[50, 0.33], [95, 0.5]], "take_profit_pct": 0,
                                                            "take_profit_r": 99, "tp1_r": 0, "dex_fee_pct": 0,
                                                            "network_fee_usd": 0, "time_stop_min": 600}}).exec
        self.ex = PaperExecutor(c)
        s = Snapshot("$X", "X", "P", 0.0, 1.0, 10_000_000, 5_000, 20_000, 80, 40, 120)
        self.p = self.ex.enter(s, SizeDecision(True, usd=10, pct=10), "test", 30, 25).position

    def step(self, t, x):
        s = Snapshot("$X", "X", "P", t, self.p.entry_price * x, 10_000_000, 5_000, 20_000, 80, 40, 120)
        out = []
        for p, reason, frac in self.ex.check_exits({"X": s}, t):
            out.append(self.ex.close(p, s, reason, frac))
        return out

    def test_steps_then_trailing_stop(self):
        self.assertEqual(self.step(60, 1.2), [])
        x1, = self.step(120, 1.5)
        self.assertTrue(x1.partial)
        self.assertEqual(x1.reason, "ladder: 33% at +50%")
        self.assertAlmostEqual(x1.usd_out, 10 * 0.33 * 1.5, places=1)                 # ~$5: the stake back on $10
        self.assertGreater(self.p.stop_price, self.p.entry_price)                      # the rest can't lose now
        self.assertEqual(self.step(180, 1.6), [])                                      # one sale per step
        x2, = self.step(240, 1.95)
        self.assertEqual((x2.reason, self.p.steps), ("ladder: 50% at +95%", 2))
        self.assertEqual(self.step(300, 3.0), [])                                      # no steps left: rides
        x3, = self.step(360, 3.0 * 0.74)                                               # 26% off the high
        self.assertEqual(x3.reason, "trailing stop hit")
        self.assertFalse(x3.partial)
        self.assertAlmostEqual(x3.pnl_usd, 1.65 + 3.18 + 4.09, delta=0.05)          # $10 -> $4.95 + $6.53 + $7.44

    def test_up_then_dump_keeps_the_first_step(self):
        self.step(60, 1.5)
        x, = self.step(120, 0.9)                                                       # +100% never came
        self.assertEqual(x.reason, "breakeven stop hit")
        self.assertGreater(x.pnl_usd, 0)                                               # a winner, not a loss


class TestFeeTiers(unittest.TestCase):
    def test_paper_fee_follows_pool_size(self):
        from nightshift.agents.executor import dex_fee
        c = load_config(ROOT / "config/live.toml").exec
        self.assertEqual([dex_fee(c, liq) for liq in (40_000, 500_000, 3_000_000)], [1.1, 0.33, 0.1])
        c.dex_fee_tiers = []
        self.assertEqual(dex_fee(c, 3_000_000), c.dex_fee_pct)


class TestPlaybooks(unittest.TestCase):
    """One wallet, the rules picked per token: small pools get one playbook, everything else another."""
    BOOKS = [{"name": "small", "match": {"max_liq": 100_000},
              "set": ["exec.take_profit_pct=50", "exec.max_concurrent=1", "sizer.mode=fixed_pct", "sizer.fixed_pct=10",
                      "rug.max_insider_pct=12"]},
             {"name": "big", "match": {}, "set": ["exec.take_profit_pct=15"]}]

    def engine(self, books=None):
        from nightshift.engine import Engine
        cfg = load_config(ROOT / "config/live.toml", {"exec": {"latency_ticks": 0, "max_concurrent": 3},
                                                      "run": {"start_balance": 100}})
        cfg.playbook = [dict(b) for b in (books or self.BOOKS)]
        return Engine(cfg, None, Logger(None))

    def consider(self, eng, mint, liq, **kw):
        from nightshift.models import Flag
        s = clean_snap(mint=mint, liq=liq, **kw)
        asyncio.run(eng._consider(0.0, Flag(s, ["spike"], "spike 5.4×", "spike 5.4×", 0.6, vol_pct=6.0)))

    def test_each_token_gets_its_playbooks_rules(self):
        eng = self.engine()
        self.consider(eng, "A", 60_000, insider_pct=10)        # small pool: its 12% insider limit lets 10% in
        self.consider(eng, "B", 500_000)
        self.consider(eng, "C", 500_000, insider_pct=10)       # big: the live 8% limit blocks it
        pos = {p.mint: p for p in eng.exec.positions.values()}
        self.assertEqual(sorted(pos), ["A", "B"])
        self.assertEqual((pos["A"].playbook, pos["B"].playbook), ("small", "big"))
        self.assertAlmostEqual(pos["A"].tp_price / pos["A"].entry_price, 1.50)
        self.assertAlmostEqual(pos["B"].tp_price / pos["B"].entry_price, 1.15)
        self.assertAlmostEqual(pos["A"].cost_usd, 10.0, places=1)              # small: a flat 10% of $100
        self.assertTrue(pos["A"].entry_reason.startswith("small: "))
        up = {m: clean_snap(mint=m, liq=liq, price=pos[m].entry_price * 1.2, t=60.0) for m, liq in (("A", 60_000), ("B", 500_000))}
        sold = {p.mint: reason for p, reason, _ in eng.exec.check_exits(up, 60.0)}
        self.assertEqual(sold, {"B": "take-profit +15%"})                       # +20%: only big's target is hit

    def test_slots_per_playbook_and_tokens_no_playbook_fits(self):
        eng = self.engine()
        self.consider(eng, "A", 60_000)
        self.consider(eng, "D", 70_000)
        skips = [e["reason"] for e in eng.log.events if e["e"] == "skip"]
        self.assertIn("small: 1 of its positions already open", skips)
        only_small = self.engine([self.BOOKS[0]])
        self.consider(only_small, "B", 500_000)
        self.assertEqual(only_small.exec.positions, {})
        self.assertIn("no playbook fits this token", [e["reason"] for e in only_small.log.events if e["e"] == "skip"])

    def test_playbook_file_loads_and_is_checked(self):
        from nightshift.config import playbooks
        cfg = load_config(ROOT / "config/live.toml", {"run": {"playbooks": "config/playbooks.toml"}})
        names = [b["name"] for b in playbooks(cfg)]
        self.assertGreaterEqual(len(names), 2)
        cfg = load_config(ROOT / "config/live.toml")
        cfg.playbook = [{"name": "x", "match": {"max_liquidity": 1}}]
        with self.assertRaises(ValueError):
            playbooks(cfg)


class TestScaleOutOnSim(unittest.TestCase):
    """Partial exits + volatility stops through the whole engine: the books must still reconcile."""

    def test_partials_reconcile(self):
        over = {"run": {"seed": 1035}, "exec": {"stop_mode": "vol", "tp1_r": 1.0, "trail_vol_mult": 1.5,
                                                "flat_time_stop_min": 20}}
        lg = Logger(None)
        stats = asyncio.run(run_sim(load_config(ROOT / "config/nightshift.toml", over), lg))
        ev = lg.events
        exits = [e for e in ev if e["e"] == "exit"]
        self.assertTrue(any(e["e"] == "scale" for e in ev), "expected at least one scale-out")
        self.assertEqual(stats["trades"], len(exits))                  # partials are not extra trades
        self.assertAlmostEqual(stats["start"] + sum(e["pnl_usd"] for e in exits), stats["end"], delta=0.05)
        enters = {e["id"] for e in ev if e["e"] == "enter"}
        self.assertEqual(enters, {e["id"] for e in exits})

    def test_live_preset_loads(self):
        cfg = load_config(ROOT / "config/live.toml")
        self.assertEqual(cfg.exec.stop_mode, "vol")
        self.assertFalse(cfg.scanner.enable_new_pair)
        self.assertEqual(cfg.live.base, "USDC")
        self.assertFalse(cfg.scanner.enable_breakout or cfg.scanner.enable_dip)   # both failed on the tapes

    def test_run_accepts_overrides(self):
        import argparse
        from nightshift.__main__ import _cfg
        args = argparse.Namespace(cmd="run", config=None, trade="dry-run", feed=None, seed=None, speed=None,
                                  hours=None, balance=None, set=["exec.volume_fade_exit=0", "live.state_dir=state-exp"])
        cfg = _cfg(args)
        self.assertEqual(cfg.exec.volume_fade_exit, 0)
        self.assertTrue(cfg.live.state_dir.endswith("state-exp"))                 # experiments keep their own state
        self.assertEqual(cfg.exec.stop_mode, "vol")                               # everything else from live.toml


# ---------------------------------------------------------------------- fakes
class FakeChain:
    """One wallet: lamports + token balances. Jupiter orders register their effect; simulate previews it,
    execute applies it."""

    def __init__(self, owner: str, sol: float = 0.5, usdc: float = 100.0):
        self.owner = owner
        self.lamports = int(sol * LAMPORTS)
        self.tokens = {spl.USDC_MINT: int(usdc * 1e6)}
        self.accounts = {}
        self.prices = {spl.USDC_MINT: 1.0, spl.SOL_MINT: 100.0, MEME: 0.001}
        self.decimals = {spl.USDC_MINT: 6, spl.SOL_MINT: 9, MEME: 6}
        self.effects = {}
        self.no_sell = set()
        self.impact = 0.3
        self.cost = 0.01          # 1% lost to fees/impact per leg
        self.drain = None         # mint the "malicious" tx would also take
        self.fail_execute = 0
        self.closed = []

    def acct(self, mint):
        if mint not in self.accounts:
            self.accounts[mint] = str(Pubkey.new_unique())
        return self.accounts[mint]


class FakeRpc:
    url = "fake://rpc"

    def __init__(self, chain: FakeChain):
        self.c = chain

    async def balance(self, address):
        return self.c.lamports

    async def token_accounts(self, owner):
        return [{"account": self.c.acct(m), "mint": m, "raw": raw, "decimals": self.c.decimals.get(m, 6),
                 "ui": raw / 10 ** self.c.decimals.get(m, 6), "program": spl.TOKEN_PROGRAM, "state": "initialized"}
                for m, raw in self.c.tokens.items()]

    async def mint_info(self, mint):
        return spl.TOKEN_PROGRAM, self.c.decimals[mint]

    async def simulate(self, tx_b64, accounts=None):
        eff = self.c.effects[tx_b64]
        post_tokens = dict(self.c.tokens)
        for m, d in eff["tokens"].items():
            post_tokens[m] = post_tokens.get(m, 0) + d
        if self.c.drain:
            post_tokens[self.c.drain] = 0
        by_acct = {self.c.acct(m): raw for m, raw in post_tokens.items()}
        out = []
        for a in accounts or []:
            if a == self.c.owner:
                out.append({"lamports": self.c.lamports + eff["lamports"]})
            else:
                data = bytes(64) + struct.pack("<Q", by_acct.get(a, 0)) + bytes(93)
                out.append({"lamports": 2_039_280, "data": [base64.b64encode(data).decode(), "base64"]})
        return {"err": None, "accounts": out, "unitsConsumed": 90_000}

    async def latest_blockhash(self):
        return str(Hash.default()), 10**9

    async def send(self, tx_b64):
        return "closesig"

    async def confirm(self, sig, last_valid, timeout_s=90):
        return {"confirmationStatus": "confirmed"}

    async def account_exists(self, address):
        return False


class FakeJupiter:
    keyed = False

    def __init__(self, chain: FakeChain):
        self.c = chain
        self.n = 0
        self.orders = {}

    async def prices(self, mints):
        return {m: self.c.prices[m] for m in mints if m in self.c.prices}

    async def order(self, input_mint, output_mint, amount, taker=None, slippage_bps=None, priority_cap_lamports=None):
        if input_mint in self.c.no_sell:
            return {"outAmount": "0", "transaction": "" if taker else None, "errorCode": 3}
        usd = amount / 10 ** self.c.decimals[input_mint] * self.c.prices[input_mint]
        out = int(usd * (1 - self.c.cost) / self.c.prices[output_mint] * 10 ** self.c.decimals[output_mint])
        self.n += 1
        o = {"inAmount": str(amount), "outAmount": str(out), "priceImpact": self.c.impact, "feeBps": 10,
             "signatureFeeLamports": 5000, "prioritizationFeeLamports": 10000, "requestId": f"r{self.n}",
             "router": "metis", "transaction": None}
        if taker:
            payer = Pubkey.from_string(taker)
            msg = MessageV0.try_compile(payer, [transfer(TransferParams(from_pubkey=payer, to_pubkey=payer,
                                                                         lamports=self.n))], [], Hash.default())
            tx = base64.b64encode(bytes(VersionedTransaction.populate(msg, [Signature.default()]))).decode()
            o["transaction"] = tx
            eff = {"tokens": {input_mint: -amount, output_mint: out}, "lamports": -15000}
            self.c.effects[tx] = eff
            self.orders[o["requestId"]] = eff
        return o

    async def execute(self, signed, request_id):
        tx = VersionedTransaction.from_bytes(base64.b64decode(signed))
        assert tx.signatures[0] != Signature.default(), "not signed"
        assert all(tx.verify_with_results()), "bad signature"
        if self.c.fail_execute:
            self.c.fail_execute -= 1
            return {"status": "Failed", "code": -1000, "error": "failed to land"}
        eff = self.orders[request_id]
        for m, d in eff["tokens"].items():
            self.c.tokens[m] = self.c.tokens.get(m, 0) + d
        self.c.lamports += eff["lamports"]
        (i, di), (o, do) = sorted(eff["tokens"].items(), key=lambda kv: kv[1])
        return {"status": "Success", "signature": f"sig{request_id}", "code": 0,
                "totalInputAmount": str(-di), "totalOutputAmount": str(do)}


def meme_snap(price=0.001, liq=80_000, t=0.0, pair="P"):
    return Snapshot("$MEME", MEME, pair, t, price, liq, 5_000, 20_000, 80, 40, 120, decimals=6,
                    token_program=spl.TOKEN_PROGRAM) if HAVE_LIVE else None


@unittest.skipUnless(HAVE_LIVE, "live dependencies not installed")
class TestKeystore(unittest.TestCase):
    def test_round_trip_and_permissions(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "w" / "wallet.json"
            kp = Keypair()
            addr = keystore.save(path, kp, "correct horse battery")
            self.assertEqual(addr, str(kp.pubkey()))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(keystore.address(path), addr)
            self.assertEqual(bytes(keystore.load(path, "correct horse battery")), bytes(kp))
            self.assertNotIn(str(kp), path.read_text())                       # secret not in clear
            with self.assertRaises(keystore.KeystoreError):
                keystore.load(path, "wrong passphrase!!")
            with self.assertRaises(keystore.KeystoreError):
                keystore.save(path, Keypair(), "another passphrase")          # never overwrite
            os.chmod(path, 0o644)
            with self.assertRaises(keystore.KeystoreError):
                keystore.address(path)                                        # refuses a world-readable file

    def test_parse_secret_formats(self):
        kp = Keypair()
        self.assertEqual(keystore.parse_secret(str(kp)).pubkey(), kp.pubkey())                  # Phantom base58
        self.assertEqual(keystore.parse_secret(json.dumps(list(bytes(kp)))).pubkey(), kp.pubkey())   # solana-keygen
        with self.assertRaises(keystore.KeystoreError):
            keystore.parse_secret("abandon " * 11 + "about")                                   # seed phrase refused
        with self.assertRaises(keystore.KeystoreError):
            keystore.parse_secret("not a key")

    def test_short_passphrase_refused(self):
        with tempfile.TemporaryDirectory() as d, self.assertRaises(keystore.KeystoreError):
            keystore.save(Path(d) / "w.json", Keypair(), "short")


@unittest.skipUnless(HAVE_LIVE, "live dependencies not installed")
class TestSigning(unittest.TestCase):
    def _tx(self, payer, extra_signer=None):
        ixs = [transfer(TransferParams(from_pubkey=payer, to_pubkey=payer, lamports=1))]
        if extra_signer:
            ixs.append(Instruction(Pubkey.from_string(spl.SYSTEM_PROGRAM), b"",
                                   [AccountMeta(extra_signer, True, False)]))
        msg = MessageV0.try_compile(payer, ixs, [], Hash.default())
        n = msg.header.num_required_signatures
        return base64.b64encode(bytes(VersionedTransaction.populate(msg, [Signature.default()] * n))).decode()

    def test_signs_own_slot_only(self):
        me, maker = Keypair(), Keypair()
        signed = jupiter.sign(self._tx(me.pubkey(), maker.pubkey()), me, str(me.pubkey()))
        tx = VersionedTransaction.from_bytes(base64.b64decode(signed))
        self.assertEqual(len(tx.signatures), 2)
        self.assertEqual(tx.verify_with_results()[0], True)
        self.assertEqual(tx.signatures[1], Signature.default())     # left for the RFQ maker

    def test_refuses_foreign_fee_payer(self):
        me, other = Keypair(), Keypair()
        with self.assertRaises(jupiter.JupiterError):
            jupiter.sign(self._tx(other.pubkey()), me, str(me.pubkey()))


@unittest.skipUnless(HAVE_LIVE, "live dependencies not installed")
class TestJupiterApiKey(unittest.TestCase):
    def test_env_then_jup_cli_settings(self):
        with tempfile.TemporaryDirectory() as d:
            settings = Path(d) / "settings.json"
            old = os.environ.pop(jupiter.API_KEY_ENV, None)
            try:
                self.assertEqual(jupiter.find_api_key(settings), (None, "none"))          # nothing set
                settings.write_text(json.dumps({"activeKey": "default", "apiKey": "from-cli"}))
                key, src = jupiter.find_api_key(settings)
                self.assertEqual(key, "from-cli")
                self.assertIn("jup CLI", src)
                os.environ[jupiter.API_KEY_ENV] = "from-env"
                self.assertEqual(jupiter.find_api_key(settings)[0], "from-env")           # env wins
                settings.write_text("not json")
                del os.environ[jupiter.API_KEY_ENV]
                self.assertEqual(jupiter.find_api_key(settings), (None, "none"))
            finally:
                os.environ.pop(jupiter.API_KEY_ENV, None)
                if old is not None:
                    os.environ[jupiter.API_KEY_ENV] = old

    def test_orders_exclude_rfq(self):
        """JupiterZ orders have the market maker as fee payer, which sign() refuses: never ask for them."""
        urls = []

        class Http:
            async def get_json(self, url, retries=3):
                urls.append(url)
                return {"outAmount": "1"}

        j = jupiter.Jupiter(api_key="k")
        j.http = Http()
        asyncio.run(j.order("A", "B", 5, taker="me"))
        self.assertIn("excludeRouters=jupiterz", urls[-1])
        j.exclude_routers = ()
        asyncio.run(j.order("A", "B", 5))
        self.assertNotIn("excludeRouters", urls[-1])

    def test_rate_follows_key(self):
        self.assertAlmostEqual(jupiter.Jupiter(api_key="k").http.min_interval, 60 / 55)
        self.assertAlmostEqual(jupiter.Jupiter(api_key="k", per_minute=550).http.min_interval, 60 / 550)


@unittest.skipUnless(HAVE_LIVE, "live dependencies not installed")
class TestRpcSettings(unittest.TestCase):
    def test_url_resolution_and_pacing(self):
        from nightshift.chain.rpc import RPC_ENV, Rpc, redact, rpc_url
        fallback = "https://api.mainnet-beta.solana.com"
        with tempfile.TemporaryDirectory() as d:
            settings = Path(d) / "settings.json"
            old = os.environ.pop(RPC_ENV, None)
            try:
                self.assertEqual(rpc_url(fallback, settings), fallback)                    # nothing set
                settings.write_text(json.dumps({"rpc_url": "https://rpc.example/?api-key=SECRET"}))
                self.assertEqual(rpc_url(fallback, settings), "https://rpc.example/?api-key=SECRET")
                os.environ[RPC_ENV] = "https://env.example/"
                self.assertEqual(rpc_url(fallback, settings), "https://env.example/")      # env wins
            finally:
                os.environ.pop(RPC_ENV, None)
                if old is not None:
                    os.environ[RPC_ENV] = old
        self.assertNotIn("SECRET", redact("https://rpc.example/?api-key=SECRET"))
        self.assertAlmostEqual(Rpc(fallback).http.min_interval, 60 / 100)
        self.assertAlmostEqual(Rpc("https://mainnet.helius-rpc.com/?api-key=x").http.min_interval, 60 / 300)
        self.assertAlmostEqual(Rpc("https://x/", per_minute=1200).http.min_interval, 60 / 1200)


@unittest.skipUnless(HAVE_LIVE, "live dependencies not installed")
class TestSplInstructions(unittest.TestCase):
    def test_layouts(self):
        a, b, m = Pubkey.new_unique(), Pubkey.new_unique(), Pubkey.new_unique()
        ix = spl.transfer_checked(a, m, b, a, 1_500_000, 6)
        self.assertEqual(bytes(ix.data), bytes([12]) + struct.pack("<QB", 1_500_000, 6))
        self.assertEqual(bytes(spl.close_account(a, b, a).data), bytes([9]))
        c = spl.create_ata_idempotent(a, b, m, spl.TOKEN_2022_PROGRAM)
        self.assertEqual(bytes(c.data), bytes([1]))
        self.assertEqual(c.accounts[1].pubkey, spl.ata(b, m, spl.TOKEN_2022_PROGRAM))
        self.assertNotEqual(spl.ata(b, m, spl.TOKEN_PROGRAM), spl.ata(b, m, spl.TOKEN_2022_PROGRAM))

    def test_known_usdc_ata(self):
        # the canonical derivation for wallet 11111111111111111111111111111111 isn't special; just check stability
        owner = Pubkey.from_string("9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM")
        self.assertEqual(spl.ata(owner, spl.USDC_MINT), spl.ata(str(owner), spl.USDC_MINT))


@unittest.skipUnless(HAVE_LIVE, "live dependencies not installed")
class TestGuard(unittest.TestCase):
    def setUp(self):
        self.kp = Keypair()
        self.chain = FakeChain(str(self.kp.pubkey()))
        self.chain.tokens["OtherMint"] = 5_000
        self.rpc, self.jup = FakeRpc(self.chain), FakeJupiter(self.chain)

    def _check(self, allowed_raw):
        async def go():
            o = await self.jup.order(spl.USDC_MINT, MEME, 10_000_000, taker=self.chain.owner)
            accts = await self.rpc.token_accounts(self.chain.owner)
            allowed = {a["account"]: allowed_raw for a in accts if a["mint"] == spl.USDC_MINT}
            return await guard_swap(self.rpc, o["transaction"], self.chain.owner, accts, allowed, 10_000_000)
        return run(go())

    def test_normal_swap_passes(self):
        ok, note = self._check(10_000_000)
        self.assertTrue(ok, note)

    def test_overspend_blocked(self):
        ok, note = self._check(5_000_000)
        self.assertFalse(ok)

    def test_drain_of_other_token_blocked(self):
        self.chain.drain = "OtherMint"
        ok, note = self._check(10_000_000)
        self.assertFalse(ok)
        self.assertIn("not part of this trade", note)


@unittest.skipUnless(HAVE_LIVE, "live dependencies not installed")
class TestSendPlan(unittest.TestCase):
    def setUp(self):
        self.kp = Keypair()
        self.me = str(self.kp.pubkey())
        self.rpc = FakeRpc(FakeChain(self.me, sol=1.0, usdc=50))

    def test_rejects_bad_recipients(self):
        for to in ("nope", self.me, spl.USDC_MINT, spl.TOKEN_PROGRAM):
            with self.assertRaises(xfer.SendError):
                run(xfer.plan(self.rpc, self.me, to, "0.1", "SOL"))

    def test_sol_send_checks(self):
        to = str(Keypair().pubkey())
        p = run(xfer.plan(self.rpc, self.me, to, "0.25", "SOL"))
        self.assertEqual(p.raw, 250_000_000)
        with self.assertRaises(xfer.SendError):
            run(xfer.plan(self.rpc, self.me, to, "5", "SOL"))           # more than we have
        with self.assertRaises(xfer.SendError):
            run(xfer.plan(self.rpc, self.me, to, "0.0001", "SOL"))      # below rent-exempt for a new wallet
        mx = run(xfer.plan(self.rpc, self.me, to, "max", "SOL"))
        self.assertEqual(mx.raw + mx.fee_lamports, LAMPORTS)

    def test_usdc_send_creates_their_account(self):
        to = str(Keypair().pubkey())
        p = run(xfer.plan(self.rpc, self.me, to, "12.5", "USDC"))
        self.assertEqual((p.raw, p.decimals, p.creates_account), (12_500_000, 6, True))
        ix = p.instructions[-1]
        self.assertEqual(bytes(ix.data)[0], 12)                         # TransferChecked
        self.assertEqual(ix.accounts[2].pubkey, spl.ata(to, spl.USDC_MINT))
        tx = xfer.compile_tx(self.kp.pubkey(), p.instructions, str(Hash.default()), self.kp)
        self.assertTrue(all(tx.verify_with_results()))


@unittest.skipUnless(HAVE_LIVE, "live dependencies not installed")
class TestConsoleSend(unittest.TestCase):
    """Sending from the console: passphrase every time, typed confirmation, lockout, never logs the passphrase."""

    class Rpc:
        url = "fake://rpc"

        def __init__(self):
            self.sent = []

        async def balance(self, a):
            return 2 * LAMPORTS

        async def account_exists(self, a):
            return True

        async def latest_blockhash(self):
            return str(Hash.default()), 10 ** 9

        async def simulate(self, tx_b64, accounts=None):
            return {"err": None, "unitsConsumed": 450}

        async def send(self, tx_b64):
            tx = VersionedTransaction.from_bytes(base64.b64decode(tx_b64))
            assert all(tx.verify_with_results())
            self.sent.append(tx_b64)
            return "SIG123"

        async def confirm(self, sig, last_valid, timeout_s=90):
            return {"confirmationStatus": "confirmed"}

    def setUp(self):
        from nightshift.wallet_console import ConsoleWallet
        self.tmp = tempfile.TemporaryDirectory()
        path = Path(self.tmp.name) / "wallet.json"
        keystore.save(path, Keypair(), "correct horse battery")
        cfg = load_config(ROOT / "config/live.toml", {"live": {"keystore": str(path)}})
        self.w = ConsoleWallet(cfg)
        self.rpc = self.Rpc()
        self.w._rpc = lambda: self.rpc
        self.to = str(Keypair().pubkey())

    def tearDown(self):
        self.tmp.cleanup()

    def test_preview_then_send(self):
        p = run(self.w.preview(self.to, "0.5", "SOL"))
        self.assertEqual((p["amount"], p["symbol"]), (0.5, "SOL"))
        res = run(self.w.send(self.to, "0.5", "SOL", "correct horse battery", self.to[:4]))
        self.assertEqual(res["signature"], "SIG123")
        self.assertEqual(len(self.rpc.sent), 1)

    def test_confirmation_and_passphrase_required(self):
        with self.assertRaises(xfer.SendError):
            run(self.w.send(self.to, "0.5", "SOL", "correct horse battery", "nope"))
        for i in range(5):
            with self.assertRaises(xfer.SendError):
                run(self.w.send(self.to, "0.5", "SOL", "wrong passphrase!!", self.to[:4]))
        with self.assertRaises(xfer.SendError) as e:                   # locked even with the right one now
            run(self.w.send(self.to, "0.5", "SOL", "correct horse battery", self.to[:4]))
        self.assertIn("locked", str(e.exception))
        self.assertEqual(self.rpc.sent, [])

    def test_server_endpoints(self):
        from tests.test_server import free_port, request
        from nightshift.server import serve

        async def go():
            port = free_port()
            lg = Logger(None)
            server = await serve(lg, port=port, control_dir=Path(self.tmp.name), wallet=self.w)
            try:
                _, _, page = await request(port, "GET", "/")
                import re as _re
                token = _re.search(rb'name="ns-token" content="([^"]*)"', page).group(1).decode()
                hdr = {"Origin": f"http://127.0.0.1:{port}", "X-NS-Token": token}
                body = json.dumps({"to": self.to, "amount": "0.25", "token": "SOL", "confirm": self.to[:4],
                                   "passphrase": "correct horse battery"}).encode()
                no_token = (await request(port, "POST", "/api/wallet/send", {"Origin": hdr["Origin"]}, body))[0]
                evil = (await request(port, "POST", "/api/wallet/send", {**hdr, "Origin": "https://evil.example"}, body))[0]
                prev = await request(port, "POST", "/api/wallet/preview", hdr, body)
                sent = await request(port, "POST", "/api/wallet/send", hdr, body)
                return page, no_token, evil, prev, sent, lg.events
            finally:
                server.close()
        page, no_token, evil, prev, sent, events = run(go())
        self.assertIn(b'name="ns-send" content="on"', page)
        self.assertEqual((no_token, evil), (403, 403))
        self.assertEqual(prev[0], 200)
        self.assertEqual(sent[0], 200)
        self.assertEqual(json.loads(sent[2])["signature"], "SIG123")
        self.assertEqual(len(self.rpc.sent), 1)                         # the two refused requests sent nothing
        logged = json.dumps(events)
        self.assertIn('"e": "send"', logged)
        self.assertNotIn("correct horse battery", logged)             # never log the passphrase


@unittest.skipUnless(HAVE_LIVE, "live dependencies not installed")
class TestLiveExecutor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = load_config(ROOT / "config/live.toml", {"live": {"state_dir": self.tmp.name, "reclaim_rent": False}})
        self.kp = Keypair()
        self.chain = FakeChain(str(self.kp.pubkey()), sol=0.5, usdc=100)

    def tearDown(self):
        self.tmp.cleanup()

    def ex(self, mode="real"):
        return LiveExecutor(self.cfg, self.kp, mode, rpc=FakeRpc(self.chain), jup=FakeJupiter(self.chain))

    def test_router_real_money_round_trip(self):
        """The shipped playbooks in a real session (fake chain): a small pool goes to `wild`, sells a third at +50%,
        half the rest at +95%, the rest on the trailing stop; the wallet ends with no tokens and more USDC."""
        from nightshift.engine import Engine
        from nightshift.models import Flag
        cfg = load_config(ROOT / "config/live.toml", {
            "run": {"playbooks": "config/playbooks.toml", "start_balance": 100}, "exec": {"max_concurrent": 5},
            "live": {"state_dir": self.tmp.name, "reclaim_rent": False}})

        def snap(price, t):
            return clean_snap(mint=MEME, price=price, t=t, liq=80_000, decimals=6, token_program=spl.TOKEN_PROGRAM)

        async def go():
            ex = LiveExecutor(cfg, self.kp, "real", rpc=FakeRpc(self.chain), jup=FakeJupiter(self.chain))
            await ex.connect()
            eng = Engine(cfg, None, Logger(None), executor=ex)
            s = snap(0.001, 0.0)
            await eng._consider(0.0, Flag(s, ["spike"], "spike 5.4×", "spike 5.4×", 0.6, vol_pct=6.0))
            p, = ex.positions.values()
            self.assertEqual(p.playbook, "wild")
            self.assertAlmostEqual(p.cost_usd, 10.0, delta=0.2)                 # a flat 10% of the wallet
            for i, price in enumerate((0.0016, 0.0016, 0.0021, 0.0021, 0.0012, 0.0012)):
                self.chain.prices[MEME] = price
                await eng.step(15.0 * (i + 1), [snap(price, 15.0 * (i + 1))])
            return eng
        eng = run(go())
        kinds = [(e["e"], e.get("reason", "")) for e in eng.log.events if e["e"] in ("scale", "exit")]
        self.assertEqual([k for k, _ in kinds], ["scale", "scale", "exit"], kinds)
        self.assertTrue(kinds[0][1].startswith("ladder:") and kinds[1][1].startswith("ladder:"), kinds)
        self.assertEqual(eng.exec.positions, {})
        self.assertEqual(self.chain.tokens[MEME], 0)                             # nothing left behind
        self.assertGreater(self.chain.tokens[spl.USDC_MINT], 100_000_000)

    def test_dry_run_restart_counts_kept_positions_once(self):
        """29 Oct: after a restart a lane with $30 of kept paper positions showed $129.97 to start. They were bought
        out of the same paper balance, so the balance is still the start."""
        async def go():
            self.chain.tokens[spl.USDC_MINT] = 0                                 # the never-funded test wallet
            ex = self.ex("dry-run")
            await ex.connect()
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "spike", 30, 30)
            self.assertTrue(r.ok, r.reason)
            again = self.ex("dry-run")
            await again.connect()
            self.assertEqual(len(again.positions), 1)
            return again.start_equity
        self.assertAlmostEqual(run(go()), self.cfg.run.start_balance)

    def test_reclaim_closes_empty_route_accounts(self):
        """A multi-hop route can leave an empty account for the token in between: close it with the sold one,
        never the base, wrapped SOL or a token with an open position."""
        from unittest import mock
        closed = []

        async def close(rpc, kp, account, program):
            closed.append(account)

        async def go():
            ex = self.ex()
            await ex.connect()
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "spike", 30, 30)
            self.assertTrue(r.ok, r.reason)
            for m in (MEME, spl.USDC_MINT, spl.SOL_MINT, "HopMint", "SoldMint"):
                self.chain.tokens[m] = 0
            with mock.patch("nightshift.agents.live_executor.close_empty_account", close), \
                    mock.patch("nightshift.agents.live_executor.asyncio.sleep", mock.AsyncMock()):
                await ex._reclaim("SoldMint")
        run(go())
        self.assertEqual(sorted(closed), sorted([self.chain.acct("HopMint"), self.chain.acct("SoldMint")]))

    def test_playbook_survives_a_restart(self):
        import copy
        async def go():
            wild = copy.deepcopy(self.cfg.exec)
            wild.take_profit_pct = 50
            ex = self.ex()
            ex.books = {"wild": wild}
            await ex.connect()
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "wild: spike", 30, 30, playbook="wild")
            self.assertTrue(r.ok, r.reason)
            self.assertAlmostEqual(r.position.tp_price / r.position.entry_price, 1.5)
            again = self.ex()
            again.books = {"wild": wild}
            await again.connect()
            p, = again.positions.values()
            self.assertEqual(p.playbook, "wild")                               # sold by the wild rules after a restart
            self.assertIs(again.cfg_for(p), wild)
        run(go())

    def test_round_trip_with_scale_out(self):
        async def go():
            ex = self.ex()
            s = await ex.connect()
            self.assertEqual(s["start_equity"], 100.0)
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "spike", 15, 10)
            self.assertTrue(r.ok, r.reason)
            p = r.position
            self.assertEqual(p.raw_qty, self.chain.tokens[MEME])
            self.assertEqual(self.chain.tokens[spl.USDC_MINT], 90_000_000)
            self.assertTrue(json.loads(ex.state_path.read_text())["positions"])
            self.chain.prices[MEME] = 0.0013
            x1 = await ex.aclose(p, meme_snap(0.0013), "scale out 50% at 1R", 0.5)
            self.assertTrue(x1.partial)
            self.assertGreater(p.stop_price, p.entry_price)             # stop moved to breakeven+
            x2 = await ex.aclose(p, meme_snap(0.0013), "trailing stop hit")
            self.assertFalse(x2.partial)
            self.assertNotIn(p.id, ex.positions)
            self.assertEqual(self.chain.tokens[MEME], 0)
            usdc_pnl = self.chain.tokens[spl.USDC_MINT] / 1e6 - 100
            fees_sol_usd = 3 * 15000 / LAMPORTS * 100
            self.assertAlmostEqual(x2.pnl_usd, usdc_pnl - fees_sol_usd, delta=0.01)   # books == wallet
            self.assertFalse(json.loads(ex.state_path.read_text())["positions"])
        run(go())

    def test_caps_clamp_ticket(self):
        async def go():
            ex = self.ex()
            await ex.connect()
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=80, pct=80), "x", 15, 10)
            self.assertTrue(r.ok)
            self.assertLessEqual(r.position.cost_usd, self.cfg.live.max_position_usd + 0.01)
        run(go())

    def test_honeypot_and_impact_blocked(self):
        async def go():
            ex = self.ex()
            await ex.connect()
            self.chain.no_sell.add(MEME)
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "x", 15, 10)
            self.assertFalse(r.ok)
            self.assertIn("honeypot", r.reason)
            self.chain.no_sell.clear()
            self.chain.impact = 4.0                                      # over the 3% cap
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "x", 15, 10)
            self.assertIn("price impact", r.reason)
            self.chain.impact, self.chain.cost = 0.3, 0.03               # ~5.9% round trip...
            ex.lc.max_roundtrip_loss_pct = 5                             # ...over a 5% cap
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "x", 15, 10)
            self.assertFalse(r.ok)
            self.assertIn("would lose", r.reason)
            self.chain.cost = 0.06                                       # quote 6% over the signal price
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "x", 15, 10)
            self.assertIn("chase cap", r.reason)
            self.assertEqual(self.chain.tokens[spl.USDC_MINT], 100_000_000)   # nothing was bought
        run(go())

    def test_guard_blocks_malicious_swap(self):
        async def go():
            ex = self.ex()
            self.chain.tokens["SavingsMint"] = 1_000_000
            await ex.connect()
            self.chain.drain = "SavingsMint"
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "x", 15, 10)
            self.assertFalse(r.ok)
            self.assertIn("guard", r.reason)
            self.assertEqual(self.chain.tokens["SavingsMint"], 1_000_000)
        run(go())

    def test_failures_halt_new_entries(self):
        async def go():
            ex = self.ex()
            await ex.connect()
            self.chain.fail_execute = 10
            for _ in range(3):
                r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "x", 15, 10)
                self.assertFalse(r.ok)
            self.assertIn("failed swaps", ex.halted_reason)
        run(go())

    def test_a_dry_run_carries_on_when_the_rpc_wont_answer(self):
        """24 Nov: the Helius key had run out of credits ("max usage reached", HTTP 429) and every restart of the dry run
        died reading the test wallet's balance. A dry run never sends anything, so it carries on unfunded and says so;
        real money still refuses to start without reading the wallet."""
        from nightshift.feeds.http import ApiError

        class Refusing(FakeRpc):
            async def balance(self, address):
                raise ApiError(429, "max usage reached", "https://rpc.example/?api-key=SECRET")

        async def go(mode):
            ex = LiveExecutor(self.cfg, self.kp, mode, rpc=Refusing(self.chain), jup=FakeJupiter(self.chain))
            return await ex.connect()
        s = run(go("dry-run"))
        self.assertEqual((s["sol"], s["funded"], s["restored"], s["start_equity"]), (0.0, False, 0, self.cfg.run.start_balance))
        self.assertTrue(any("wallet not read" in n and "max usage reached" in n for n in s["notes"]), s["notes"])
        self.assertNotIn("SECRET", json.dumps(s))
        with self.assertRaises(ApiError):
            run(go("real"))

    def test_sol_reserve(self):
        self.chain.lamports = int(0.01 * LAMPORTS)
        with self.assertRaises(Exception):
            run(self.ex().connect())

    def test_never_sells_your_own_tokens(self):
        async def go():
            ex = self.ex()
            await ex.connect()
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "x", 15, 10)
            bought = r.position.raw_qty
            self.chain.tokens[MEME] += 7_000_000_000        # you also hold this token yourself
            await ex.aclose(r.position, meme_snap(), "stop")
            self.assertEqual(self.chain.tokens[MEME], 7_000_000_000)   # only the bot's tokens were sold
            self.assertGreater(bought, 0)
        run(go())

    def test_restart_restores_positions(self):
        async def go():
            ex = self.ex()
            await ex.connect()
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "x", 15, 10)
            ex2 = self.ex()                                  # "crash" and restart
            s = await ex2.connect()
            self.assertEqual(s["restored"], 1)
            self.assertAlmostEqual(s["start_equity"], 100.0 - 10 + r.position.cost_open, delta=0.01)
            self.chain.tokens[MEME] = 0                      # sold by hand while the bot was down
            ex3 = self.ex()
            s = await ex3.connect()
            self.assertEqual(s["restored"], 0)
        run(go())

    def test_dry_run_sends_nothing(self):
        async def go():
            ex = self.ex("dry-run")
            await ex.connect()
            r = await ex.aenter(meme_snap(), SizeDecision(True, usd=10, pct=10), "x", 15, 10)
            self.assertTrue(r.ok, r.reason)
            x = await ex.aclose(r.position, meme_snap(0.0011), "take-profit")
            self.assertIsNotNone(x)
            self.assertEqual(self.chain.tokens[spl.USDC_MINT], 100_000_000)
            self.assertEqual(self.chain.tokens.get(MEME, 0), 0)
        run(go())


@unittest.skipUnless(HAVE_LIVE, "live dependencies not installed")
class TestSelfTest(unittest.TestCase):
    """`selftest`: one small round trip through the real executor, on a fake chain."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = load_config(ROOT / "config/live.toml", {"live": {"state_dir": self.tmp.name, "reclaim_rent": False}})
        self.kp = Keypair()
        self.chain = FakeChain(str(self.kp.pubkey()), sol=0.5, usdc=100)

    def tearDown(self):
        self.tmp.cleanup()

    def go(self, real, typed=""):
        from nightshift import selftest
        made = []
        def make(cfg, kp, mode):
            made.append(LiveExecutor(cfg, kp, mode, rpc=FakeRpc(self.chain), jup=FakeJupiter(self.chain)))
            return made[-1]
        ok = run(selftest.run(self.cfg, self.kp, real, 3.0, mint=MEME, confirm=lambda _: typed, wait_s=0, make=make))
        self.assertEqual(self.cfg.live.state_dir, self.tmp.name)                   # the caller's config is untouched
        return ok, made[-1]

    def test_dry_run_sends_nothing(self):
        ok, ex = self.go(False)
        self.assertTrue(ok)
        self.assertEqual(self.chain.tokens, {spl.USDC_MINT: 100_000_000})
        self.assertEqual(ex.positions, {})

    def test_real_round_trip_needs_the_typed_confirmation(self):
        ok, _ = self.go(True, typed="yes")
        self.assertFalse(ok)
        self.assertEqual(self.chain.tokens[spl.USDC_MINT], 100_000_000)            # nothing sent
        ok, ex = self.go(True, typed=f"TRADE {str(self.kp.pubkey())[-4:]}")
        self.assertTrue(ok)
        self.assertEqual(self.chain.tokens[MEME], 0)                               # all sold back
        self.assertAlmostEqual(self.chain.tokens[spl.USDC_MINT] / 1e6, 100 - 3 * 0.0199, places=2)   # 1% a leg
        self.assertFalse(json.loads(ex.state_path.read_text())["positions"])
        self.assertTrue(ex.state_path.parent.name == "selftest")                    # never a session's positions

    def test_leftover_from_an_interrupted_test_is_sold_first(self):
        async def interrupted():
            ex = LiveExecutor(self.cfg, self.kp, "real", rpc=FakeRpc(self.chain), jup=FakeJupiter(self.chain))
            ex.state_path = Path(self.tmp.name) / "selftest" / ex.state_path.name    # as selftest saves it
            await ex.connect()
            await ex.aenter(meme_snap(), SizeDecision(True, usd=3, pct=0), "self-test", 15, 10)
        run(interrupted())
        bought = self.chain.tokens[MEME]
        self.assertGreater(bought, 0)
        ok, _ = self.go(True, typed=str(self.kp.pubkey())[-4:])
        self.assertTrue(ok)
        self.assertEqual(self.chain.tokens[MEME], 0)


if __name__ == "__main__":
    unittest.main()
