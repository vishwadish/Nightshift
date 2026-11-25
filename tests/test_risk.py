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

    def test_daily_limit_holds_until_tomorrow_even_when_equity_recovers(self):
        """2 Nov: it was worked out again at every check, so it lifted as soon as the open positions recovered:
        exp_nolaunch stopped "until tomorrow" at 17:55 and was buying again at 18:04."""
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.json"
            a = AccountRisk(path, daily_loss_pct=5)
            self.assertIsNone(a.update(100.0, DAY))
            why = a.update(94.0, DAY + 60)
            self.assertIn("daily loss limit", why)
            self.assertEqual(a.update(101.0, DAY + 120), why)                # back over the line: still stopped
            b = AccountRisk(path, daily_loss_pct=5)                        # and after a restart
            self.assertEqual(b.update(101.0, DAY + 180), why)
            b.reset_lock(101.0)                                            # the hand reset is for the drawdown lock only
            self.assertEqual(b.update(101.0, DAY + 240), why)
            self.assertIsNone(b.update(101.0, DAY + 86400))                # tomorrow starts again

    def test_a_new_life_doesnt_inherit_the_daily_stop(self):
        with tempfile.TemporaryDirectory() as d:
            a = AccountRisk(Path(d) / "r.json", daily_loss_pct=5)
            a.update(100.0, DAY)
            self.assertIn("daily loss limit", a.update(90.0, DAY + 60))
            a.new_life(100.0, DAY + 120)                                   # a fresh bankroll, measured from itself
            self.assertIsNone(a.update(100.0, DAY + 180))

    def test_drawdown_lock_needs_a_hand_reset(self):
        with tempfile.TemporaryDirectory() as d:
            a = AccountRisk(Path(d) / "r.json", max_drawdown_pct=15)
            a.update(100.0, DAY)
            a.update(110.0, DAY + 60)                                      # new high
            self.assertIn("account drawdown limit", a.update(93.0, DAY + 120))   # 15.5% under $110
            self.assertIn("account drawdown limit", a.update(105.0, DAY + 86400 * 2))   # a new day doesn't unlock
            a.reset_lock(105.0)
            self.assertIsNone(a.update(105.0, DAY + 86400 * 2 + 60))

    def test_profit_ceiling_counts_closed_profit_and_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.json"
            a = AccountRisk(path, profit_stop_pct=15)
            self.assertIsNone(a.update(100.0, DAY))
            self.assertIsNone(a.update(130.0, DAY + 60))                   # an open gain isn't banked
            a.book(14.99, DAY + 120)
            self.assertIsNone(a.update(115.0, DAY + 120))
            a.book(0.01, DAY + 180)
            self.assertIn("daily profit ceiling", a.update(115.0, DAY + 180))
            b = AccountRisk(path, profit_stop_pct=15)                      # a restart can't refill it
            self.assertIn("daily profit ceiling", b.update(100.0, DAY + 240))
            b.book(-5.0, DAY + 300)                                        # a later loss doesn't reopen buying today
            self.assertIn("daily profit ceiling", b.update(110.0, DAY + 300))
            self.assertIsNone(b.update(115.0, DAY + 86400))                # tomorrow starts again

    def test_profit_ceiling_off_leaves_the_record_alone(self):
        with tempfile.TemporaryDirectory() as d:
            a = AccountRisk(Path(d) / "r.json")
            a.update(100.0, DAY)
            a.book(50.0, DAY + 60)
            self.assertIsNone(a.update(150.0, DAY + 60))
            self.assertNotIn("day_pnl", a.state)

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

    def test_daily_limit_resumes_only_on_a_new_day(self):
        with tempfile.TemporaryDirectory() as d:
            eng = self.engine(daily_loss_pct=5)
            eng.account = AccountRisk(Path(d) / "r.json", daily_loss_pct=5)
            eng.account.update(eng.equity.start * 1.2, DAY - 60)
            asyncio.run(eng.step(DAY, [clean_snap(price=1.0, t=DAY)]))
            self.assertIn("daily loss limit", eng.risk_block)
            eng.equity.closed = eng.equity.start * 1.2                     # a winner closes: back over the line
            asyncio.run(eng.step(DAY + 60, [clean_snap(price=1.0, t=DAY + 60)]))
            self.assertIn("daily loss limit", eng.risk_block)
            self.assertFalse([e for e in eng.log.events if e["e"] == "resume"])
            asyncio.run(eng.step(DAY + 86400, [clean_snap(price=1.0, t=DAY + 86400)]))
            self.assertIsNone(eng.risk_block)
            self.assertEqual([e["reason"] for e in eng.log.events if e["e"] == "resume"],
                             ["a new day: the daily limits start again"])

    def test_profit_ceiling_stops_new_entries_but_not_exits(self):
        with tempfile.TemporaryDirectory() as d:
            eng = self.engine(daily_profit_stop_pct=15)
            eng.account = AccountRisk(Path(d) / "r.json", profit_stop_pct=15)
            eng.account.update(eng.equity.start, DAY - 60)
            self.buy(eng, "OPEN", DAY - 30)
            self.assertEqual(len(eng.exec.positions), 1)
            eng.account.book(eng.equity.start * 0.15, DAY - 10)            # the day's closed profit reaches the ceiling
            asyncio.run(eng.step(DAY, [clean_snap(mint="OPEN", price=1.0, t=DAY)]))
            self.assertIn("daily profit ceiling", eng.risk_block)
            self.assertTrue(any(e["e"] == "halt" and e.get("account") for e in eng.log.events))
            p = next(iter(eng.exec.positions.values()))                    # what's open still gets its exits: at the stop, it sells
            crash = p.stop_price * 0.5
            for k in range(1, 4):
                asyncio.run(eng.step(DAY + k * 15, [clean_snap(mint="OPEN", price=crash, t=DAY + k * 15)]))
            self.assertEqual(len(eng.exec.positions), 0)
            self.assertIsNotNone(eng.risk_block)


