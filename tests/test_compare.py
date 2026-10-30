"""Several rule sets in one session: one feed, one console with a run picker, controls and picks per run."""
import argparse
import asyncio
import json
import re
import tempfile
import unittest
from pathlib import Path

from nightshift.agents import Logger
from nightshift.config import load_config
from nightshift.engine import Lane, run_lanes
from nightshift.models import Snapshot
from nightshift.picks import Picks
from nightshift.server import ServedRun, serve

ROOT = Path(__file__).resolve().parent.parent
PUMP = "FhkWVS7xSCUrnJwVhtv5vzxXVnnKF8J8qoYxm5LRpump"


class CountingFeed:
    def __init__(self):
        self.polls = 0

    async def step(self, t):
        self.polls += 1
        return [Snapshot("$X", "X", "P", t, 1.0 + self.polls / 1000, 80_000, 2_000, 20_000, 50, 50, 120)]

    def track(self, mints):
        pass

    def untrack(self, mints):
        pass

    async def enrich(self, s):
        return s


def lane(d, rid, **over):
    cfg = load_config(ROOT / "config/live.toml", {"run": {"tick_seconds": 0.02, "night_hours": 0.0004, "start_balance": 100},
                                                  "live": {"state_dir": str(Path(d) / f"state-{rid}")},
                                                  "telegram": {"channels": []}, **over})      # no network in tests
    return Lane(rid, rid.title(), cfg, Logger(None))


class TestLanes(unittest.TestCase):
    def test_one_feed_every_lane_steps_on_each_poll(self):
        with tempfile.TemporaryDirectory() as d:
            feed = CountingFeed()
            lanes = [lane(d, "a"), lane(d, "b", scanner={"min_vol_spike": 2})]
            stats = asyncio.run(run_lanes(lanes, feed=feed))
        ticks = [sum(e["e"] == "tick" for e in ln.logger.events) for ln in lanes]
        self.assertGreater(feed.polls, 3)
        self.assertEqual(ticks, [feed.polls, feed.polls])                # polled once, stepped twice
        self.assertTrue(all(ln.done for ln in lanes))
        self.assertEqual(len(stats), 2)
        self.assertTrue(all(any(e["e"] == "market" for e in ln.logger.events) for ln in lanes))

    def test_flatten_ends_one_lane_only(self):
        with tempfile.TemporaryDirectory() as d:
            from nightshift.agents import PaperExecutor
            lanes = [lane(d, "a"), lane(d, "b")]
            ex = PaperExecutor(lanes[0].cfg.exec)                        # FLATTEN is read only for wallet sessions
            ex.start_equity = 100.0

            async def reconcile(closed):
                return {"book_equity_usd": closed}
            ex.reconcile, ex.save_state = reconcile, (lambda: None)
            lanes[0].executor = ex
            (Path(d) / "state-a").mkdir()
            (Path(d) / "state-a" / "FLATTEN").touch()
            asyncio.run(run_lanes(lanes, feed=CountingFeed()))
            self.assertTrue((Path(d) / "state-a" / "FLATTEN.done").exists())
        a, b = [[e for e in ln.logger.events if e["e"] == "tick"] for ln in lanes]
        self.assertEqual(len(a), 0)                                      # flattened before its first poll
        self.assertGreater(len(b), 3)                                    # the other one ran its whole session


class TestCompareFile(unittest.TestCase):
    def test_shipped_compare_file(self):
        from nightshift.__main__ import _variants
        v = _variants(argparse.Namespace(compare=str(ROOT / "config/compare.toml")))
        self.assertEqual([x[0] for x in v][:4], ["main", "fast_steps", "fast_tp15", "router"])
        self.assertEqual(v[0][2], ["live.state_dir=state-main"])              # the baseline is live.toml as it is
        self.assertEqual(v[1][1], "Fast + sell in steps")
        self.assertIn("live.state_dir=state-fast_steps", v[1][2])
        self.assertIn("exec.ladder=[[50,0.33],[95,0.5]]", v[1][2])
        self.assertIn("run.playbooks=config/playbooks.toml", v[3][2])
        self.assertEqual(_variants(argparse.Namespace(compare=None)), [("main", "", [])])

    def test_no_launch_lane_is_real_next_without_the_launch_check(self):
        import dataclasses
        from nightshift.__main__ import _cfg, _variants
        from nightshift.config import book_config, playbooks
        extra = {rid: x for rid, _, x in _variants(argparse.Namespace(compare=str(ROOT / "config/compare.toml")))}

        def cfg(rid):
            return _cfg(argparse.Namespace(cmd="run", trade="dry-run", set=extra[rid], config=None, feed=None, seed=None,
                                           speed=None, hours=None, balance=None, chain=None))

        def flat(c):
            return {f"{section}.{k}": v for section, keys in dataclasses.asdict(c).items() if isinstance(keys, dict)
                    for k, v in keys.items()}

        base, lane = cfg("real_next"), cfg("exp_nolaunch")
        a, b = flat(base), flat(lane)
        self.assertEqual({k for k in a if a[k] != b[k]},                    # one check off, its own state folder, nothing else
                         {"rug.max_launch_bundle_pct", "rug.max_launch_dev_pct", "live.state_dir"})
        for entry in playbooks(base):                                       # the playbooks inherit it, both ways
            for c, want in ((base, (20.0, 10.0)), (lane, (0.0, 0.0))):
                rug = book_config(c, entry).rug
                self.assertEqual((rug.max_launch_bundle_pct, rug.max_launch_dev_pct), want)


