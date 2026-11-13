import asyncio
import json
import math
import tempfile
import unittest
from pathlib import Path

from nightshift import amm
from nightshift.agents import Equity, Logger, PaperExecutor, RugChecker, Sizer
from nightshift.config import ExecCfg, RugCfg, SizerCfg, load_config
from nightshift.engine import run_sim
from nightshift.feeds.live import parse_ds_pairs, parse_ds_profiles, parse_gt_new_pools, parse_rugcheck
from nightshift.models import Flag, SizeDecision, Snapshot
from nightshift.report import write_report

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).parent / "fixtures"


def snap(**kw) -> Snapshot:
    base = dict(sym="$TEST", mint="M1", pair="P1", t=0.0, price=1.0, liquidity_usd=50_000, vol_5m=10_000,
                vol_1h=20_000, buys_5m=70, sells_5m=30, age_min=30, lp_locked_pct=95, lp_lock_days=90,
                dev_wallet_pct=3, dev_sold_pct_15m=0, top10_pct=20, mint_revoked=True, freeze_revoked=True,
                rugcheck_score=10, insider_pct=0, holders=1000, rugged=False)
    base.update(kw)
    return Snapshot(**base)


class TestAMM(unittest.TestCase):
    def test_buy_impact_is_size_over_quote_reserve(self):
        f = amm.buy(250, 1.0, 50_000, 0.0, 0.0)          # Q = 25k
        self.assertAlmostEqual(f.slip_pct, 1.0, places=6)
        self.assertAlmostEqual(f.avg_price, 1.01, places=6)

    def test_round_trip_without_price_move_costs_fees_and_impact(self):
        b = amm.buy(100, 1.0, 50_000, 0.25, 0.02)
        s = amm.sell(b.qty, 1.0, 50_000, 0.25, 0.02)
        # 2 x 0.25% dex fee ($0.50) + 2 x $0.02 network + ~0.4% impact each way ($0.79)
        self.assertAlmostEqual(s.usd, 100 - 0.50 - 0.04 - 0.79, delta=0.02)

    def test_max_buy_for_impact(self):
        usd = amm.max_buy_for_impact(60_000, 1.0)
        self.assertAlmostEqual(amm.buy(usd, 1.0, 60_000, 0, 0).slip_pct, 1.0, places=6)

    def test_claimed_yetix_fill_needs_half_a_million_liquidity(self):
        # $3,027 buy at 1.24% impact (from the original dashboard) => ~$488k pool
        liq = 2 * 3027 / 0.0124
        self.assertAlmostEqual(amm.buy(3027, 1, liq, 0, 0).slip_pct, 1.24, places=2)
        self.assertGreater(liq, 450_000)


class TestRugCheck(unittest.TestCase):
    def setUp(self):
        self.rc = RugChecker(RugCfg())

    def test_clean_token_passes_with_reason(self):
        v = self.rc.evaluate(snap())
        self.assertTrue(v.passed)
        self.assertIn("LP 95% locked", v.reason)

    def test_original_filter_examples(self):
        cases = [
            (dict(lp_lock_days=2 / 24), "LP locked 2h only"),
            (dict(dev_wallet_pct=31), "dev wallet 31%"),
            (dict(dev_sold_pct_15m=40), "dev sold 40% in 15m"),
            (dict(lp_locked_pct=20), "LP only 20% locked"),
            (dict(mint_revoked=False), "mint authority still enabled"),
            (dict(top10_pct=62), "top 10 wallets hold 62%"),
        ]
        for kw, expected in cases:
            v = self.rc.evaluate(snap(**kw))
            self.assertFalse(v.passed, kw)
            self.assertEqual(v.reason, expected)

    def test_unknown_fails_closed(self):
        v = self.rc.evaluate(snap(lp_locked_pct=None))
        self.assertFalse(v.passed)
        self.assertIn("unknown", v.reason)

    def test_danger_flag_fails(self):
        v = self.rc.evaluate(snap(danger_flags=["Freeze Authority still enabled"]))
        self.assertFalse(v.passed)


