"""The morning report's daily limits: closed profit per day, the +15% ceiling and the +5% / +2% floor, from lanes' logs."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from nightshift.daylimits import read_lane, score, section


def write(path, events):
    path.write_text("".join(json.dumps(e) + "\n" for e in events))


def fill(t, balance):
    return {"e": "equity", "t": t, "balance": balance}


def enter(t, i):
    return {"e": "enter", "t": t, "id": i, "mint": f"M{i}"}


def exit_(t, i, pnl):
    return {"e": "exit", "t": t, "id": i, "mint": f"M{i}", "pnl_usd": pnl}


NOON = "20261105-120000"                           # 12:00 local, so these minutes stay on one day
START = {"e": "start", "t": 0, "balance": 100.0}


class TestDayLimits(unittest.TestCase):
    def test_floor_arms_fires_and_scores_the_later_trades(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / f"router-{NOON}.jsonl"
            write(f, [START, enter(60, 1), exit_(120, 1, 6.0), fill(120, 106.0),       # +6%: armed
                      enter(180, 2), exit_(240, 2, -4.5), fill(240, 101.5),            # back to +1.5%: fired here
                      enter(300, 3), exit_(360, 3, -2.0), fill(360, 99.5),             # blocked, and it lost
                      enter(400, 4)])                                                  # blocked, still open
            s = score(*read_lane([f]))
            self.assertEqual((s["days"], s["armed"], s["ceiling"], s["minus"], s["open"]), (1, 1, 0, 0, 1))
            self.assertEqual([(x["blocked"], x["pnl"]) for x in s["fired"]], [(2, -2.0)])

    def test_no_arming_no_floor_and_a_trade_before_it_isnt_blocked(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / f"router-{NOON}.jsonl"
            write(f, [START, enter(60, 1), exit_(120, 1, 4.9), fill(120, 104.9), enter(180, 2), exit_(240, 2, -4.0), fill(240, 100.9)])
            s = score(*read_lane([f]))
            self.assertEqual((s["armed"], s["fired"]), (0, []))

    def test_a_restart_keeps_the_days_running_total(self):
        with tempfile.TemporaryDirectory() as d:
            a = Path(d) / f"router-{NOON}.jsonl"
            b = Path(d) / "router-20261105-130000.jsonl"
            write(a, [START, enter(60, 1), exit_(120, 1, 6.0), fill(120, 106.0)])
            write(b, [START, enter(60, 2), exit_(120, 2, 10.0), fill(120, 110.0)])     # the balance went back to $100
            s = score(*read_lane([a, b]))
            self.assertEqual((s["days"], s["ceiling"], s["fired"]), (1, 1, []))        # +$16 on $100, and no false floor

    def test_a_stepped_sale_counts_when_it_fills_and_a_bad_day_counts(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / f"router-{NOON}.jsonl"
            write(f, [START, enter(60, 1), {"e": "scale", "t": 90, "id": 1, "mint": "M1", "pnl_usd": 5.0}, fill(90, 105.0),   # armed by the step
                      exit_(120, 1, 1.0), fill(120, 101.0),                            # the whole trade +$1: closed profit back to +1%
                      enter(180, 2), exit_(240, 2, -17.0), fill(240, 84.0)])
            s = score(*read_lane([f]))
            self.assertEqual((s["armed"], len(s["fired"]), s["minus"]), (1, 1, 1))
            self.assertEqual(s["fired"][0]["pnl"], -17.0)

    def test_dates_before_the_count_dont_count(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / f"router-{NOON}.jsonl"
            write(f, [START, enter(60, 1), exit_(120, 1, 6.0), fill(120, 106.0)])
            later = time.mktime(time.strptime("20261106", "%Y%m%d"))
            self.assertEqual(score(*read_lane([f]), since=later)["days"], 0)

    def test_section_lists_lanes_with_trades(self):
        with tempfile.TemporaryDirectory() as d:
            compare = Path(d) / "compare.toml"
            compare.write_text('[[run]]\nid = "router"\n[[run]]\nid = "router_jup"\n[[run]]\nid = "quiet"\n')
            write(Path(d) / f"router-{NOON}.jsonl", [START, enter(60, 1), exit_(120, 1, 6.0), fill(120, 106.0),
                                                     enter(180, 2), exit_(240, 2, -5.0), fill(240, 101.0), enter(300, 3)])
            write(Path(d) / f"router_jup-{NOON}.jsonl", [START])
            text = "\n".join(section(Path(d), since=0.0, compare=compare))
            self.assertIn("| router | 1 | 0 | 0 | 1 | 1 | 1 | +0.00 (1 still open) |", text)
            self.assertNotIn("router_jup |", text)
            later = time.mktime(time.strptime("20261106", "%Y%m%d"))
            self.assertIn("No closed trades", "\n".join(section(Path(d), since=later, compare=compare)))


if __name__ == "__main__":
    unittest.main()