class TestResetOnHalt(unittest.TestCase):
    """Research lanes (risk.reset_on_halt): a stop loss ends a life, not the data (2 Nov). What's open is sold, the
    life's totals are logged, and the lane starts again on a fresh bankroll. Real money never does this."""

    def engine(self, tmp, reset, **risk):
        from nightshift.engine import Engine
        cfg = load_config(ROOT / "config/live.toml", {"exec": {"latency_ticks": 0, "confirm_polls": 0},
                                                      "scanner": {"require_vol": False},
                                                      "risk": {"reset_on_halt": reset, "kill_switch_dd_pct": 1, **risk}})
        cfg.sizer.mode, cfg.sizer.fixed_pct, cfg.sizer.max_position_pct = "fixed_pct", 10, 10
        eng = Engine(cfg, None, Logger(None))
        eng.account = AccountRisk(Path(tmp) / "r.json", max_drawdown_pct=risk.get("max_drawdown_pct", 0.0))
        eng.start(DAY)
        return eng

    def break_a_position(self, eng):
        """Buy, then sit the open position on a loss big enough to trip the kill switch on the next step."""
        asyncio.run(eng._consider(DAY, Flag(clean_snap(mint="M", price=1.0, t=DAY), ["spike"], "spike 3×", "spike 3×", 0.6, vol_pct=6.0)))
        next(iter(eng.exec.positions.values())).stop_price = 0.0          # no exit of its own: the loss just sits
        asyncio.run(eng.step(DAY + 15, [clean_snap(mint="M", price=0.5, t=DAY + 15)]))

    def test_a_stop_starts_a_fresh_life_instead_of_parking_the_lane(self):
        with tempfile.TemporaryDirectory() as d:
            eng = self.engine(d, reset=True)
            self.break_a_position(eng)
            self.assertFalse(eng.halted)                                   # back to trading, not parked
            self.assertEqual(eng.episode, 2)
            self.assertEqual(eng.exec.positions, {})                       # what was open was sold into the dead life
            ep = [e for e in eng.log.events if e["e"] == "episode"][-1]
            self.assertEqual((ep["n"], ep["trades"]), (1, 1))
            self.assertLess(ep["pnl"], 0)
            self.assertEqual(eng.equity.start, eng.cfg.run.start_balance)  # a fresh $100 bankroll, no memory
            self.assertEqual(eng.equity.closed, eng.cfg.run.start_balance)
            self.assertEqual(eng.account.state["day_start"], eng.cfg.run.start_balance)

    def test_without_the_flag_a_stop_parks_the_lane_as_before(self):
        with tempfile.TemporaryDirectory() as d:
            eng = self.engine(d, reset=False)
            self.break_a_position(eng)
            self.assertTrue(eng.halted)
            self.assertEqual(eng.episode, 1)
            self.assertFalse([e for e in eng.log.events if e["e"] == "episode"])

    def test_the_drawdown_lock_also_ends_a_life(self):
        with tempfile.TemporaryDirectory() as d:
            eng = self.engine(d, reset=True, kill_switch_dd_pct=90, max_drawdown_pct=10)   # draw down before the kill switch
            eng.account.update(eng.equity.start * 1.5, DAY - 60)          # a high-water mark well above now
            asyncio.run(eng.step(DAY, [clean_snap(price=1.0, t=DAY)]))
            self.assertFalse(eng.halted)
            self.assertEqual(eng.episode, 2)
            self.assertNotIn("locked", eng.account.state)                 # the lock was cleared for the new life
            self.assertEqual(eng.account.state["high_water"], eng.cfg.run.start_balance)

    def test_real_money_refuses_the_flag(self):
        import argparse
        from nightshift import __main__ as cli
        from nightshift.profile import check_real
        cfg = cli._cfg(argparse.Namespace(cmd="run", trade="real", set=["risk.reset_on_halt=true"], config=None, feed=None,
                                          seed=None, speed=None, hours=None, balance=None, chain=None))
        self.assertTrue(any("reset_on_halt" in b for b in check_real(cfg, 76.0)))

    def test_a_profile_lane_may_not_carry_the_flag(self):
        import argparse
        import re
        import tomllib
        from nightshift.__main__ import _variants
        doc = tomllib.loads((ROOT / "config/compare.toml").read_text())
        profile_lanes = [r["id"] for r in doc["run"] if r.get("profile")]
        self.assertEqual(profile_lanes, [])                                # 24 Nov: the gate lanes were retired (GOING_LIVE.md)
        for r in doc["run"]:                                               # no profile lane carries the flag
            if r.get("profile"):
                self.assertFalse(any("reset_on_halt" in str(s) for s in r.get("set", [])), r["id"])
        # and the parser rejects it outright
        bad = ROOT / "tests" / "fixtures" / "nonexist.toml"
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.toml"
            p.write_text('[[run]]\nid = "x"\nprofile = "config/real_profile.toml"\nset = ["risk.reset_on_halt=true"]\n')
            with self.assertRaises(SystemExit):
                _variants(argparse.Namespace(compare=str(p), chain=None))


