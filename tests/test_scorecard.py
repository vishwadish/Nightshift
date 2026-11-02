"""The scorecard: lane logs in, per-lane stats and the pre-registered tests' current standing out. It judges nothing new."""
import json
import tempfile
import unittest
from pathlib import Path

from nightshift.research import clock
from nightshift.scorecard import build, gate_checks, max_drawdown_pct, read_lane, stats, tg_checks

DAY1 = clock.at(2026, 11, 2)


def write(path, events):
    path.write_text("".join(json.dumps(e) + "\n" for e in events))


def exit_(t, mint, pnl):
    return {"e": "exit", "t": t, "mint": mint, "pnl_usd": pnl}


def lane(trades, baseline=100.0):
    return {"trades": [{"t": t, "mint": m, "pnl": p} for t, m, p in trades], "balance": None, "baseline": baseline}


class TestReadLane(unittest.TestCase):
    def test_reads_trades_balance_and_baseline_and_respects_since(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x-20261102-120000.jsonl"
            write(f, [{"e": "start", "t": 0, "balance": 100.0},
                      exit_(60, "A", -1.0), {"e": "equity", "t": 60, "balance": 99.0},
                      exit_(120, "B", 2.0), {"e": "equity", "t": 120, "balance": 101.0},
                      {"e": "tick", "t": 130}])
            t0 = DAY1 + 12 * 3600
            r = read_lane([f])
            self.assertEqual([x["mint"] for x in r["trades"]], ["A", "B"])
            self.assertEqual((r["balance"], r["baseline"]), (101.0, 100.0))
            r = read_lane([f], since=t0 + 90)                      # the first trade is before the count
            self.assertEqual([x["mint"] for x in r["trades"]], ["B"])
            self.assertEqual(r["baseline"], 101.0)                 # the first balance seen inside the count

    def test_a_half_written_line_is_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "x-20261102-120000.jsonl"
            f.write_text(json.dumps(exit_(60, "A", 1.0)) + "\n" + '{"e":"exi')
            self.assertEqual(len(read_lane([f])["trades"]), 1)


class TestStatsAndGates(unittest.TestCase):
    def test_stats_drawdown_and_worst_day(self):
        trades = [(DAY1 + 3600, "A", 10.0), (DAY1 + 7200, "B", -6.0), (DAY1 + 86400 + 3600, "C", 4.0)]
        s = stats(lane(trades))
        self.assertEqual((s["n"], s["tokens"], s["days"]), (3, 3, 2))
        self.assertAlmostEqual(s["pnl"], 8.0)
        self.assertAlmostEqual(s["dd"], 6 / 110 * 100, places=3)   # peak 110, trough 104
        self.assertAlmostEqual(s["worst_day"], 4 / 104 * 100)      # day 1 +4% of 100; day 2 +4 of 104 is the smaller

    def test_gate_checks_across_weeks(self):
        up = [(DAY1 + i * 86400, f"T{i}", 1.0) for i in range(14)]  # +$1 a day for two weeks
        c = gate_checks(lane(up))
        self.assertEqual(c, {"halves": True, "weeks": True, "worst_day": True, "best3": True, "token_third": True})
        one_whale = lane([(DAY1, "A", 9.0), (DAY1 + 86400, "B", 0.5), (DAY1 + 2 * 86400, "C", 0.5)])
        self.assertFalse(gate_checks(one_whale)["token_third"])    # A is 90% of the profit
        self.assertFalse(gate_checks(one_whale)["best3"])          # nothing left without the best 3

    def test_losing_total_makes_the_share_test_unanswerable(self):
        self.assertIsNone(gate_checks(lane([(DAY1, "A", -1.0)]))["token_third"])

    def test_tg_checks_without_best_needs_a_second_trade(self):
        self.assertIsNone(tg_checks(lane([(DAY1, "A", 2.0)]))["sans_best"])   # one winner, nothing else to judge
        self.assertFalse(tg_checks(lane([(DAY1, "A", -2.0)]))["sans_best"])   # no winner: the mean itself is negative
        c = tg_checks(lane([(DAY1, "A", 5.0), (DAY1 + 60, "B", 1.0)]))
        self.assertTrue(c["sans_best"])
        self.assertFalse(c["trade_half"])                          # A is over half the profit

    def test_drawdown_from_the_baseline_not_from_zero(self):
        self.assertAlmostEqual(max_drawdown_pct([{"t": DAY1, "mint": "A", "pnl": -10.0}], 100.0), 10.0)


class TestBuild(unittest.TestCase):
    def test_builds_a_page_even_from_an_empty_root(self):
        with tempfile.TemporaryDirectory() as d:
            md = build(Path(d), now=DAY1 + 3600)
            self.assertIn("Day 1 of", md)
            self.assertIn("real_next", md)
            self.assertIn("tg_e_combined", md)
            self.assertIn("judged only at the full sample", md)


if __name__ == "__main__":
    unittest.main()
