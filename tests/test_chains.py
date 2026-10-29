"""Other chains (`run --chain ethereum|base|bsc`): the same rules on another market, paper trading only.

DexScreener and GeckoTerminal for that network, GoPlus's token security report in place of RugCheck, mapped onto the
same safety fields so the rug rules don't change, and each pool's own fee and the token's taxes charged on fills.
"""
import argparse
import asyncio
import unittest
from pathlib import Path

from nightshift.agents import RugChecker
from nightshift.agents.executor import PaperExecutor
from nightshift.config import load_config
from nightshift.feeds.live import LiveFeed, parse_ds_pairs, parse_goplus
from nightshift.models import SizeDecision, Snapshot

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "0xAbC0000000000000000000000000000000000001"
POOL = "0xPoo1000000000000000000000000000000000001"
WETH = "0x4200000000000000000000000000000000000006"
DEAD = "0x000000000000000000000000000000000000dEaD"


def goplus(**kw):
    """A clean, renounced Base token whose LP is burned, as GoPlus reports it (strings, fractions of 1)."""
    d = {"is_honeypot": "0", "buy_tax": "0", "sell_tax": "0", "is_mintable": "1", "owner_address": "",
         "is_open_source": "1", "is_proxy": "0", "transfer_pausable": "0", "is_blacklisted": "0", "slippage_modifiable": "0",
         "hidden_owner": "0", "can_take_back_ownership": "0", "cannot_sell_all": "0", "owner_change_balance": "0",
         "holder_count": "1200", "creator_percent": "0.01",
         "lp_holders": [{"address": DEAD, "percent": "0.99", "is_locked": 1}, {"address": "0xbob", "percent": "0.01", "is_locked": 0}],
         "dex": [{"name": "UniswapV2", "pair": POOL.lower(), "pool_fee": "0.003", "liquidity": "60000"}],
         "holders": [{"address": POOL.lower(), "percent": "0.40", "is_locked": 0},       # the pool itself
                     {"address": DEAD.lower(), "percent": "0.10", "is_locked": 0},
                     {"address": "0xa", "percent": "0.05", "is_locked": 0}, {"address": "0xb", "percent": "0.04", "is_locked": 0}]}
    d.update(kw)
    return {"code": 1, "result": {TOKEN.lower(): d}}


class TestGoPlus(unittest.TestCase):
    def test_clean_renounced_token(self):
        f = parse_goplus(goplus(), TOKEN, POOL)
        self.assertTrue(f["mint_revoked"])                     # mintable, but nobody owns it any more
        self.assertTrue(f["freeze_revoked"])
        self.assertEqual(f["danger_flags"], [])
        self.assertEqual((round(f["lp_locked_pct"]), f["lp_lock_days"]), (99, 9999.0))
        self.assertAlmostEqual(f["top10_pct"], 9.0)            # the pool and the burn address don't count
        self.assertEqual((f["dev_wallet_pct"], f["holders"], f["pool_fee_pct"]), (1.0, 1200, 0.3))
        self.assertEqual((f["buy_tax_pct"], f["sell_tax_pct"]), (0.0, 0.0))
        self.assertIsNone(f["insider_pct"])                    # GoPlus has none: the insider check is skipped

    def test_owner_powers_count_as_mint_and_freeze_authority(self):
        f = parse_goplus(goplus(owner_address="0xowner", is_blacklisted="1"), TOKEN, POOL)
        self.assertFalse(f["mint_revoked"])
        self.assertFalse(f["freeze_revoked"])

    def test_traps_are_danger_flags(self):
        f = parse_goplus(goplus(is_honeypot="1", sell_tax="0.25", owner_address="0xowner", slippage_modifiable="1",
                                is_open_source="0"), TOKEN, POOL)
        self.assertEqual(f["danger_flags"], ["honeypot", "owner can change the tax", "contract code not published", "tax 25%"])
        self.assertIn("sell not simulated", parse_goplus(goplus(sell_tax=""), TOKEN, POOL)["danger_flags"])

    def test_locked_lp_and_unknown_lp(self):
        lp = [{"address": "0xlocker", "percent": "1", "is_locked": 1, "locked_detail": [{"end_time": 1_000 + 40 * 86400}]}]
        f = parse_goplus(goplus(lp_holders=lp), TOKEN, POOL, now=1_000)
        self.assertEqual((f["lp_locked_pct"], round(f["lp_lock_days"])), (100.0, 40))
        f = parse_goplus(goplus(lp_holders=None), TOKEN, POOL)    # v3/v4 pools: GoPlus often can't say
        self.assertIsNone(f["lp_locked_pct"])

    def test_no_report(self):
        self.assertIn("safety_error", parse_goplus({"code": 1, "result": {}}, TOKEN))

    def test_live_rug_rules_read_goplus_fields(self):
        rc = RugChecker(load_config(ROOT / "config/live.toml").rug)
        s = Snapshot("$T", TOKEN.lower(), POOL.lower(), 0, 1.0, 60_000, 0, 0, 0, 0, 120)
        for k, v in parse_goplus(goplus(), TOKEN, POOL).items():
            setattr(s, k, v)
        self.assertTrue(rc.evaluate(s).passed, rc.evaluate(s).reason)
        s.danger_flags = ["honeypot"]
        self.assertFalse(rc.evaluate(s).passed)