if __name__ == "__main__":
    unittest.main()


class TestPickWithNoRecentTrades(unittest.TestCase):
    """A scanner flag always has trades behind it, but a pick doesn't have to."""

    def consider(self, buys, sells):
        from nightshift.engine import Engine
        cfg = load_config(ROOT / "config/live.toml", {"run": {"playbooks": "config/playbooks.toml"}, "exec": {"latency_ticks": 0, "confirm_polls": 0}})
        eng = Engine(cfg, None, Logger(None))
        eng.start(DAY)
        s = clean_snap(mint="Q", price=1.0, t=DAY)
        s.buys_5m, s.sells_5m = buys, sells
        asyncio.run(eng._consider(DAY, Flag(s, ["pick"], "your pick", "your pick", 0.5, vol_pct=6.0)))
        return eng

    def test_no_trades_in_five_minutes_is_refused_not_a_crash(self):
        eng = self.consider(0, 0)
        self.assertEqual(eng.exec.positions, {})
        self.assertIn("buyers 0% of 0 trades", eng.last_reason["Q"])

    def test_too_few_trades_says_the_same_as_ever(self):
        eng = self.consider(3, 1)
        self.assertEqual(eng.exec.positions, {})
        self.assertIn("buyers 75% of 4 trades", eng.last_reason["Q"])

    def test_a_pick_with_enough_trades_gets_past_the_check(self):
        eng = self.consider(60, 20)
        self.assertNotIn("buyers", eng.last_reason.get("Q", ""))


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