class TestServerRuns(unittest.TestCase):
    def test_picker_streams_controls_and_picks_per_run(self):
        from test_server import free_port, request

        async def go(d):
            port = free_port()
            la, lb = Logger(None), Logger(None)
            la.write({"e": "start", "t": 0, "balance": 100.0, "mode": "dry-run"})
            lb.write({"e": "start", "t": 0, "balance": 100.0, "mode": "dry-run"})
            lb.write({"e": "equity", "t": 9, "balance": 101.5, "trades": 1, "wins": 1})
            pa, pb = Picks(), Picks()
            runs = [ServedRun("shipped", "Shipped rules", la, Path(d) / "a", pa), ServedRun("hold", "Hold up to 60 min", lb, Path(d) / "b", pb)]
            server = await serve(la, port=port, runs=runs)
            try:
                page = (await request(port, "GET", "/"))[2]
                token = re.search(rb'name="ns-token" content="([^"]*)"', page).group(1).decode()
                h = {"Origin": f"http://127.0.0.1:{port}", "X-NS-Token": token}
                listing = json.loads((await request(port, "GET", "/api/runs"))[2])
                log_b = (await request(port, "GET", "/log.jsonl?run=hold"))[2].decode()
                st = (await request(port, "POST", "/api/control", h, b'{"action": "stop", "run": "hold"}'))[0]
                pk = (await request(port, "POST", "/api/pick", h, json.dumps({"address": PUMP, "mode": "check", "run": "hold"}).encode()))[0]
                return listing, log_b, st, pk, pa.items, pb.items
            finally:
                server.close()
        with tempfile.TemporaryDirectory() as d:
            listing, log_b, st, pk, pa, pb = asyncio.run(go(d))
            stopped = [(Path(d) / x / "STOP").exists() for x in ("a", "b")]
        self.assertEqual([r["name"] for r in listing["runs"]], ["Shipped rules", "Hold up to 60 min"])
        self.assertEqual(listing["runs"][1]["pnl"], 1.5)
        self.assertIn('"equity"', log_b)
        self.assertEqual((st, pk), (200, 200))
        self.assertEqual(stopped, [False, True])                          # only the run that was asked
        self.assertEqual((list(pa), list(pb)), ([], [PUMP]))


if __name__ == "__main__":
    unittest.main()


class TestFastPrices(unittest.TestCase):
    """Between polls, open positions are re-priced (Jupiter, seconds old) so stops fire without waiting a poll."""

    def engine(self):
        from nightshift.engine import Engine
        from nightshift.models import SizeDecision
        eng = Engine(load_config(ROOT / "config/live.toml"), None, Logger(None))
        s = Snapshot("$X", "X", "P", 0.0, 1.0, 80_000, 5_000, 20_000, 80, 40, 120)
        y = Snapshot("$Y", "Y", "P", 0.0, 1.0, 80_000, 5_000, 20_000, 80, 40, 120)
        for snap in (s, y):
            self.assertTrue(eng.exec.enter(snap, SizeDecision(True, usd=5, pct=5), "test", 15, 10).ok)
        eng.last_snaps = {"X": s, "Y": y}
        return eng

    def test_stop_fires_on_a_fast_price(self):
        eng = self.engine()
        asyncio.run(eng.step_fast(5.0, {"X": 0.80}))                   # X through its 15% stop; Y has no fresh price
        exits = [e for e in eng.log.events if e["e"] == "exit"]
        self.assertEqual([e["sym"] for e in exits], ["$X"])
        self.assertIn("stop", exits[0]["reason"])
        self.assertEqual([p.sym for p in eng.exec.positions.values()], ["$Y"])   # untouched, not "vanished"
        asyncio.run(eng.step_fast(8.0, {"Y": 1.05}))
        self.assertEqual([e["sym"] for e in eng.log.events if e["e"] == "mark" and e.get("fast")], ["$Y"])
        self.assertEqual(len(eng.exec.positions), 1)                     # +5% fires nothing

    def test_wait_asks_only_while_holding(self):
        from nightshift.engine import _wait_fast
        asked = []

        class Feed:
            async def fast_prices(self, mints):
                asked.append(list(mints))
                return {}
        with tempfile.TemporaryDirectory() as d:
            ln = lane(d, "a")
            from nightshift.engine import Engine
            ln.eng = Engine(ln.cfg, None, ln.logger)
            import time as _t
            asyncio.run(_wait_fast([ln], Feed(), None, _t.time() + 0.3, 0.1))
            self.assertEqual(asked, [])                                  # nothing open: no requests
            ln.eng = self.engine()
            asyncio.run(_wait_fast([ln], Feed(), None, _t.time() + 0.35, 0.1))
        self.assertGreaterEqual(len(asked), 2)
        self.assertEqual(sorted(asked[0]), ["X", "Y"])
