"""Hindsight grading (no network) and the falling-knife rule it led to testing."""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from nightshift.agents import Logger
from nightshift.config import load_config
from nightshift.engine import Engine
from nightshift.hindsight import grade, load_decisions, load_tapes, outcome, report
from nightshift.models import Flag, Snapshot

ROOT = Path(__file__).resolve().parent.parent
T0 = time.mktime(time.strptime("2026-10-28 03:00:00", "%Y-%m-%d %H:%M:%S"))
MINT = "FhkWVS7xSCUrnJwVhtv5vzxXVnnKF8J8qoYxm5LRpump"


def candles(prices, start=T0 - 3600):
    """5-minute candles, open = previous close."""
    out, prev = [], prices[0]
    for i, p in enumerate(prices):
        out.append([start + 300 * i, prev, max(prev, p), min(prev, p), p, 1.0])
        prev = p
    return out


class TestGrading(unittest.TestCase):
    def test_target_stop_and_trend(self):
        c = candles([1.25] * 12 + [1.0, 1.05, 1.1, 1.2] + [1.2] * 60)     # fell 20% in the hour before, then +20%
        o = outcome(c, T0, 1.0, {"price": 0.5, "liq": 50_000}, T0 + 10 * 3600)
        self.assertEqual(o["ft15"], 13.0)                                  # +15% target, minus the 2% round trip
        self.assertAlmostEqual(o["trend1h"], -20.0)
        self.assertAlmostEqual(o["rnow"], -50.0)
        self.assertFalse(o["dead"])
        both = [[T0, 1.0, 1.3, 0.8, 1.0, 1]]                               # one candle touches both: the stop counts
        self.assertEqual(outcome(both, T0, 1.0, None, T0 + 3600)["ft15"], -17.0)
        self.assertTrue(outcome(both, T0, 1.0, None, T0 + 3600)["dead"])  # gone from DexScreener

    def test_logs_tapes_and_report(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            clock = lambda t: time.strftime("%H:%M:%S", time.localtime(t))
            (d / "tape-x.jsonl").write_text("\n".join(json.dumps({"t": T0 + 15 * i, "mint": MINT, "sym": "$M", "p": 1.0,
                                                                  "liq": 80_000, "v5": 1, "v1h": 1, "b": 1, "s": 1, "age": 99})
                                                      for i in range(20)))
            log = d / "shipped-x.jsonl"
            log.write_text("\n".join(json.dumps(e) for e in [
                {"e": "flag", "clock": clock(T0), "sym": "$M", "mint": MINT, "reason": "spike 3.1×"},
                {"e": "skip", "clock": clock(T0 + 15), "sym": "$M", "reason": "too volatile: 30% per 10m (max 14%)"},
                {"e": "enter", "clock": clock(T0 + 600), "id": 1, "sym": "$M", "mint": MINT, "price": 1.0, "reason": "spike"},
                {"e": "exit", "clock": clock(T0 + 900), "id": 1, "sym": "$M", "mint": MINT, "price": 1.05, "pnl_pct": 3.0,
                 "held_min": 5, "reason": "volume faded 80%"}]))
            os.utime(log, (T0 + 1000, T0 + 1000))
            series, syms = load_tapes([d / "tape-x.jsonl"])
            ds = load_decisions([log], series, syms)
        self.assertEqual([x["kind"] for x in ds], ["flag", "skip", "enter", "exit"])
        self.assertEqual(ds[1]["mint"], MINT)                              # found through the tape by its symbol
        self.assertEqual(ds[1]["p"], 1.0)
        paths = {MINT: candles([1.0] * 12 + [1.0, 1.2] + [1.2] * 60)}
        g = grade(ds, paths, {MINT: {"price": 1.2, "liq": 60_000}}, now=T0 + 6 * 3600)
        md = report(g, paths, {MINT: {"price": 1.2, "liq": 60_000}}, now=T0 + 6 * 3600)
        for heading in ("Every flagged token", "Skipped, by reason", "too volatile for a stop", "Our trades", "volume faded 80%"):
            self.assertIn(heading, md)


class TestFallingKnife(unittest.TestCase):
    def consider(self, drop_pct, max_drop):
        cfg = load_config(ROOT / "config/live.toml", {"scanner": {"max_drop_pct": max_drop}, "exec": {"latency_ticks": 0}})
        eng = Engine(cfg, None, Logger(None))
        for i in range(260):                                               # 65 min of polls, a steady slide
            t = 15.0 * i
            p = 1.0 * (1 - drop_pct / 100 * i / 259) + (0.004 if i % 2 else -0.004)
            eng.scanner.observe([Snapshot("$K", "K", "P", t, p, 80_000, 9_000, 20_000, 80, 40, 120)])
        s = Snapshot("$K", "K", "P", t, p, 80_000, 9_000, 20_000, 80, 40, 120)
        asyncio.run(eng._consider(t, Flag(s, ["spike"], "spike 5×", "spike 5×", 0.6, vol_pct=6.0)))
        return [e for e in eng.log.events if e["e"] == "skip"]

    def test_down_on_the_hour_is_skipped_only_when_on(self):
        self.assertIn("falling knife: down", self.consider(20, 10)[0]["reason"])
        self.assertFalse(any("falling" in e["reason"] for e in self.consider(20, 0)))   # off by default
        self.assertFalse(any("falling" in e["reason"] for e in self.consider(5, 10)))   # a 5% drift is allowed


if __name__ == "__main__":
    unittest.main()