class TestEvmFeed(unittest.TestCase):
    class Client:
        def __init__(self, doc):
            self.doc, self.urls = doc, []

        async def get_json(self, url, retries=3):
            self.urls.append(url)
            return self.doc(url) if callable(self.doc) else self.doc

    DS = [{"chainId": "base", "baseToken": {"address": TOKEN, "symbol": "abc"}, "pairAddress": POOL, "priceUsd": "0.01",
           "liquidity": {"usd": 60_000}, "volume": {"m5": 900, "h1": 6_000}, "txns": {"m5": {"buys": 9, "sells": 3}},
           "pairCreatedAt": 0},
          {"chainId": "solana", "baseToken": {"address": "SoLmint", "symbol": "x"}, "pairAddress": "p", "priceUsd": "1",
           "liquidity": {"usd": 60_000}, "volume": {}, "txns": {}, "pairCreatedAt": 0}]

    def test_addresses_lower_case_and_chain_filtered(self):
        self.assertEqual(list(parse_ds_pairs(self.DS, 1_000, "base")), [TOKEN.lower()])
        self.assertEqual(parse_ds_pairs(self.DS, 1_000, "base")[TOKEN.lower()].pair, POOL.lower())
        self.assertEqual(list(parse_ds_pairs(self.DS, 1_000)), ["SoLmint"])          # Solana: as before

    def test_discovery_prices_and_safety_on_base(self):
        gt = {"data": [{"relationships": {"base_token": {"data": {"id": f"base_{WETH}"}},
                                          "quote_token": {"data": {"id": f"base_{TOKEN.lower()}"}}},
                        "attributes": {"pool_created_at": "2026-10-29T10:00:00Z"}}]}

        async def go():
            f = LiveFeed(chain="base", jupiter=True)
            f.gt, f.ds_profiles, f.ds_pairs, f.gp = self.Client(gt), self.Client([]), self.Client(self.DS), self.Client(goplus())
            snaps = await f.step(1_000.0)
            return f, snaps, await f.enrich(snaps[0])
        f, snaps, s = asyncio.run(go())
        self.assertIsNone(f.jup)                                   # no Jupiter off Solana
        self.assertIn("/networks/base/", f.gt.urls[0])
        self.assertEqual(list(f.watch), [TOKEN.lower()])           # WETH, the quote currency, is never watched
        self.assertIn("/tokens/v1/base/", f.ds_pairs.urls[0])
        self.assertIn("/token_security/8453?", f.gp.urls[0])
        self.assertEqual((s.lp_locked_pct > 90, s.pool_fee_pct, s.safety_error), (True, 0.3, None))

    def test_unfinished_goplus_report_means_no_trade_yet(self):
        async def go():
            f = LiveFeed(chain="base")
            f.gp = self.Client({"code": 2, "message": "OK", "result": {}})
            s = Snapshot("$T", TOKEN.lower(), POOL.lower(), 0, 1.0, 60_000, 0, 0, 0, 0, 120)
            return await RugChecker(load_config(ROOT / "config/live.toml").rug, enricher=f.enrich).check(s)
        v = asyncio.run(go())
        self.assertFalse(v.passed)
        self.assertIn("not finished yet", v.reason)

    def test_unknown_chain_refused(self):
        with self.assertRaises(ValueError):
            LiveFeed(chain="tron")


