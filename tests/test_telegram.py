"""Public Telegram channels (t.me/s pages, no login) and Jupiter's token lists. No network."""
import asyncio
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

from nightshift.agents import Logger
from nightshift.config import load_config
from nightshift.engine import Lane, run_lanes
from nightshift.feeds.live import parse_jup_tokens
from nightshift.feeds.telegram import TelegramWatcher, parse_page
from nightshift.models import Snapshot
from nightshift.picks import Picks

ROOT = Path(__file__).resolve().parent.parent
PUMP = "51SfaAyrYaR8FpibXT4TXtxEpnZSNoDwYVRojtKupump"
POOL = "5FYtVFTpxNpqwsqJSeonbuZZ8D19UtoKZU63FD3n5DeY"


def post(num, body, when="2026-10-28T14:10:30+00:00"):
    return (f'<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message" '
            f'data-post="calls/{num}"><div class="tgme_widget_message_text js-message_text" dir="auto">{body}</div>'
            f'<a class="tgme_widget_message_date" href="https://t.me/calls/{num}"><time datetime="{when}">14:10</time></a></div></div>')


PAGE = "<html>" + post(7, "gm") + post(8, f"aped <b>$NOTHING</b><br/>CA: {PUMP} &amp; more") + \
       post(9, f'chart <a href="https://dexscreener.com/solana/{POOL}">here</a>') + "</html>"


class TestParse(unittest.TestCase):
    def test_posts_text_and_addresses(self):
        ps = parse_page(PAGE)
        self.assertEqual([p["num"] for p in ps], [7, 8, 9])
        self.assertEqual(ps[1]["text"], f"aped $NOTHING\nCA: {PUMP} & more")
        self.assertEqual(ps[1]["cas"], [PUMP])
        self.assertEqual(ps[2]["cas"], [POOL])                           # from the link: picks resolve it to the token
        self.assertEqual(ps[1]["url"], "https://t.me/calls/8")

    def test_jupiter_lists(self):
        doc = [{"id": PUMP, "organicScore": 91.2}, {"id": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"}, {"x": 1}]
        self.assertEqual(parse_jup_tokens(doc), [(PUMP, 91.2)])         # USDC itself is never a candidate
        self.assertEqual(parse_jup_tokens({"error": "x"}), [])


class TestWatcher(unittest.TestCase):
    def test_new_posts_only_and_remembered(self):
        pages = [PAGE, PAGE + post(10, "news, no token")]
        async def fetch(url):
            self.assertEqual(url, "https://t.me/s/calls")
            return pages.pop(0)
        with tempfile.TemporaryDirectory() as d:
            w = TelegramWatcher(["@calls", "bad handle!"], every_s=60, state_path=Path(d) / "seen.json", fetch=fetch)
            self.assertEqual(w.channels, ["calls"])
            first = asyncio.run(w.poll(0))
            self.assertFalse(w.due(30))
            second = asyncio.run(w.poll(60))
            again = TelegramWatcher(["calls"], state_path=Path(d) / "seen.json")
        self.assertEqual([p["num"] for p in first], [7, 8, 9])            # first look: the latest few
        self.assertEqual([p["num"] for p in second], [10])
        self.assertEqual(again.seen, {"calls": 10})                       # survives a restart: no re-posting


class FakeFeed:
    async def step(self, t):
        return [Snapshot("$X", "X", "P", t, 1.0, 80_000, 2_000, 20_000, 50, 50, 120)]

    def track(self, mints):
        pass

    def untrack(self, mints):
        pass


class OnePost:
    def __init__(self, age_s=30):
        self.done = False
        self.when = datetime.fromtimestamp(time.time() - age_s, timezone.utc).isoformat(timespec="seconds")

    def due(self, now):
        return not self.done

    async def poll(self, now):
        self.done = True
        return parse_page(post(8, f"aped <b>$NOTHING</b><br/>CA: {PUMP} &amp; more", self.when))


class TestIntoTheEngine(unittest.TestCase):
    def run_one(self, mode):
        with tempfile.TemporaryDirectory() as d:
            lanes = []
            for rid in ("a", "b"):
                cfg = load_config(ROOT / "config/live.toml", {"run": {"tick_seconds": 0.02, "night_hours": 0.0002},
                                                              "live": {"state_dir": str(Path(d) / rid)}, "telegram": {"mode": mode}})
                lanes.append(Lane(rid, rid, cfg, Logger(None), picks=Picks()))
            asyncio.run(run_lanes(lanes, feed=FakeFeed(), watcher=OnePost()))
        return lanes

    def test_posts_logged_and_tokens_checked_in_every_lane(self):
        lanes = self.run_one("check")
        for ln in lanes:
            tg = [e for e in ln.logger.events if e["e"] == "tg"]
            self.assertEqual(len(tg), 1)
            self.assertEqual(tg[0]["cas"], [PUMP])
            self.assertTrue(tg[0]["reason"].startswith("@calls: aped $NOTHING"))
            self.assertEqual(ln.picks.items[PUMP]["mode"], "check")       # graded, never bought

    def buy_lanes(self, age_s):
        with tempfile.TemporaryDirectory() as d:
            lanes = []
            for rid, only in (("a", ["calls"]), ("b", ["someone_else"])):
                cfg = load_config(ROOT / "config/live.toml", {"run": {"tick_seconds": 0.02, "night_hours": 0.0002},
                                                              "live": {"state_dir": str(Path(d) / rid)},
                                                              "telegram": {"mode": "buy", "buy_from": only}})
                lanes.append(Lane(rid, rid, cfg, Logger(None), picks=Picks()))
            asyncio.run(run_lanes(lanes, feed=FakeFeed(), watcher=OnePost(age_s)))
        return [ln.picks.items[PUMP]["mode"] for ln in lanes]

    def test_buy_only_from_listed_channels(self):
        self.assertEqual(self.buy_lanes(30), ["buy", "check"])

    def test_an_old_call_is_only_checked(self):
        # a restart re-reads each channel's latest posts: one from an hour ago must not be bought now
        self.assertEqual(self.buy_lanes(3600), ["check", "check"])

    def test_off_means_log_only(self):
        lanes = self.run_one("off")
        self.assertEqual([len(ln.picks.items) for ln in lanes], [0, 0])
        self.assertTrue(all(any(e["e"] == "tg" for e in ln.logger.events) for ln in lanes))


if __name__ == "__main__":
    unittest.main()
