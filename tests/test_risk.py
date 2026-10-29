"""Account-level risk (the 29 Oct audit): limits a restart can't reset, open losses counted, one trade per token a day."""
import asyncio
import tempfile
import time
import unittest
from pathlib import Path

from nightshift.agents import Logger
from nightshift.agents.account import AccountRisk
from nightshift.config import load_config
from nightshift.models import Flag
from tests.test_live import clean_snap

ROOT = Path(__file__).resolve().parent.parent
DAY = time.mktime((2026, 10, 29, 12, 0, 0, 0, 0, -1))


class TestAccountRisk(unittest.TestCase):
    def test_daily_limit_survives_a_restart_and_lifts_the_next_day(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "risk-real-X.json"
            a = AccountRisk(path, daily_loss_pct=8)
            self.assertIsNone(a.update(100.0, DAY))
            self.assertIn("daily loss limit", a.update(91.0, DAY + 60))
            b = AccountRisk(path, daily_loss_pct=8)                        # restarted the same day at $91
            self.assertIn("daily loss limit", b.update(91.0, DAY + 600))   # still measured from $100
            self.assertIsNone(b.update(91.0, DAY + 86400))                 # tomorrow starts again at $91

    def test_drawdown_lock_needs_a_hand_reset(self):
        with tempfile.TemporaryDirectory() as d:
            a = AccountRisk(Path(d) / "r.json", max_drawdown_pct=15)
            a.update(100.0, DAY)
            a.update(110.0, DAY + 60)                                      # new high
            self.assertIn("account drawdown limit", a.update(93.0, DAY + 120))   # 15.5% under $110
            self.assertIn("account drawdown limit", a.update(105.0, DAY + 86400 * 2))   # a new day doesn't unlock
            a.reset_lock(105.0)
            self.assertIsNone(a.update(105.0, DAY + 86400 * 2 + 60))

    def test_one_trade_per_token_a_day(self):
        with tempfile.TemporaryDirectory() as d:
            a = AccountRisk(Path(d) / "r.json")
            a.mark_traded("M", DAY)
            self.assertTrue(AccountRisk(Path(d) / "r.json").traded_today("M", DAY + 3600))   # after a restart too
            self.assertFalse(a.traded_today("M", DAY + 86400))


class TestEngineRisk(unittest.TestCase):
    def engine(self, **risk):
        from nightshift.engine import Engine
        cfg = load_config(ROOT / "config/live.toml", {"exec": {"latency_ticks": 0, "confirm_polls": 0},
                                                      "scanner": {"require_vol": False}, "risk": risk})
        eng = Engine(cfg, None, Logger(None))
        eng.start(DAY)
        return eng

    def buy(self, eng, mint="M", t=DAY):
        asyncio.run(eng._consider(t, Flag(clean_snap(mint=mint, price=1.0, t=t), ["spike"], "spike 3×", "spike 3×", 0.6,
                                          vol_pct=6.0)))

    def test_open_losses_trip_the_kill_switch(self):
        eng = self.engine(kill_switch_dd_pct=1)
        eng.cfg.sizer.mode, eng.cfg.sizer.fixed_pct, eng.cfg.sizer.max_position_pct = "fixed_pct", 10, 10
        eng.sizer.cfg = eng.cfg.sizer
        self.buy(eng)
        self.assertEqual(len(eng.exec.positions), 1)
        p = next(iter(eng.exec.positions.values()))
        p.stop_price = 0.0                                                # no exit: the position just sits on its loss
        asyncio.run(eng.step(DAY + 15, [clean_snap(price=0.7, t=DAY + 15)]))
        self.assertEqual(eng.equity.closed, eng.equity.start)            # nothing closed...
        self.assertTrue(eng.halted)                                       # ...but the open loss counts
        self.assertIn("counting open positions", [e for e in eng.log.events if e["e"] == "halt"][-1]["reason"])

    def test_second_trade_in_a_token_the_same_day_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            eng = self.engine(one_trade_per_token_day=True)
            eng.account = AccountRisk(Path(d) / "r.json")
            self.buy(eng)
            self.assertEqual(len(eng.exec.positions), 1)
            eng.exec.positions.clear()                                    # sold
            eng.cooldown.clear()
            self.buy(eng, t=DAY + 3600)
            self.assertEqual(len(eng.exec.positions), 0)
            self.assertIn("one trade per token a day", [e for e in eng.log.events if e["e"] == "skip"][-1]["reason"])

    def test_daily_limit_stops_new_entries(self):
        with tempfile.TemporaryDirectory() as d:
            eng = self.engine(daily_loss_pct=5)
            eng.account = AccountRisk(Path(d) / "r.json", daily_loss_pct=5)
            eng.account.update(eng.equity.start * 1.2, DAY - 60)          # the day began richer than now
            asyncio.run(eng.step(DAY, [clean_snap(price=1.0, t=DAY)]))
            self.assertIn("daily loss limit", eng.risk_block)
            self.assertTrue(any(e["e"] == "halt" and e.get("account") for e in eng.log.events))


if __name__ == "__main__":
    unittest.main()


class TestPointInTimeSafety(unittest.TestCase):
    def test_replay_uses_only_reports_fetched_by_then(self):
        from nightshift.replay import TapeFeed
        from nightshift.models import Snapshot
        rug = {"M": {"history": [{"fetched_at": 1000.0, "top10_pct": 20.0}, {"fetched_at": 5000.0, "top10_pct": 70.0}]}}
        feed = TapeFeed(rug)
        early = asyncio.run(feed.enrich(Snapshot("$M", "M", "P", 500.0, 1.0, 50_000, 0, 0, 0, 0, 120)))
        self.assertEqual(early.safety_error, "no safety report from before this moment")
        mid = asyncio.run(feed.enrich(Snapshot("$M", "M", "P", 2000.0, 1.0, 50_000, 0, 0, 0, 0, 120)))
        self.assertEqual(mid.top10_pct, 20.0)                               # not the later 70%
        legacy = TapeFeed({"M": {"top10_pct": 70.0}})
        asyncio.run(legacy.enrich(Snapshot("$M", "M", "P", 2000.0, 1.0, 50_000, 0, 0, 0, 0, 120)))
        self.assertEqual(legacy.not_point_in_time, 1)