class TestRestartWatchList(unittest.TestCase):
    def test_restart_watches_the_tokens_it_had_history_for(self):
        import json
        import tempfile
        import time
        from nightshift.agents import Logger
        from nightshift.engine import Lane, run_lanes
        with tempfile.TemporaryDirectory() as d:
            now = time.time()
            Path(d, "price-history.json").write_text(json.dumps({TOKEN.lower(): [[now - 60, 1.0], [now - 30, 1.1]]}))
            cfg = load_config(ROOT / "config/live.toml", {"run": {"chain": "base", "night_hours": 0.0001},
                                                          "live": {"state_dir": d}})
            feed = LiveFeed(chain="base")
            stop = asyncio.Event()
            stop.set()                                         # no polls: only the start-up
            asyncio.run(run_lanes([Lane("x", "x", cfg, Logger(None))], stop, feed=feed))
        self.assertIn(TOKEN.lower(), feed.watch)


class TestEvmFills(unittest.TestCase):
    def test_pool_fee_and_taxes_are_charged(self):
        cfg = load_config(ROOT / "config/live.toml").exec

        def round_trip(**kw):
            ex = PaperExecutor(cfg)
            s = Snapshot("$T", "t", "p", 0, 1.0, 1_000_000, 0, 0, 0, 0, 120, **kw)
            r = ex.enter(s, SizeDecision(True, 10.0, 10.0), "test")
            return ex.close(r.position, s, "test").pnl_usd
        plain = round_trip()                                       # the paper model's 0.1% for a $1M pool
        self.assertLess(round_trip(pool_fee_pct=1.0), plain)
        self.assertAlmostEqual(round_trip(pool_fee_pct=1.0, buy_tax_pct=5, sell_tax_pct=5) - round_trip(pool_fee_pct=1.0),
                               -0.95, delta=0.05)                 # 5% of $10 in, 5% of ~$9.4 out


class TestChainCli(unittest.TestCase):
    def test_other_chains_are_paper_only(self):
        from nightshift import __main__ as cli
        args = argparse.Namespace(cmd="run", config=None, feed="live", trade="dry-run", chain="base", seed=None,
                                  speed=None, hours=None, balance=None, set=[], compare=None, log_dir=None, log=None,
                                  serve=False, port=0, tape=None, confirm=None)
        with self.assertRaises(SystemExit) as e:
            asyncio.run(cli._run(args, keypair=None))
        self.assertIn("paper trading", str(e.exception))

    def test_state_folders_per_chain(self):
        from nightshift import __main__ as cli
        args = argparse.Namespace(compare=str(ROOT / "config/compare.toml"), chain="bsc")
        self.assertTrue(all(x[2][0].startswith("live.state_dir=state-bsc-") for x in cli._variants(args)))
        args.chain = None
        self.assertTrue(all(x[2][0] == f"live.state_dir=state-{x[0]}" for x in cli._variants(args)))


if __name__ == "__main__":
    unittest.main()


