"""Several rule sets in one session: one feed, one console with a run picker, controls and picks per run."""
import argparse
import asyncio
import json
import random
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from nightshift.agents import Logger
from nightshift.agents.account import AccountRisk
from nightshift.agents.executor import ExitResult
from nightshift.config import load_config
from nightshift.engine import Lane, _carried_balance, _carried_memory, _last_balance, _last_trades, _pause_end, run_lanes
from nightshift.models import Flag, Snapshot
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
        self.assertEqual([x[0] for x in v], ["router_jup", "jup_w20"])      # 24 Nov: the one-wallet base and the one exit
        self.assertEqual(v[0][2], ["live.state_dir=state-router_jup", "run.playbooks=config/playbooks.toml",   # lane still in
                                   "exec.max_concurrent=10", "live.max_exposure_usd=100", "run.prices=jupiter",   # its sample
                                   "risk.reset_on_halt=true"])
        self.assertEqual(v[1][1], "Jupiter data + wild stop 20%")
        self.assertIn("live.state_dir=state-jup_w20", v[1][2])
        self.assertIn("run.playbooks=config/playbooks-wild-stop20.toml", v[1][2])
        self.assertEqual([x for x in v[1][2] if not x.startswith("live.state_dir=") and not x.startswith("run.playbooks=")],
                         v[0][2][2:])                                         # the exit lane is router_jup plus its file
        self.assertEqual(_variants(argparse.Namespace(compare=None)), [("main", "", [])])

    def test_exit_lane_playbooks_differ_from_the_base_in_one_value(self):
        from nightshift.config import load_config, playbooks, book_config
        base = load_config(str(ROOT / "config/live.toml"), {"run": {"playbooks": "config/playbooks.toml", "prices": "jupiter"}})
        books = {b["name"]: book_config(base, b) for b in playbooks(base)}
        self.assertEqual((books["quick"].exec.stop_pct, books["quick"].exec.time_stop_min, books["wild"].exec.stop_pct,
                          books["wild"].exec.trail_after_r), (30.0, 45.0, 30.0, 1.67))
        for path, changed, keys in (("config/playbooks-quick-stop15.toml", "quick", {"stop_pct": 15.0, "stop_max_pct": 15.0}),
                                    ("config/playbooks-quick-240m.toml", "quick", {"time_stop_min": 240.0}),
                                    ("config/playbooks-wild-stop20.toml", "wild", {"stop_pct": 20.0, "stop_max_pct": 20.0,
                                                                                    "trail_after_r": 2.5})):
            cfg = load_config(str(ROOT / "config/live.toml"), {"run": {"playbooks": path, "prices": "jupiter"}})
            got = {b["name"]: book_config(cfg, b) for b in playbooks(cfg)}
            self.assertEqual(sorted(got), ["quick", "wild"], path)
            other = "wild" if changed == "quick" else "quick"
            self.assertEqual(got[other], books[other], f"{path}: the {other} playbook must stay the base's")
            for k, want in keys.items():
                self.assertEqual(getattr(got[changed].exec, k), want, f"{path}: {k}")
            same = {k: v for k, v in vars(got[changed].exec).items() if k not in keys}
            self.assertEqual(same, {k: v for k, v in vars(books[changed].exec).items() if k not in keys}, path)

    def test_no_launch_lane_is_real_next_without_the_launch_check(self):
        import dataclasses
        from nightshift.__main__ import _cfg, _variants
        from nightshift.config import book_config, playbooks
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:                             # the two lanes as config/compare.toml ran them,
            p = Path(d) / "compare.toml"                                      # 30 Oct - 24 Nov (retired 24 Nov: GOING_LIVE.md)
            p.write_text('[[run]]\nid = "real_next"\nprofile = "config/real_profile.toml"\n\n'
                         '[[run]]\nid = "exp_nolaunch"\nprofile = "config/real_profile.toml"\n'
                         'set = ["rug.max_launch_bundle_pct=0", "rug.max_launch_dev_pct=0"]\n')
            extra = {rid: x for rid, _, x in _variants(argparse.Namespace(compare=str(p)))}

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

    def test_profit_counts_from_what_a_carried_lane_began_with(self):
        run = ServedRun("a", "A", Logger(None))
        run.track({"e": "start", "balance": 96.22, "first": 100, "mode": "dry-run"})
        run.track({"e": "equity", "balance": 97.22})
        self.assertEqual((run.public()["start"], run.public()["equity"], run.public()["pnl"]), (100, 97.22, -2.78))
        run = ServedRun("b", "B", Logger(None))                          # real money, or a lane's first session
        run.track({"e": "start", "balance": 76.05, "mode": "real"})
        run.track({"e": "equity", "balance": 77.05})
        self.assertEqual((run.public()["start"], run.public()["pnl"]), (76.05, 1.0))

    def test_a_lane_that_respawned_isnt_listed_as_halted(self):
        """7 Nov: 8 research lanes were trading on new lives while the lane bar and the one console said "halted"."""
        run = ServedRun("a", "A", Logger(None))
        run.track({"e": "start", "balance": 100.0, "mode": "dry-run"})
        run.track({"e": "tick", "clock": "10:00:00"})
        run.track({"e": "halt", "reason": "kill switch: equity $87.57 below $88.00 (-12%)"})
        self.assertEqual(run.public()["status"], "halted")
        run.track({"e": "episode", "n": 1, "reason": "kill switch", "trades": 20, "wins": 8, "pnl": -12.4, "balance": 87.57})
        run.track({"e": "equity", "balance": 100.0})
        self.assertEqual((run.public()["status"], run.public()["equity"]), ("running", 100.0))


