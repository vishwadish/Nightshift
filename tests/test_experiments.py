"""The /experiments page: the side-by-side dry runs summarised from their logs, and the switch checks."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path

from nightshift.agents import Logger
from nightshift.config import load_config
from nightshift.engine import Engine
from nightshift.experiments import exit_label, summarize
from nightshift.models import Snapshot

ROOT = Path(__file__).resolve().parent.parent


def session(d: Path, name: str, stamp: str, events: list[dict]) -> None:
    cfg = {"scanner": {"min_vol_spike": 2.0, "max_run_up_pct": 3}, "exec": {"tp1_r": 1.0, "time_stop_min": 60}}
    lines = [{"e": "start", "t": 0.0, "config": cfg}] + events
    (d / f"{name}-{stamp}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n{\"e\": \"tick\", \"t\"")


def exit_ev(t, sym, usd, pct, reason="time stop 60m"):
    return {"e": "exit", "t": t, "clock": "10:00:00", "sym": sym, "pnl_usd": usd, "pnl_pct": pct, "held_min": 30.0,
            "reason": reason}


class TestReadsOnlyWhatsNew(unittest.TestCase):
    """Logs only grow, so each summary reads on from where the last one stopped (2 Nov: reading 1 GB of logs again took
    26 s at full CPU, every 20 s while /experiments was open, and the one console answered nothing else meanwhile)."""

    def setUp(self):
        from nightshift import experiments
        self.x = experiments
        experiments._parts.clear()
        self.addCleanup(experiments._parts.clear)

    def line(self, e):
        return (json.dumps(e, separators=(",", ":")) + "\n").encode()     # as the Logger writes it

    def fresh(self, files, since=None):
        self.x._parts.clear()
        return self.x._read(files, since)

    def test_a_growing_log_reads_the_same_as_reading_it_fresh(self):
        import random
        rng = random.Random(3)
        kinds = ["mark"] * 12 + ["tick"] * 4 + ["flag", "filter", "exit", "episode", "enter", "market"]
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "lane-20261102-120000.jsonl"
            body = self.line({"e": "start", "t": 0.0, "config": {"exec": {"time_stop_min": 45}}})
            for i in range(1, 600):
                k = rng.choice(kinds)
                e = {"e": k, "t": float(i), "clock": "12:00:00"}
                if k == "filter":
                    e["reason"] = rng.choice(["LP not locked", "mint authority unknown"])
                if k == "exit":
                    e.update(sym=f"$T{i % 5}", pnl_usd=round(rng.uniform(-1, 1), 2), pnl_pct=1.0, held_min=3.0, reason="time stop")
                body += self.line(e)
            for since in (None, time.mktime((2026, 11, 2, 12, 5, 0, 0, 0, -1))):
                with self.subTest(since=since):
                    f.write_bytes(b"")
                    self.x._parts.clear()
                    pos = 0
                    while pos < len(body):                    # written in pieces that cut lines anywhere, read after each
                        pos = min(pos + rng.randint(1, 900), len(body))
                        f.write_bytes(body[:pos])
                        grown = self.x._read([f], since)
                    self.assertEqual(grown, self.fresh([f], since))
                    self.assertGreater(grown["blocked"] + len(grown["trades"]), 20)   # or it would prove nothing

    def test_the_part_already_read_isnt_read_again(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "lane-20261102-120000.jsonl"
            f.write_bytes(self.line({"e": "start", "t": 0.0}) + self.line({"e": "flag", "t": 1.0}))
            self.assertEqual(self.x._read([f])["flags"], 1)
            old = f.read_bytes()
            f.write_bytes(old.replace(b'"flag"', b'"FLAG"') + self.line({"e": "flag", "t": 2.0}))   # same length up to here
            self.assertEqual(self.x._read([f])["flags"], 2)            # the old flag still counts: its bytes weren't re-read

    def test_a_line_cut_off_mid_write_counts_once_its_finished(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "lane-20261102-120000.jsonl"
            whole = self.line({"e": "exit", "t": 5.0, "sym": "$A", "pnl_usd": 1.0, "pnl_pct": 2.0, "reason": "take-profit +15%"})
            f.write_bytes(whole[:20])
            self.assertEqual(self.x._read([f])["trades"], [])
            f.write_bytes(whole)
            self.assertEqual(len(self.x._read([f])["trades"]), 1)
            self.assertEqual(len(self.x._read([f])["trades"]), 1)

    def test_a_last_line_without_its_newline_counts_and_isnt_counted_twice(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "lane-20261102-120000.jsonl"
            whole = self.line({"e": "flag", "t": 5.0})
            f.write_bytes(whole[:-1])                                   # complete, its newline not written yet
            self.assertEqual(self.x._read([f])["flags"], 1)
            f.write_bytes(whole + self.line({"e": "mark", "t": 6.0}))
            self.assertEqual(self.x._read([f])["flags"], 1)

    def test_a_log_rewritten_shorter_is_read_again_from_the_start(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "lane-20261102-120000.jsonl"
            f.write_bytes(self.line({"e": "flag", "t": 1.0}) * 3)
            self.assertEqual(self.x._read([f])["flags"], 3)
            f.write_bytes(self.line({"e": "flag", "t": 1.0}))
            self.assertEqual(self.x._read([f])["flags"], 1)


class TestSummary(unittest.TestCase):
    def test_runs_trades_and_checks(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            session(d, "shipped", "20261028-091036", [exit_ev(60, "$A", -0.2, -2.0, "volume faded 80%"),
                                                      {"e": "filter", "t": 70, "reason": "insider networks hold 23%"}])
            session(d, "hold", "20261028-091036", [exit_ev(60 * i, f"$T{i % 7}", 0.3, 3.0) for i in range(1, 33)])
            session(d, "hold", "20261029-091036", [exit_ev(60, "$Z", 0.1, 1.0, "take-profit +20%")])
            now = time.mktime(time.strptime("20261029-091200", "%Y%m%d-%H%M%S"))
            compare = d / "compare.toml"
            compare.write_text('[[run]]\nid = "shipped"\nname = "Shipped rules"\n[[run]]\nid = "hold"\nname = "Hold"\n'
                               '[[run]]\nid = "hold20"\nname = "Hold + 20%"\n')
            res = summarize(d, now=now, compare=compare)
        shipped, hold, hold20 = res["runs"]
        self.assertEqual((shipped["trades"], shipped["pnl_usd"], shipped["blocked"]), (1, -0.2, 1))
        self.assertEqual(shipped["exits"], [("volume faded", 1)])
        self.assertEqual((hold["trades"], hold["wins"], hold["sessions"]), (33, 33, 2))
        self.assertEqual(hold["status"], "running")                     # last event 1 min before "now"
        self.assertEqual(shipped["status"], "stopped")
        self.assertEqual(hold20["status"], "no data")
        self.assertIn("spike ≥ 2×", hold["rules"])
        checks = {c["label"]: c["ok"] for c in hold["checks"]}
        self.assertTrue(checks["30+ closed trades"])
        self.assertTrue(checks["positive after costs in both halves"])
        self.assertTrue(checks["no token over a third of the profit"])
        self.assertTrue(checks["worst day no worse than the live rules"])
        self.assertEqual(shipped["checks"], [])
        self.assertFalse({c["label"]: c["ok"] for c in hold20["checks"]}["30+ closed trades"])

    def test_exit_labels(self):
        self.assertEqual(exit_label("stop 13% hit"), "stop hit")
        self.assertEqual(exit_label("no follow-through in 20m"), "no follow-through")
        self.assertEqual(exit_label("liquidity pulled (45% gone)"), "liquidity pulled")


class TestEndpoints(unittest.TestCase):
    def test_page_and_api(self):
        from test_server import free_port, request
        from nightshift.server import serve

        import nightshift.server as srv

        async def go():
            port = free_port()
            with tempfile.TemporaryDirectory() as d:
                session(Path(d), "jup_q15", "20261028-091036", [exit_ev(60, "$A", 0.5, 5.0)])
                old, srv.EXPERIMENT_LOGS = srv.EXPERIMENT_LOGS, Path(d)
                server = await serve(Logger(None), port=port)
                try:
                    (Path(d) / "hindsight-20261028.md").write_text("# Hindsight\n\n### Our trades\n")
                    hs = json.loads((await request(port, "GET", "/api/hindsight"))[2])
                    assert hs["name"] == "hindsight-20261028.md" and "Our trades" in hs["markdown"], hs
                    return (await request(port, "GET", "/experiments"), await request(port, "GET", "/api/experiments"),
                            await request(port, "GET", "/api/experiments", {"Host": "evil.example"}))
                finally:
                    server.close()
                    srv.EXPERIMENT_LOGS = old
        page, api, foreign = asyncio.run(go())
        self.assertEqual(json.loads(api[2])["runs"][0]["name"], "router_jup")
        self.assertEqual(page[0], 200)
        self.assertIn(b"Which rules are actually working?", page[2])
        self.assertIn("frame-ancestors http://127.0.0.1:8787 http://localhost:8787;", page[1]["content-security-policy"])
        self.assertEqual(api[0], 200)
        data = json.loads(api[2])
        names = [r["name"] for r in data["runs"]]                       # whatever config/compare.toml lists
        self.assertEqual(names[:2], ["router_jup", "jup_q15"])
        self.assertEqual(data["runs"][1]["trades"], 1)
        self.assertEqual(foreign[0], 403)


class TestMarketSnapshot(unittest.TestCase):
    def test_mood_and_hot_tokens(self):
        eng = Engine(load_config(ROOT / "config/live.toml"), None, Logger(None))
        for i in range(130):                                             # 32 min: the breadth window is 30
            t = 15.0 * i
            snaps = [Snapshot("$UP", "U", "P", t, 1 + i / 1000, 80_000, 9_000, 20_000, 80, 40, 120),
                     Snapshot("$DN", "D", "P", t, 1 - i / 1000, 80_000, 1_500, 20_000, 80, 40, 120),
                     Snapshot("$TINY", "S", "P", t, 1.0, 5_000, 9_000, 20_000, 80, 40, 120)]
            eng.scanner.observe(snaps)
        eng.last_reason["U"] = "too volatile: 30% per 10m (max 14%)"
        m = eng.market_snapshot(snaps)
        self.assertEqual((m["tokens"], m["up"]), (2, 0.5))              # the illiquid one isn't counted
        self.assertEqual([h["sym"] for h in m["hot"]], ["$UP"])          # 5.4x; $DN's 0.9x isn't a spike
        self.assertEqual(m["hot"][0]["note"], "too volatile: 30% per 10m (max 14%)")


class TestLoggerFlush(unittest.TestCase):
    def test_telemetry_reaches_disk_within_seconds(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "log.jsonl"
            lg = Logger(p)
            lg.write({"e": "flag", "t": 1})
            lg._flushed -= 6                                             # 6 s later
            lg.write({"e": "tick", "t": 2})
            self.assertEqual(len(p.read_text().splitlines()), 2)         # the buffered flag went out with it
            lg.close()


if __name__ == "__main__":
    unittest.main()
