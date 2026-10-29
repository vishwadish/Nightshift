"""Launch checks (bundles, the creator's launch buy, snipers) and PumpPortal graduations, on fake data."""
import asyncio
import json
import unittest
from pathlib import Path

from nightshift.agents import RugChecker
from nightshift.config import load_config
from nightshift.feeds.launch import held_now, parse_launch
from nightshift.feeds.live import LiveFeed
from nightshift.models import Snapshot

ROOT = Path(__file__).resolve().parent.parent
MINT = "Mint1111111111111111111111111111111111pump"
CURVE, DEV, POOL = "Curve", "Dev", "Pool"


def tx(slot, deltas, signer="X", err=None):
    """A jsonParsed transaction whose only effect we read: each owner's change in MINT balance."""
    pre = [{"mint": MINT, "owner": o, "uiTokenAmount": {"uiAmountString": "1000000000"}} for o in deltas]
    post = [{"mint": MINT, "owner": o, "uiTokenAmount": {"uiAmountString": str(1_000_000_000 + v)}} for o, v in deltas.items()]
    return {"slot": slot, "meta": {"err": err, "preTokenBalances": pre, "postTokenBalances": post},
            "transaction": {"message": {"accountKeys": [{"pubkey": signer, "signer": True}]}}}


LAUNCH = [
    tx(100, {CURVE: 860e6, DEV: 140e6}, signer=DEV),               # create + the creator's 14% buy
    tx(100, {CURVE: -30e6, "A": 30e6}), tx(100, {CURVE: -20e6, "B": 20e6}), tx(100, {CURVE: -30e6, "C": 30e6}),
    tx(101, {CURVE: -5e6, "D": 5e6}),                               # a sniper, one block later
    tx(101, {CURVE: -9e6, "E": 9e6}, err={"InstructionError": 1}),  # failed: doesn't count
    tx(103, {"A": -10e6, CURVE: 10e6}),                             # A sells a third back
    tx(110, {CURVE: -50e6, "F": 50e6}),                             # after the window
]


class TestParseLaunch(unittest.TestCase):
    def test_bundles_creator_and_snipers(self):
        r = parse_launch(LAUNCH, MINT)
        self.assertEqual(r["curve"], CURVE)
        self.assertEqual(r["creator"], DEV)
        self.assertEqual(r["bundlers"], ["A", "B", "C", DEV])        # 4 buys in block 100
        self.assertEqual(r["snipers"], ["A", "B", "C", "D"])          # early buyers but the creator
        self.assertEqual(r["dev_bought_pct"], 14.0)
        self.assertEqual(r["bundle_bought_pct"], 14 + 2 + 2 + 3)      # held at the end of the window: A kept 20M
        self.assertEqual(r["sniper_bought_pct"], 2 + 2 + 3 + 0.5)
        self.assertTrue(r["complete"])
        self.assertEqual(held_now(r, {DEV: 0, "A": 50e6, "D": 5e6}), {"bundle_pct": 5.0, "sniper_pct": 5.5})

    def test_curve_sold_out_in_the_launch_block_pool_isnt_a_buyer(self):
        txs = [tx(5, {CURVE: 1000e6}, signer=DEV), tx(5, {CURVE: -400e6, "A": 400e6}), tx(5, {CURVE: -393e6, "B": 393e6}),
               tx(5, {CURVE: -207e6, POOL: 207e6}),                 # graduation: the rest goes to the new pool
               tx(5, {POOL: -50e6, "C": 50e6}), tx(5, {POOL: -10e6, "D": 10e6})]
        r = parse_launch(txs, MINT)
        self.assertNotIn(POOL, r["bundlers"])
        self.assertAlmostEqual(r["bundle_bought_pct"], 85.3)
        self.assertLessEqual(r["sniper_bought_pct"], 100)

    def test_not_a_curve_launch(self):
        self.assertIsNone(parse_launch([tx(1, {"LP": 300e6, "X": 300e6, DEV: 400e6})], MINT))   # no curve took most of it
        self.assertIsNone(parse_launch([], MINT))


def snap(**kw):
    base = dict(lp_locked_pct=100, lp_lock_days=9999, dev_wallet_pct=0, top10_pct=10, mint_revoked=True,
                freeze_revoked=True, rugcheck_score=1, insider_pct=0, holders=1000, rugged=False, dev_sold_pct_15m=0)
    return Snapshot("$T", MINT, "P", 0, 1.0, 80_000, 0, 0, 0, 0, 120, **{**base, **kw})