class TestSizer(unittest.TestCase):
    def flag(self, **kw):
        return Flag(snap=snap(**kw), kinds=["spike"], reason="spike 4.0×", chip="spike 4.0×", score=0.5)

    def test_risk_mode_caps_at_max_position(self):
        d = Sizer(SizerCfg(), stop_pct=8).size(100, 100, self.flag())
        self.assertTrue(d.ok)
        self.assertAlmostEqual(d.pct, 10.0)           # 1% / 8% = 12.5% -> capped at 10%

    def test_risk_mode_uncapped_when_stop_is_wide(self):
        d = Sizer(SizerCfg(), stop_pct=20).size(100, 100, self.flag())
        self.assertAlmostEqual(d.pct, 5.0)

    def test_pool_cap(self):
        d = Sizer(SizerCfg(), stop_pct=8).size(100_000, 100_000, self.flag(liquidity_usd=50_000))
        self.assertAlmostEqual(d.usd, 250.0)          # 1% impact on 25k quote reserve
        self.assertIn("pool cap", d.reason)

    def test_min_ticket(self):
        d = Sizer(SizerCfg(min_ticket_usd=2), stop_pct=8).size(10, 10, self.flag())
        self.assertFalse(d.ok)

    def test_conviction_mode_matches_original_range(self):
        cfg = SizerCfg(mode="conviction", max_pool_impact_pct=100)
        lo = Sizer(cfg, 7).size(100, 100, Flag(snap(), ["spike"], "", "", 0.0))
        hi = Sizer(cfg, 7).size(100, 100, Flag(snap(), ["spike"], "", "", 1.0))
        self.assertAlmostEqual(lo.pct, 24.0)
        self.assertAlmostEqual(hi.pct, 44.0)


class TestExecutor(unittest.TestCase):
    def open(self, cfg=None, **kw):
        ex = PaperExecutor(cfg or ExecCfg())
        s = snap(**kw)
        r = ex.enter(s, SizeDecision(True, usd=100, pct=10, reason=""), "test")
        self.assertTrue(r.ok)
        return ex, r.position

    def test_slippage_cap_rejects(self):
        ex = PaperExecutor(ExecCfg(slippage_cap_pct=2.0))
        r = ex.enter(snap(liquidity_usd=5_000), SizeDecision(True, usd=100, pct=10), "x")
        self.assertFalse(r.ok)
        self.assertIn("slippage", r.reason)

    def test_exit_rules(self):
        cases = [
            (dict(price=0.90), "stop 8% hit"),
            (dict(price=1.25), "take-profit 2.5R"),
        ]
        for kw, expected in cases:
            ex, p = self.open()
            out = ex.check_exits({p.mint: snap(t=60, **kw)}, 60)
            self.assertEqual(len(out), 1, kw)
            self.assertTrue(out[0][1].startswith(expected), out[0][1])
        ex, p = self.open()                                               # a pull must hold on two polls in a row
        self.assertEqual(ex.check_exits({p.mint: snap(t=60, liquidity_usd=10_000)}, 60), [])
        out = ex.check_exits({p.mint: snap(t=75, liquidity_usd=10_000)}, 75)
        self.assertEqual(len(out), 1)
        self.assertTrue(out[0][1].startswith("liquidity pulled"), out[0][1])

    def test_volume_fade_after_min_hold(self):
        ex, p = self.open()
        self.assertEqual(ex.check_exits({p.mint: snap(t=120, vol_5m=1000)}, 120), [])   # held 2 min < 5
        out = ex.check_exits({p.mint: snap(t=600, vol_5m=1000)}, 600)
        self.assertEqual(out[0][1], "volume faded 90%")

    def test_trailing_stop(self):
        ex, p = self.open()
        ex.check_exits({p.mint: snap(t=60, price=1.15)}, 60)          # up > 1R: trailing on
        self.assertTrue(p.trailing)
        out = ex.check_exits({p.mint: snap(t=90, price=1.03)}, 90)    # >10% off the high
        self.assertEqual(out[0][1], "trailing stop hit")

    def test_loss_never_exceeds_cost(self):
        ex, p = self.open()
        x = ex.close(p, snap(price=1e-9, liquidity_usd=10), "rug")
        self.assertGreaterEqual(x.pnl_usd, -p.cost_usd - 1e-9)


