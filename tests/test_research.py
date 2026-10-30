"""The historical research engine (nightshift/research): universe parsing, liquidity, the candle rules, the portfolio
and the walk-forward checks, on made-up data."""
import math
import time
import unittest

from nightshift.research import sim, universe, walkforward as wf

WSOL = "So11111111111111111111111111111111111111112"


def bal(mint, owner, amount):
    return {"mint": mint, "owner": owner, "uiTokenAmount": {"uiAmountString": str(amount)}}


class TestUniverse(unittest.TestCase):
    def test_graduation_is_the_pool_holding_the_token_and_a_quote(self):
        tx = {"blockTime": 1000, "slot": 5, "transaction": {"signatures": ["sig"]},
              "meta": {"err": None, "postTokenBalances": [bal("Coin", "Pool", 206_900_000), bal(WSOL, "Pool", 0),
                                                         bal("Coin", "Someone", 5_000_000)]}}
        tx["meta"]["postTokenBalances"][1] = bal(WSOL, "Pool", 84.99)
        g = universe.parse_migration(tx)
        self.assertEqual((g["mint"], g["pool"], g["quote"], g["token_reserve"], g["quote_reserve"], g["t"]),
                         ("Coin", "Pool", "SOL", 206_900_000, 84.99, 1000))
        self.assertIsNone(universe.parse_migration({**tx, "meta": {**tx["meta"], "err": {"x": 1}}}))
        self.assertIsNone(universe.parse_migration({"meta": {"err": None, "postTokenBalances": [bal("Coin", "Pool", 206_900_000)]}}))

    def test_windows_cover_every_block_and_repeat(self):
        w = universe.windows(0, 86400 * 2)
        self.assertEqual(len(w), 12)                                 # 6 four-hour blocks a day
        self.assertEqual(w, universe.windows(0, 86400 * 2))          # seeded: the same sample every run
        self.assertTrue(all(b - a == universe.WINDOW_S for a, b in w))
        self.assertEqual(sorted({int(a // (4 * 3600)) for a, _ in w}), list(range(12)))


def candles(prices, vols, t0=0.0):
    return [[t0 + k * 300, p, p * 1.001, p * 0.999, p, v] for k, (p, v) in enumerate(zip(prices, vols))]


class TestLiquidity(unittest.TestCase):
    def test_constant_product_from_the_graduation_reserves(self):
        p0 = 85 / 206_900_000 * 100.0                                 # the opening price in dollars (SOL at $100)
        rows = candles([p0, 4 * p0, p0 / 100], [0, 0, 0])
        liq = sim.liquidity(rows, 206_900_000, 85.0, lambda t: 100.0)
        self.assertAlmostEqual(liq[0], 2 * 85 * 100.0, delta=1)        # $17,000: both sides at the opening price
        self.assertAlmostEqual(liq[1] / liq[0], 2.0, places=6)         # the price x4: the reserves x2
        self.assertAlmostEqual(liq[2] / liq[0], 0.1, places=6)         # dumped 99%: a tenth of the liquidity left


class TestCandleRules(unittest.TestCase):
    def series(self, spike_price=1.01, spike_vol=10_000):
        # 30 candles swinging 3% (moving enough to beat costs), then a spike: volume 10x the hour's average, opening
        # at $1.00 and closing at spike_price (the run-up the rules look at)
        rows = candles([1.0 + 0.03 * (k % 2) for k in range(30)], [1000] * 30)
        return rows + [[30 * 300, 1.0, spike_price * 1.001, 0.999, spike_price, spike_vol]]

    def test_spike_found_and_filters(self):
        rows = self.series()
        liq = [50_000] * len(rows)
        s = sim.signals(rows, liq, 0.0, sim.Rules("b"))
        self.assertEqual([x["i"] for x in s], [30])
        self.assertEqual(s[0]["book"], "wild")
        self.assertEqual(sim.signals(rows, [20_000] * len(rows), 0.0, sim.Rules("b")), [])             # under $30k
        self.assertEqual(sim.signals(self.series(spike_price=1.05), liq, 0.0, sim.Rules("b")), [])    # ran +5% > 3%
        self.assertEqual(len(sim.signals(self.series(spike_price=1.05), [200_000] * 31, 0.0, sim.Rules("b"))), 1)  # quick: 10%
        self.assertEqual(sim.signals(rows, liq, rows[-1][0] - 1800, sim.Rules("b")), [])               # < 60 min old
        self.assertEqual(sim.signals(rows, liq, 0.0, sim.Rules("s3", spike=12)), [])

    def test_exits(self):
        rows = self.series() + [[31 * 300, 1.0, 1.0, 0.5, 0.6, 1000]]   # gaps to -40% below the stop
        net, why, _ = sim.exit_of(rows, 30, "wild", 50_000, sim.COSTS["median"])
        self.assertEqual(why, "stop")
        self.assertLess(net, -30)                                    # filled at the stop or worse, plus costs
        up = self.series() + [[31 * 300, 1.0, 1.2, 1.0, 1.18, 1000]]
        net, why, _ = sim.exit_of(up, 30, "quick", 500_000, sim.COSTS["median"])
        self.assertEqual(why, "target")
        self.assertAlmostEqual(net, (1.15 * (1 - 0.0189) - 1) * 100, delta=0.05)   # +15% from the fill, less the exit cost
        self.assertIsNone(sim.exit_of(self.series(), 30, "wild", 50_000, sim.COSTS["median"]))   # no data after


class TestPortfolioAndChecks(unittest.TestCase):
    def sig(self, t, token, net, book="wild", hold=600, week="W1"):
        return {"t": t, "token": token, "net": net, "book": book, "exit_t": t + hold, "why": "time", "week": week}

    def test_limits(self):
        day = time.mktime((2026, 10, 1, 12, 0, 0, 0, 0, -1))
        sigs = [self.sig(day, "A", 10), self.sig(day + 1, "B", 10), self.sig(day + 2, "C", 10, book="quick"),
                self.sig(day + 3, "D", 10, book="quick"),                    # 3 slots full
                self.sig(day + 5000, "A", 10)]                                # A again the same day
        taken, days = wf.portfolio(sigs, sim.Rules("b"))
        self.assertEqual([t["token"] for t in taken], ["A", "B", "C"])
        self.assertAlmostEqual(sum(days.values()), 3 * 3.0 * 0.10, places=6)  # 3 trades of $3, +10% each

    def test_daily_loss_and_rolling_pause(self):
        day = time.mktime((2026, 10, 1, 12, 0, 0, 0, 0, -1))
        losers = [self.sig(day + k * 700, f"T{k}", -80) for k in range(4)]   # each -$2.4: past 5% after the 3rd
        taken, _ = wf.portfolio(losers + [self.sig(day + 4000, "Z", 10)], sim.Rules("b"))
        self.assertNotIn("Z", [t["token"] for t in taken])
        r = sim.Rules("r", rolling=(2, 1.0, 360))
        taken, _ = wf.portfolio([self.sig(day, "A", -30), self.sig(day + 700, "B", -30), self.sig(day + 1400, "C", 10)], r,
                                daily_loss_pct=50)
        self.assertEqual([t["token"] for t in taken], ["A", "B"])           # paused after two losers

    def test_metrics_and_checks(self):
        trades = [dict(self.sig(k * 86400, f"T{k}", 1.0 if k % 2 else -0.5, week=f"W{k // 7}"), usd=3.0,
                       day=time.strftime("%Y-%m-%d", time.localtime(k * 86400))) for k in range(40)]
        trades[0]["net"] = 200.0                                           # one runner
        m = wf.metrics(trades, {t["day"]: t["usd"] * t["net"] / 100 for t in trades})
        self.assertEqual(m["trades"], 40)
        self.assertLess(m["avg_without_top3"], m["avg"])
        checks = dict(wf.passes(m))
        self.assertFalse(checks["100+ trades in distinct tokens"])
        self.assertFalse(checks["no token over a third of the profit"])     # the runner made most of it

    def test_paired_and_forward_selection(self):
        a = [{"token": "A", "day": "d", "net": 5.0}, {"token": "B", "day": "d", "net": 1.0}]
        b = [{"token": "A", "day": "d", "net": 2.0}]
        self.assertEqual(wf.paired(a, b), {"pairs": 1, "mean_diff": 3.0, "only_candidate": 1, "only_baseline": 0})
        by_week = {f"W{k}": {"good": [1.0] * 5 + [2.0] * 5, "bad": [-1.0] * 10} for k in range(6)}
        sel = wf.select_forward(by_week, train_weeks=4)
        self.assertEqual([w[1] for w in sel["weeks"]], ["good", "good"])
        self.assertAlmostEqual(sel["avg"], 1.5)


if __name__ == "__main__":
    unittest.main()


class TestClock(unittest.TestCase):
    """Research dates are New York dates whatever this computer's timezone (frozen, re-audit)."""
    def test_new_york_days_and_hours(self):
        from nightshift.research import clock
        t = clock.at(2026, 9, 26)                                     # midnight 26 Sep in New York = 04:00 UTC (EDT)
        self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.gmtime(t)), "2026-09-26 04:00")
        self.assertEqual((clock.day(t - 1), clock.day(t)), ("2026-09-25", "2026-09-26"))
        self.assertTrue(clock.in_hours("21-7", t) and not clock.in_hours("21-7", t + 8 * 3600))
        self.assertEqual(sim.limit_min("wild"), 240)
        self.assertEqual(sim.limit_min("quick"), 45)