class TestCarriedBalance(unittest.TestCase):
    """A paper lane's closed balance carries on through a restart, in step with its daily and drawdown records."""

    def lane(self, d, stamp, on_stop="keep", **over):
        cfg = load_config(ROOT / "config/live.toml", {"run": {"tick_seconds": 0.02, "night_hours": 0.0004, "start_balance": 100},
                                                      "live": {"state_dir": str(Path(d) / "state-a"), "on_stop": on_stop},
                                                      "telegram": {"channels": []}, **over})
        return Lane("a", "A", cfg, Logger(Path(d) / f"a-{stamp}.jsonl"))

    def session(self, d, stamp, ended_on=None, **kw):
        ln = self.lane(d, stamp, **kw)
        asyncio.run(run_lanes([ln], feed=CountingFeed()))
        ln.logger.close()
        if ended_on is not None:                                         # as if a fill closed at this balance
            with open(ln.logger.path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"e": "equity", "t": 9, "balance": ended_on}, separators=(",", ":")) + "\n")
        return ln, next(e for e in ln.logger.events if e["e"] == "start")

    def test_a_restart_carries_the_balance_on(self):
        with tempfile.TemporaryDirectory() as d:
            _, first = self.session(d, "20261030-090000", ended_on=96.22)
            self.assertEqual(first["balance"], 100)
            self.assertNotIn("first", first)
            ln, again = self.session(d, "20261030-100000")
            self.assertEqual((ln.eng.equity.closed, again["balance"], again["first"]), (96.22, 96.22, 100))
            self.assertEqual(ln.eng.equity.start, 96.22)                 # the session's kill switch still counts from here
            self.assertTrue(any("carried on" in e.get("reason", "") for e in ln.logger.events if e["e"] == "health"))
            _, third = self.session(d, "20261030-110000")                # a session with no fills passes it along
            self.assertEqual(third["balance"], 96.22)

    def test_a_restart_cant_use_up_the_days_loss_budget(self):
        with tempfile.TemporaryDirectory() as d:
            limits = {"risk": {"daily_loss_pct": 5, "max_drawdown_pct": 15}}
            self.session(d, "20261030-090000", ended_on=115.0, **limits)
            rec = Path(d) / "state-a" / "risk-paper.json"
            s = json.loads(rec.read_text())
            s.update(day_start=115.0, high_water=115.0)                  # the day began at $115
            rec.write_text(json.dumps(s))
            ln, _ = self.session(d, "20261030-100000", **limits)         # back at $100, this would be 13% down on the day
            self.assertEqual(ln.eng.equity.closed, 115.0)
            self.assertFalse([e for e in ln.logger.events if "limit" in str(e.get("reason", ""))])

    def test_a_lane_that_sells_up_when_it_stops_starts_over(self):
        with tempfile.TemporaryDirectory() as d:
            self.session(d, "20261030-090000", ended_on=96.22, on_stop="flatten")
            _, again = self.session(d, "20261030-100000", on_stop="flatten")
            self.assertEqual(again["balance"], 100)
            self.assertNotIn("first", again)

    def test_a_cleared_state_folder_starts_over(self):
        with tempfile.TemporaryDirectory() as d:
            self.session(d, "20261030-090000", ended_on=96.22)
            shutil.rmtree(Path(d) / "state-a")
            _, again = self.session(d, "20261030-100000")
            self.assertEqual(again["balance"], 100)

    def test_real_money_and_a_funded_dry_run_read_their_wallet(self):
        with tempfile.TemporaryDirectory() as d:
            self.session(d, "20261030-090000", ended_on=96.22)
            ln = self.lane(d, "20261030-100000")
            account = AccountRisk(Path(d) / "state-a" / "risk-paper.json")
            self.assertEqual(_carried_balance(ln, account), 96.22)       # the same lane, on paper
            ln.executor = SimpleNamespace(funded=True)
            self.assertIsNone(_carried_balance(ln, account))
            ln.executor, ln.cfg.run.trade = SimpleNamespace(funded=False), "real"
            self.assertIsNone(_carried_balance(ln, account))
            ln.logger.close()

    def test_the_last_balance_is_this_lanes_newest_readable_one(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "a-20261030-120000.jsonl"
            self.assertIsNone(_last_balance(log))
            (Path(d) / "a-20261030-090000.jsonl").write_text('{"e":"start","balance":100}\n{"e":"equity","balance":90}\n')
            (Path(d) / "a-20261030-100000.jsonl").write_text('{"e": "start", "balance": 90}\n{"e": "equity", "balance": 97}\n'
                                                             '{"e":"equity","balance":98}\n{"e":"mark","t":5}\n{"e":"equity","bala')
            (Path(d) / "a-20261030-110000.jsonl").write_text("")         # crashed before it logged anything
            (Path(d) / "a_b-20261030-115000.jsonl").write_text('{"e":"equity","balance":1}\n')   # another lane
            log.write_text('{"e":"start","balance":55}\n')               # this session's own log
            self.assertEqual(_last_balance(log), 98)


class RealWallet:
    """What a restart sees of real money's executor: a funded wallet, its balance, nothing open."""
    funded, address = True, "WALLET"

    def __init__(self, balance, state_dir):
        self.start_equity, self.positions = balance, {}
        self.state_path = Path(state_dir) / "positions-real-WALLET.json"

    def save_state(self):
        pass

    async def reconcile(self, closed):
        return {}


class TestCarriedMemory(unittest.TestCase):
    """A restart doesn't change when a pause rule fires, in any mode: the closed trades they count, a losing streak and a pause
    still running all come back."""

    START = time.mktime((2026, 10, 1, 12, 0, 0, 0, 0, -1))
    ROLLING = {"rolling_trades": 10, "rolling_loss_pct": 3, "rolling_pause_min": 360}             # exp_rolling
    STREAK = {"loss_streak": 4, "loss_streak_pause_min": 60}                                      # every lane

    def session(self, d, when, rules=None, wallet=None):
        """A session that begins at `when`: the clock is moved there and its log named for that moment, as a real one is.
        wallet: real money's balance, for a session of real money, logged and named the way `tools/real.sh` runs it."""
        state, stamp = Path(d) / "state-a", time.strftime("%Y%m%d-%H%M%S", time.localtime(when))
        cfg = load_config(ROOT / "config/live.toml", {"run": {"start_balance": 100, "trade": "paper" if wallet is None else "real"},
                                                      "telegram": {"channels": []}, "live": {"state_dir": str(state), "on_stop": "keep"},
                                                      "risk": {**self.ROLLING, **self.STREAK} if rules is None else rules})
        ln = (Lane("a", "A", cfg, Logger(Path(d) / f"a-{stamp}.jsonl")) if wallet is None else
              Lane("main", "live", cfg, Logger(Path(d) / f"live-real-{stamp}.jsonl"), RealWallet(wallet, state)))
        self.addCleanup(ln.logger.close)
        stop, real = asyncio.Event(), time.time
        stop.set()
        moved = when - real()
        with mock.patch("time.time", lambda: real() + moved):
            asyncio.run(run_lanes([ln], stop=stop, feed=CountingFeed()))
        ln.eng.account.update(ln.eng.equity.closed, when)                # what a poll does: the lane's risk record now exists
        return ln

    def close(self, ln, when, pnl):
        """A trade closing, booked the way the engine books one."""
        p = SimpleNamespace(id=1, sym="$M", mint="M", t_open=when - 60, entry_reason="", entry_price=1.0, size_pct=3, scaled=False,
                            playbook="", fees_paid=0.0, stop_price=0.7)
        ln.eng._on_exit(ExitResult(p, when, 1.0, 1.0, 3.0, pnl, pnl, 0.0, 0.0, "stop", realized_now=pnl))

    def pauses(self, ln):
        return [e for e in ln.logger.events if e["e"] == "pause"]

    def run_through(self, d, pnls, rules, restarts=(), real=False):
        """The trades, 25 minutes apart, with a restart before each one in `restarts`: which fired a pause, when it ends and what
        it said. real: real money, whose wallet holds what its trades left."""
        fired, ln = [], self.session(d, self.START, rules, wallet=100.0 if real else None)
        for i, pnl in enumerate(pnls):
            when = self.START + (i + 1) * 1500
            if i in restarts:
                ln.logger.close()
                ln = self.session(d, when - 60, rules, wallet=ln.eng.equity.closed if real else None)
            before = ln.eng.paused_until
            self.close(ln, when, pnl)
            if ln.eng.paused_until != before:
                fired.append((i, round(ln.eng.paused_until), self.pauses(ln)[-1]["reason"]))
        return fired

    def test_a_restart_anywhere_fires_the_same_pauses_at_the_same_trades(self):
        rng = random.Random(7)
        pnls = [rng.choice((-1.3, -0.9, -0.5, -0.2, 0.1, 0.4, 0.9)) for _ in range(60)]
        both = {**self.ROLLING, **self.STREAK}
        for real in (False, True):
            for rules, words in ((both, "the last 10 trades lost"), (self.STREAK, "losses in a row")):
                with tempfile.TemporaryDirectory() as d:
                    straight = self.run_through(d, pnls, rules, real=real)
                    self.assertTrue(any(words in f.read_text() for f in Path(d).glob("*.jsonl")))   # or this would prove nothing
                carried = 0
                for restarts in [{k} for k in range(60)] + [set(range(0, 60, 7)), set(range(60))]:
                    with self.subTest(real=real, rule=words, restarts=sorted(restarts)[:3]), tempfile.TemporaryDirectory() as d:
                        self.assertEqual(self.run_through(d, pnls, rules, restarts, real), straight)
                        carried += sum("carried on from the last session: no entries" in f.read_text() for f in Path(d).glob("*.jsonl"))
                self.assertGreater(carried, 3)                           # and some restarts fell inside a running pause

    def test_exp_rollings_last_ten_trades_can_span_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            rolling = {**self.ROLLING, "loss_streak": 0}                 # on its own: six losses in a row would fire the other rule
            a = self.session(d, self.START, rolling)                     # six before, as exp_rolling had on 30 Oct...
            for i in range(6):
                self.close(a, self.START + 60 + i, -0.4)
            b = self.session(d, self.START + 600, rolling)               # ...and four after
            for i in range(3):
                self.close(b, self.START + 660 + i, -0.3)
            self.assertEqual(b.eng.paused_until, 0.0)                    # nine trades: the rule needs ten
            self.close(b, self.START + 700, -0.05)
            self.assertEqual(b.eng.paused_until, self.START + 700 + 360 * 60)
            self.assertIn("the last 10 trades lost $3.35", self.pauses(b)[-1]["reason"])

    def test_carried_trades_stay_out_of_this_sessions_stats(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.session(d, self.START)
            for i in range(3):
                self.close(a, self.START + 60 + i, -1.0)
            b = self.session(d, self.START + 600)
            self.assertEqual((b.eng.equity.earlier, b.eng.equity.pnls, b.eng.equity.loss_streak), ([-1.0, -1.0, -1.0], [], 3))
            self.assertTrue(any("last 3 closed trades" in e.get("reason", "") for e in b.logger.events if e["e"] == "health"))
            self.close(b, self.START + 660, 0.5)
            s = b.eng.equity.stats()
            self.assertEqual((s["trades"], s["wins"], s["losses"], s["expectancy_usd"]), (1, 1, 0, 0.5))
            self.assertEqual(b.eng.equity.loss_streak, 0)                # a win ends the streak, across the restart too

    def test_a_running_pause_carries_on_and_doesnt_start_over(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.session(d, self.START)
            for i in range(4):
                self.close(a, self.START + 60 + i, -1.0)
            end = a.eng.paused_until
            self.assertEqual(end, self.START + 63 + 3600)
            for gap in (600, 1200, 3000):                                # restart after restart: the same end each time
                b = self.session(d, self.START + gap)
                self.assertAlmostEqual(b.eng.paused_until, end, delta=0.5)
                carried = self.pauses(b)[-1]
                self.assertAlmostEqual(b.eng.t0 + carried["until"], end, delta=0.5)
                self.assertIn(f"no entries for {(end - self.START - gap) / 60:.0f}m", carried["reason"])
            over = self.session(d, end + 60)                             # over by the time it's back: it stays over
            self.assertEqual((over.eng.paused_until, self.pauses(over)), (0.0, []))

    def test_a_pause_that_only_gives_its_length_in_words(self):
        with tempfile.TemporaryDirectory() as d:
            stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(self.START))
            log = Path(d) / f"a-{stamp}.jsonl"
            log.write_text('{"e":"pause","t":600.0,"reason":"4 losses in a row: no entries for 60m"}\n')
            self.assertEqual(_last_trades(Path(d) / "a-20261002-000000.jsonl", 4), ([], self.START + 600 + 3600))
            log.write_text('{"e":"pause","t":600.0,"reason":"the last 10 trades lost $3.50 (over 3% of equity): no entries for 360m"}\n')
            self.assertEqual(_last_trades(Path(d) / "a-20261002-000000.jsonl", 4), ([], self.START + 600 + 21600))
            self.assertIsNone(_pause_end({"t": 600.0, "reason": "something else"}))

    def test_the_words_the_engine_logs_today_read_the_same_as_their_deadline(self):
        for rules, trades, words in ((self.STREAK, 4, "losses in a row"), ({**self.ROLLING, "loss_streak": 0}, 10, "the last 10 trades")):
            with tempfile.TemporaryDirectory() as d:
                a = self.session(d, self.START, rules)
                for i in range(trades):
                    self.close(a, self.START + 60 + i, -1.0)
                e = self.pauses(a)[-1]
                self.assertIn(words, e["reason"])
                self.assertAlmostEqual(_pause_end({k: v for k, v in e.items() if k != "until"}), e["until"], delta=0.2)

    def test_every_mode_remembers(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.session(d, self.START)
            for i in range(4):
                self.close(a, self.START + 60 + i, -1.0)
            ln = self.session(d, self.START + 600)

            def remembers(mode):
                trades, until = _carried_memory(ln)
                self.assertEqual(trades, [-1.0] * 4, mode)
                self.assertAlmostEqual(until, a.eng.paused_until, delta=0.5, msg=mode)

            remembers("paper")
            ln.executor = SimpleNamespace(funded=True)
            remembers("a funded dry run")
            ln.cfg.run.trade = "real"
            remembers("real money")
            ln.cfg.live.on_stop = "flatten"
            remembers("a session that sells up when it stops")
            shutil.rmtree(Path(d) / "state-a")
            remembers("its risk record gone: the logs still say")

    def test_real_money_reads_its_wallet_and_keeps_its_pause_state(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.session(d, self.START, self.STREAK, wallet=76.05)
            for i, pnl in enumerate((0.5, -1.0, -1.0, -1.0, -1.0)):
                self.close(a, self.START + 60 + i, pnl)
            end = a.eng.paused_until
            self.assertEqual(end, self.START + 64 + 3600)                # fired before the restart
            b = self.session(d, self.START + 600, self.STREAK, wallet=72.55)
            eng, began = b.eng, next(e for e in b.logger.events if e["e"] == "start")
            self.assertEqual((eng.equity.closed, began["balance"]), (72.55, 72.55))   # the wallet, not the log
            self.assertNotIn("first", began)
            self.assertEqual((eng.equity.earlier, eng.equity.pnls, eng.equity.loss_streak), ([0.5, -1.0, -1.0, -1.0, -1.0], [], 4))
            self.assertAlmostEqual(eng.paused_until, end, delta=0.5)
            self.assertIn("carried on from the last session", self.pauses(b)[-1]["reason"])
            f = Flag(Snapshot("$N", "N", "P", self.START + 700, 1.0, 80_000, 2_000, 20_000, 50, 50, 120), ["spike"], "spike", "spike", 0.6, vol_pct=6.0)
            asyncio.run(eng._consider(self.START + 700, f))              # no new buys while it runs
            self.assertIn("cooling off", eng.last_reason["N"])
            self.close(b, end + 60, -1.0)                                # over: the next loss counts on from the streak
            self.assertEqual(eng.paused_until, end + 60 + 3600)
            self.assertIn("5 losses in a row", self.pauses(b)[-1]["reason"])
            self.assertEqual(eng.equity.stats()["trades"], 1)            # this session's stats are still this session's

    def test_a_losing_streak_comes_back_in_full(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.session(d, self.START, self.STREAK)                 # a win, then losses across three sessions
            self.close(a, self.START + 60, 1.0)
            for i in range(3):
                self.close(a, self.START + 61 + i, -1.0)
            b = self.session(d, self.START + 600, self.STREAK)
            for i in range(3):
                self.close(b, self.START + 660 + i, -1.0)
            c = self.session(d, self.START + 1200, self.STREAK)
            self.assertEqual(c.eng.equity.loss_streak, 6)
            self.assertEqual(c.eng.equity.earlier, [1.0] + [-1.0] * 6)   # back to the last win, and no further

    def test_a_new_life_reads_nothing_from_before_its_last_death(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "a-20261030-120000.jsonl"
            (Path(d) / "a-20261030-090000.jsonl").write_text(          # an old life: three losses, then it died
                '{"e":"exit","t":1,"pnl_usd":-1.0}\n{"e":"exit","t":2,"pnl_usd":-1.0}\n{"e":"exit","t":3,"pnl_usd":-1.0}\n'
                '{"e":"episode","t":4,"n":1,"reason":"kill switch"}\n{"e":"exit","t":5,"pnl_usd":0.5}\n')
            log.write_text("")
            trades, _ = _last_trades(log, 10)
            self.assertEqual(trades, [0.5])                             # only the one trade of the new life, not the dead one's

    def test_a_lane_with_no_pause_rules_reads_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            off = {"rolling_trades": 0, "loss_streak": 0}
            a = self.session(d, self.START, off)
            self.close(a, self.START + 60, -1.0)
            self.assertEqual(self.session(d, self.START + 600, off).eng.equity.earlier, [])

    def test_the_last_trades_are_this_lanes_newest_readable_ones(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "a-20261030-120000.jsonl"
            self.assertEqual(_last_trades(log, 4), ([], 0.0))
            (Path(d) / "a-20261030-090000.jsonl").write_text('{"e":"exit","t":1,"pnl_usd":1.0}\n{"e":"exit","t":2,"pnl_usd":2.0}\n')
            (Path(d) / "a-20261030-100000.jsonl").write_text('{"e": "exit", "t": 1, "pnl_usd": 3.0}\n{"e":"scale","t":2,"pnl_usd":50}\n'
                                                             '{"e":"mark","note":"exit"}\n{"e":"exit","t":3,"pnl_')
            (Path(d) / "a-20261030-110000.jsonl").write_text("")         # crashed before it logged anything
            (Path(d) / "a_b-20261030-115000.jsonl").write_text('{"e":"exit","t":1,"pnl_usd":70}\n')   # another lane
            log.write_text('{"e":"exit","t":1,"pnl_usd":90}\n')          # this session's own log
            self.assertEqual(_last_trades(log, 4)[0], [1.0, 2.0, 3.0])
            self.assertEqual(_last_trades(log, 2)[0], [2.0, 3.0])
            (Path(d) / "a-20261030-080000.jsonl").mkdir()                # can't be read: it isn't reached once there are enough
            self.assertEqual(_last_trades(log, 3)[0], [1.0, 2.0, 3.0])
            with self.assertRaises(OSError):                             # it's needed here: the start stops, no clean slate
                _last_trades(log, 4)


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