class TestEquity(unittest.TestCase):
    def test_drawdown_and_counts(self):
        e = Equity(100)
        e.on_close(1, 10, 0.1, 0.1)
        e.on_close(2, -22, 0.1, 0.1)
        self.assertEqual((e.wins, e.losses), (1, 1))
        self.assertAlmostEqual(e.closed, 88)
        self.assertAlmostEqual(e.max_dd_pct, 20.0)


class TestLiveParsers(unittest.TestCase):
    def test_dexscreener_best_pair_per_token(self):
        doc = json.loads((FIX / "dexscreener_tokens_v1.json").read_text())
        snaps = parse_ds_pairs(doc, now=1793142000 + 120)
        self.assertEqual(set(snaps), {"MintFroth111", "MintDozy222"})
        s = snaps["MintFroth111"]
        self.assertEqual(s.sym, "$FROTH")
        self.assertAlmostEqual(s.liquidity_usd, 61234.12)          # most liquid pair chosen
        self.assertEqual((s.buys_5m, s.sells_5m), (144, 56))
        self.assertAlmostEqual(s.vol_spike, 18400.5 / (48000 / 12))
        self.assertAlmostEqual(s.age_min, 2.0)

    def test_dexscreener_legacy_shape(self):
        doc = {"pairs": json.loads((FIX / "dexscreener_tokens_v1.json").read_text())}
        self.assertIn("MintDozy222", parse_ds_pairs(doc, now=1793146000))

    def test_profiles(self):
        rows = [{"chainId": "solana", "tokenAddress": "A"}, {"chainId": "base", "tokenAddress": "B"}]
        self.assertEqual(parse_ds_profiles(rows), ["A"])

    def test_geckoterminal_new_pools(self):
        doc = json.loads((FIX / "geckoterminal_new_pools.json").read_text())
        out = parse_gt_new_pools(doc)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][0], "MintFroth111")

    def test_rugcheck_report(self):
        doc = json.loads((FIX / "rugcheck_report.json").read_text())
        f = parse_rugcheck(doc, now=1793142000)
        self.assertTrue(f["mint_revoked"] and f["freeze_revoked"])
        self.assertAlmostEqual(f["lp_locked_pct"], 94.2)
        self.assertAlmostEqual(f["lp_lock_days"], 90.0, places=1)
        self.assertAlmostEqual(f["dev_wallet_pct"], 3.0)
        self.assertAlmostEqual(f["top10_pct"], 13.1)                # pool vault excluded
        self.assertEqual(f["rugcheck_score"], 12)
        self.assertEqual(f["danger_flags"], [])
        v = RugChecker(RugCfg()).evaluate(snap(**f))
        self.assertTrue(v.passed, v.reason)
        self.assertEqual(v.reason, "LP 94% locked 90d · dev wallet 3%")

    def test_rugcheck_empty_report_is_all_unknown(self):
        f = parse_rugcheck({})
        self.assertIsNone(f["lp_locked_pct"])
        self.assertFalse(RugChecker(RugCfg()).evaluate(snap(**f)).passed)