class TestLaunchRules(unittest.TestCase):
    def test_off_by_default_unknown_fails_closed_not_applicable_passes(self):
        rug = load_config(ROOT / "config/live.toml").rug
        self.assertTrue(RugChecker(rug).evaluate(snap(launch_bundle_pct=80, launch_dev_pct=40)).passed)   # off
        rug.max_launch_bundle_pct, rug.max_launch_dev_pct = 20, 10
        v = RugChecker(rug).evaluate(snap())                              # on, but no launch data came back
        self.assertEqual((v.passed, v.reason), (False, "launch bundles unknown"))
        na = ["launch bundles", "creator's launch buy", "launch snipers"]   # didn't start on a curve
        self.assertTrue(RugChecker(rug).evaluate(snap(na_checks=na)).passed)

    def test_limits(self):
        rug = load_config(ROOT / "config/live.toml").rug
        rug.max_launch_bundle_pct, rug.max_launch_dev_pct, rug.max_launch_sniper_pct = 20, 10, 10
        rc = RugChecker(rug)
        ok = rc.evaluate(snap(launch_bundle_pct=3, launch_dev_pct=2, launch_sniper_pct=4))
        self.assertTrue(ok.passed)
        self.assertIn("launch: bundles 3%, creator 2%", ok.reason)
        self.assertEqual(rc.evaluate(snap(launch_bundle_pct=35, launch_dev_pct=2, launch_sniper_pct=4)).reason,
                         "bundled wallets held 35% at launch")
        self.assertEqual(rc.evaluate(snap(launch_bundle_pct=3, launch_dev_pct=14, launch_sniper_pct=4)).reason,
                         "creator bought 14% at launch")
        self.assertEqual(rc.evaluate(snap(launch_bundle_pct=3, launch_dev_pct=2, launch_sniper_pct=25)).reason,
                         "snipers held 25% at launch")


class FakeRpc:
    def __init__(self):
        self.calls = []

    async def call(self, method, params=None):
        self.calls.append(method)
        if method == "getTransactionsForAddress":
            return {"data": LAUNCH}
        if method == "getTokenLargestAccounts":
            return {"value": [{"address": "accA", "uiAmountString": "50000000"}]}
        if method == "getMultipleAccounts":
            return {"value": [{"data": {"parsed": {"info": {"owner": "A"}}}}]}


class TestFeedLaunch(unittest.TestCase):
    def test_enrich_reads_the_launch_once(self):
        class RC:
            async def get_json(self, url, retries=0):
                return {"token": {"mintAuthority": None, "freezeAuthority": None}, "lpLockedPct": 100}

        async def go():
            f = LiveFeed()
            f.rc, f.launch_rpc_url, f._rpc = RC(), "fake://rpc", FakeRpc()
            s = await f.enrich(snap())
            f._rc_cache.clear()                                    # the safety report again, 10 min later
            await f.enrich(snap())
            return s, f
        s, f = asyncio.run(go())
        self.assertEqual((s.launch_dev_pct, s.launch_bundle_pct, s.bundle_held_pct, s.sniper_held_pct), (14.0, 21.0, 5.0, 5.0))
        self.assertEqual(f._rpc.calls.count("getTransactionsForAddress"), 1)   # the launch never changes
        self.assertEqual(f._rpc.calls.count("getTokenLargestAccounts"), 2)     # who holds now does

    def test_no_launch_reads_unless_a_rule_set_asks(self):
        from nightshift.engine import _wants_launch
        cfg = load_config(ROOT / "config/live.toml")
        self.assertFalse(_wants_launch(cfg))
        cfg.playbook = [{"name": "wild", "match": {}, "set": ["rug.max_launch_bundle_pct=20"]}]
        self.assertTrue(_wants_launch(cfg))


class TestPumpPortal(unittest.TestCase):
    def test_graduations_join_the_watch_list(self):
        f = LiveFeed()
        f.found_by["Old"] = "geckoterminal"
        f.pumpportal_message(json.dumps({"message": "Subscribed to 'migration' events."}))
        f.pumpportal_message(json.dumps({"signature": "s", "mint": "New", "txType": "migrate", "pool": "pump-amm"}), now=5.0)
        f.pumpportal_message(json.dumps({"mint": "Old", "txType": "migrate"}), now=6.0)
        f.pumpportal_message("not json")
        self.assertEqual(f.watch, {"New": 5.0, "Old": 6.0})
        self.assertEqual((f.pp["graduations"], f.pp["first"]), (2, 1))       # Old was already known
        self.assertEqual(f.found_by["New"], "pumpportal")


if __name__ == "__main__":
    unittest.main()


class TestEntryHours(unittest.TestCase):
    def test_windows(self):
        import time
        from nightshift.config import in_hours
        at = lambda h: time.mktime((2026, 10, 29, h, 30, 0, 0, 0, -1))
        self.assertTrue(all(in_hours("21-7", at(h)) for h in (21, 23, 0, 6)))
        self.assertFalse(any(in_hours("21-7", at(h)) for h in (7, 12, 20)))
        self.assertTrue(in_hours("9-16", at(9)) and not in_hours("9-16", at(16)))
        self.assertTrue(in_hours("", at(12)))
        for bad in ("9", "25-3", "5-5", "x-y"):
            with self.assertRaises(ValueError):
                in_hours(bad, at(12))

    def test_lanes_load(self):
        from nightshift.config import book_config, playbooks
        cfg = load_config(ROOT / "config/live.toml", {"run": {"playbooks": "config/playbooks_night.toml"}})
        books = playbooks(cfg)
        self.assertEqual([b["name"] for b in books], ["wild"])
        self.assertEqual(book_config(cfg, books[0]).risk.entry_hours, "21-7")