class TestRealProfile(unittest.TestCase):
    """Real money can't start without its protections (re-audit item 1)."""
    def cfg(self, *extra):
        import argparse
        from nightshift import __main__ as cli
        return cli._cfg(argparse.Namespace(cmd="run", trade="real", set=list(extra), config=None, feed=None, seed=None,
                                           speed=None, hours=None, balance=None, chain=None))

    def test_the_plain_real_command_gets_the_profile_and_passes(self):
        from nightshift.profile import check_real
        cfg = self.cfg()
        self.assertEqual((cfg.risk.daily_loss_pct, cfg.risk.one_trade_per_token_day, cfg.exec.max_concurrent), (5.0, True, 3))
        self.assertEqual(check_real(cfg, 76.0), [])
        self.assertEqual(cfg.risk.daily_profit_stop_pct, 15.0)              # real money only: see the paper twin's test

    def test_the_profit_ceiling_is_real_money_only_and_cant_be_loosened(self):
        import argparse
        from nightshift import __main__ as cli
        from nightshift.profile import check_real
        for loose in ("risk.daily_profit_stop_pct=0", "risk.daily_profit_stop_pct=20"):
            self.assertTrue(any("daily_profit_stop_pct" in b for b in check_real(self.cfg(loose), 76.0)), loose)
        self.assertEqual(check_real(self.cfg("risk.daily_profit_stop_pct=10"), 76.0), [])     # tightening is fine
        from nightshift.profile import profile_sets                        # a dry-run lane running the profile file, as
        twin = cli._cfg(argparse.Namespace(cmd="run", trade="dry-run",       # real_next did until 24 Nov
                                           set=["live.state_dir=state-real_next", *profile_sets(ROOT / "config/real_profile.toml")],
                                           config=None, feed=None, seed=None, speed=None, hours=None, balance=None, chain=None))
        self.assertEqual(twin.risk.daily_profit_stop_pct, 0.0)              # the paper twin of the profile is the file, unchanged

    def test_loosening_is_refused(self):
        from nightshift.profile import check_real
        for loose, words in (("risk.daily_loss_pct=0", "daily_loss_pct"), ("risk.one_trade_per_token_day=false", "one_trade"),
                             ("exec.max_concurrent=10", "max_concurrent"), ("rug.fail_on_unknown=false", "fail_on_unknown"),
                             ('run.playbook_override=["sizer.fixed_pct=10","sizer.max_position_pct=10"]', "% of equity"),
                             ("live.max_exposure_usd=100", "max_exposure_usd"), ("risk.mark_haircut_pct=0", "haircut")):
            bad = check_real(self.cfg(loose), 76.0)
            self.assertTrue(any(words in b for b in bad), (loose, bad))
        self.assertEqual(check_real(self.cfg("risk.daily_loss_pct=3"), 76.0), [])          # tightening is fine

    def test_too_little_equity_for_the_caps(self):
        from nightshift.profile import check_real
        self.assertTrue(any("max_exposure_usd" in b for b in check_real(self.cfg(), 40.0)))