class TestLoggerMemory(unittest.TestCase):
    """Memory holds every decision but lets old telemetry go: after three days one rule set held 150 MB of marks,
    and every console open replayed all of it, stalling every other request for seconds (2 Nov)."""

    def test_old_telemetry_is_let_go_but_every_decision_is_kept(self):
        lg = Logger(None, keep_telemetry=100)
        lg.write({"e": "start", "balance": 100})
        for i in range(500):
            lg.write({"e": "mark", "i": i})
            if i % 50 == 0:
                lg.write({"e": "enter", "id": i, "reason": "x"})
        lg.write({"e": "exit", "id": 0, "reason": "y"})
        marks = [e for e in lg.events if e["e"] == "mark"]
        self.assertLessEqual(len(marks), 200)                     # never more than twice the cap
        self.assertEqual(marks[-1]["i"], 499)                     # the newest readings stay
        self.assertEqual([e["e"] for e in lg.events if e["e"] != "mark"],
                         ["start"] + ["enter"] * 10 + ["exit"])   # every decision, in their order
        lines = [e["line"] for e in lg.events if "line" in e]
        self.assertEqual(lines, sorted(lines))

    def test_the_file_on_disk_keeps_what_memory_lets_go(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "night.jsonl"
            lg = Logger(p, keep_telemetry=10)
            for i in range(100):
                lg.write({"e": "mark", "i": i})
            lg.close()
            self.assertEqual(len(p.read_text().strip().splitlines()), 100)
            self.assertLess(len(lg.events), 30)


class TestEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = load_config(ROOT / "config/nightshift.toml", {"run": {"seed": 42}})
        cls.log = Logger(None)
        cls.stats = asyncio.run(run_sim(cls.cfg, cls.log))
        cls.ev = cls.log.events

    def test_deterministic(self):
        lg = Logger(None)
        stats = asyncio.run(run_sim(load_config(ROOT / "config/nightshift.toml", {"run": {"seed": 42}}), lg))
        self.assertEqual(stats["end"], self.stats["end"])
        self.assertEqual(len(lg.events), len(self.ev))

    def test_equity_reconciles(self):
        pnl = sum(e["pnl_usd"] for e in self.ev if e["e"] == "exit")
        self.assertAlmostEqual(self.stats["start"] + pnl, self.stats["end"], delta=0.05)

    def test_every_trade_has_reason_and_closes(self):
        enters = {e["id"]: e for e in self.ev if e["e"] == "enter"}
        exits = {e["id"]: e for e in self.ev if e["e"] == "exit"}
        self.assertGreater(len(enters), 5)
        self.assertEqual(set(enters), set(exits))
        for e in list(enters.values()) + list(exits.values()):
            self.assertTrue(e["reason"])

    def test_nothing_executes_before_a_pass(self):
        passed = set()
        for e in self.ev:
            if e["e"] == "pass":
                passed.add(e["sym"])
            if e["e"] == "enter":
                self.assertIn(e["sym"], passed)

    def test_position_size_and_concurrency_limits(self):
        open_ = 0
        for e in self.ev:
            if e["e"] == "enter":
                open_ += 1
                self.assertLessEqual(e["size_pct"], self.cfg.sizer.max_position_pct + 1e-6)
                self.assertLessEqual(e["slip"], self.cfg.exec.slippage_cap_pct)
            elif e["e"] == "exit":
                open_ -= 1
            self.assertLessEqual(open_, self.cfg.exec.max_concurrent)

    def test_log_lines_sequential(self):
        lines = [e["line"] for e in self.ev if "line" in e]
        self.assertEqual(lines, list(range(1, len(lines) + 1)))

    def test_report_written(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "night.jsonl"
            p.write_text("\n".join(json.dumps(e) for e in self.ev))
            md, csv_path = write_report(p)
            self.assertIn("Morning report", md.read_text())
            self.assertEqual(len(csv_path.read_text().strip().splitlines()) - 1, self.stats["trades"])

    def test_kill_switch(self):
        cfg = load_config(ROOT / "config/grok_clone.toml", {"run": {"seed": 42}, "risk": {"kill_switch_dd_pct": 5}})
        lg = Logger(None)
        stats = asyncio.run(run_sim(cfg, lg))
        halts = [e for e in lg.events if e["e"] == "halt"]
        if stats["halted"]:
            t_halt = halts[0]["t"]
            self.assertFalse([e for e in lg.events if e["e"] == "enter" and e["t"] > t_halt + 30])


if __name__ == "__main__":
    unittest.main()