class TestCoinGeckoPaid(unittest.TestCase):
    """The paid API (the user's key) only when GeckoTerminal's free tier refuses, within a daily cap."""
    class Client:
        def __init__(self, status=None, doc=None):
            self.status, self.doc, self.urls = status, doc, []

        async def get_json(self, url, retries=3):
            from nightshift.feeds.http import ApiError
            self.urls.append(url)
            if self.status:
                raise ApiError(self.status, "slow down", url)
            return self.doc

    def test_discovery_falls_back_within_the_cap(self):
        from nightshift.feeds.coingecko import PRO, DailyBudget
        gt = {"data": [{"relationships": {"base_token": {"data": {"id": f"base_{TOKEN.lower()}"}},
                                          "quote_token": {"data": {"id": f"base_{WETH}"}}},
                        "attributes": {"pool_created_at": "2026-10-29T10:00:00Z"}}]}

        async def go():
            f = LiveFeed(chain="base")
            f.gt, f.cg_pro, f.cg_budget = self.Client(status=429), self.Client(doc=gt), DailyBudget(2)
            f._cg_checked = 1e18                                    # the monthly guard looked a moment ago
            f.ds_profiles = self.Client(doc=[])
            for _ in range(4):
                await f._discover()
            return f
        f = asyncio.run(go())
        self.assertEqual(len(f.gt.urls), 1)                         # refused once, then parked: not asked again
        self.assertEqual(len(f.cg_pro.urls), 2)                     # the cap
        self.assertTrue(f.cg_pro.urls[0].startswith(PRO + "/networks/base/"))
        self.assertIn(TOKEN.lower(), f.watch)
        self.assertEqual(f.health()["coingecko_paid"], {"today": 2, "per_day": 2})

    def test_free_answer_costs_nothing(self):
        from nightshift.feeds.coingecko import DailyBudget

        async def go():
            f = LiveFeed(chain="base")
            f.gt, f.cg_pro, f.cg_budget = self.Client(doc={"data": []}), self.Client(doc={"data": []}), DailyBudget(5)
            f._cg_checked = 1e18
            f.ds_profiles = self.Client(doc=[])
            await f._discover()
            return f
        self.assertEqual(asyncio.run(go()).cg_pro.urls, [])

    def test_monthly_guard_stops_paid_calls_near_the_limit(self):
        from nightshift.feeds.coingecko import DailyBudget

        async def go(remaining):
            f = LiveFeed(chain="base")
            f.cg_pro = self.Client(doc={"monthly_call_credit": 100_000, "current_remaining_monthly_calls": remaining})
            f.cg_budget, f.flow_budget = DailyBudget(300), DailyBudget(100)
            await f._cg_guard()
            return f.cg_budget.per_day, f.flow_budget.per_day
        self.assertEqual(asyncio.run(go(50_000)), (300, 100))
        self.assertEqual(asyncio.run(go(9_000)), (0, 0))

    def test_batch_jobs_use_the_paid_api_first_up_to_a_cap(self):
        from nightshift.feeds.coingecko import FREE, PRO, Gecko
        g = Gecko(1, free=self.Client(doc="free"))
        g.pro = self.Client(doc="paid")
        url = f"{FREE}/networks/solana/pools/X/ohlcv/minute"
        self.assertEqual(asyncio.run(g.get_json(url)), "paid")
        self.assertEqual(g.pro.urls, [PRO + "/networks/solana/pools/X/ohlcv/minute"])
        self.assertEqual(asyncio.run(g.get_json(url)), "free")      # cap reached

    def test_key_never_in_a_url(self):
        from nightshift.feeds.coingecko import pro_client
        c = pro_client("CG-test")
        self.assertEqual(c.headers["x-cg-pro-api-key"], "CG-test")


class TestWhosBuying(unittest.TestCase):
    """CoinGecko's last trades of a pool -> distinct buying wallets, the biggest buyer's share, churn."""
    MINT = "So1Meme111111111111111111111111111111111pump"

    def trade(self, ago, who, buy, usd, now=10_000.0):
        from datetime import datetime, timezone
        t = datetime.fromtimestamp(now - ago, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        a, b = (self.MINT, "So11111111111111111111111111111111111111112")
        return {"attributes": {"block_timestamp": t, "tx_from_address": who, "volume_in_usd": str(usd),
                               "to_token_address": a if buy else b, "from_token_address": b if buy else a}}

    def test_wallets_not_transactions(self):
        from nightshift.feeds.coingecko import parse_breadth
        doc = {"data": [self.trade(10, "bot", True, 100), self.trade(20, "bot", True, 100), self.trade(30, "bot", False, 150),
                        self.trade(40, "alice", True, 50), self.trade(50, "bob", True, 50), self.trade(900, "old", True, 999)]}
        f = parse_breadth(doc, self.MINT, 10_000.0)
        self.assertEqual((f["buyers_5m"], f["sellers_5m"], f["buy_usd_5m"]), (3, 1, 300))   # "old" is outside 5 min
        self.assertEqual((f["top_buyer_pct"], f["churn_pct"]), (66.7, 66.7))                 # the bot buys and sells
        self.assertTrue(f["covered"])
        self.assertEqual(parse_breadth({"data": []}, self.MINT, 10_000.0), {})

    def test_read_once_a_minute_within_the_budget(self):
        from nightshift.feeds.coingecko import DailyBudget
        calls = []

        class Pro:
            async def get_json(s, url, retries=0):
                calls.append(url)
                return {"data": [self.trade(10, "alice", True, 50, now=__import__("time").time())]}

        async def go():
            f = LiveFeed()
            f.cg_pro, f.cg_budget, f.flow_budget = Pro(), DailyBudget(0), DailyBudget(5)
            s = Snapshot("$M", self.MINT, "PoolAddr", 0, 1.0, 50_000, 0, 0, 0, 0, 120)
            a = await f._flow_fields(s)
            b = await f._flow_fields(s)                                # within the minute: no second call
            return a, b
        a, b = asyncio.run(go())
        self.assertEqual(a["buyers_5m"], 1)
        self.assertEqual(a, b)
        self.assertEqual(len(calls), 1)
        self.assertIn("/networks/solana/pools/PoolAddr/trades", calls[0])