class TestRiskRecordFailsClosed(unittest.TestCase):
    """A risk record that can't be read or saved stops new entries (re-audit item 3)."""
    def test_corrupt_record(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "risk-real-X.json"
            path.write_text("{not json")
            a = AccountRisk(path, daily_loss_pct=5)
            self.assertIn("can't be read", a.update(100.0, DAY))
            self.assertTrue(a.traded_today("ANY", DAY))
            self.assertEqual(path.read_text(), "{not json")                # left for you to look at, not overwritten

    def test_unwritable_record(self):
        with tempfile.TemporaryDirectory() as d:
            blocker = Path(d) / "file"
            blocker.write_text("x")
            a = AccountRisk(blocker / "risk.json", daily_loss_pct=5)       # its folder is a file: can't save
            a.mark_traded("M", DAY)
            self.assertIn("can't be saved", a.update(100.0, DAY))


class TestStrictReplay(unittest.TestCase):
    def test_unknown_time_reports_are_no_reports(self):
        from nightshift.replay import TapeFeed
        from nightshift.models import Snapshot
        s = asyncio.run(TapeFeed({"M": {"top10_pct": 20.0}}).enrich(Snapshot("$M", "M", "P", 1.0, 1.0, 50_000, 0, 0, 0, 0, 120)))
        self.assertIn("unknown time", s.safety_error)
        s = asyncio.run(TapeFeed({"M": {"top10_pct": 20.0}}, point_in_time=False).enrich(
            Snapshot("$M", "M", "P", 1.0, 1.0, 50_000, 0, 0, 0, 0, 120)))
        self.assertIsNone(s.safety_error)


class TestHaircutAndRollingPause(unittest.TestCase):
    def engine(self, **risk):
        from nightshift.engine import Engine
        cfg = load_config(ROOT / "config/live.toml", {"exec": {"latency_ticks": 0, "confirm_polls": 0},
                                                      "scanner": {"require_vol": False}, "risk": risk})
        eng = Engine(cfg, None, Logger(None))
        eng.start(DAY)
        return eng

    def test_haircut_lowers_marked_equity(self):
        plain, cut = self.engine(), self.engine(mark_haircut_pct=15)
        for eng in (plain, cut):
            asyncio.run(eng._consider(DAY, Flag(clean_snap(price=1.0, t=DAY), ["spike"], "spike", "spike", 0.6, vol_pct=6.0)))
        self.assertEqual(len(cut.exec.positions), 1)
        held = next(iter(cut.exec.positions.values())).cost_open
        self.assertAlmostEqual(plain.marked_equity() - cut.marked_equity(), 0.15 * (held + (plain.marked_equity() - plain.equity.closed)),
                               delta=0.05)

    def test_rolling_pause(self):
        from nightshift.agents.executor import ExitResult
        eng = self.engine(rolling_trades=3, rolling_loss_pct=3, rolling_pause_min=360, loss_streak=0)
        eng.equity.pnls += [-1.5, -1.0]                                   # with this exit's -$1: -$3.50 over 3
        eng.equity.closed = 60.0                                          # 3% of ~$59 = ~$1.77: tripped
        p = type("P", (), {"id": 1, "sym": "$M", "mint": "M", "t_open": DAY, "entry_reason": "", "entry_price": 1.0,
                           "size_pct": 3, "scaled": False, "playbook": "", "fees_paid": 0.0, "stop_price": 0.7})()
        eng._on_exit(ExitResult(p, DAY + 60, 1.0, 1.0, 2.0, -1.0, -10.0, 0.0, 0.02, "stop"))
        self.assertGreaterEqual(eng.paused_until, DAY + 60 + 359 * 60)
        self.assertTrue(any(e["e"] == "pause" and "last 3 trades" in e["reason"] for e in eng.log.events))
