"""The Telegram discovery experiment (nightshift/tgcalls): paper only, kept apart from every other lane. No test touches the network."""
import ast
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from nightshift.agents import Logger
from nightshift.agents.executor import PaperExecutor
from nightshift.config import book_config, playbooks
from nightshift.engine import run_lanes
from nightshift.feeds.http import ApiError
from nightshift.models import SizeDecision, Snapshot
from nightshift.movers import forward
from nightshift.movers.coingecko import Budget
from nightshift.movers.lane import MoversFeed, PaperOnly, Reports, SavedPaperExecutor, assert_paper, assert_paper_lane
from nightshift.movers.monitor import EventLog, Store
from nightshift.movers.trail import TapeIndex
from nightshift.tgcalls.config import TgCfg, load_cfg
from nightshift.tgcalls.facts import Facts, best_pair, candles, change_at, crash_fields, depth_checks, depth_fields, flow_checks, flow_fields, jupiter_snapshots, route_check
from nightshift.tgcalls.lanes import LANES, GatedLane, build_lanes, exit_rules, quick_config
from nightshift.tgcalls.monitor import HORIZONS, TgMonitor
from nightshift.tgcalls.posts import malformed, parse_posts, triage
from nightshift.tgcalls.report import build as build_report
from nightshift.tgcalls.trades import PathLog, board, costs, simulate, test_lane as lane_test

ROOT = Path(__file__).resolve().parent.parent
PKG = ROOT / "nightshift" / "tgcalls"
NOON = time.mktime((2026, 10, 30, 12, 0, 0, 0, 0, -1))
A = "DMfgsDZJjVqDor9j8jNZRiNaL2ZZTPzvnn9hX1GDpump"
B = "Fek7BGWxw9MabKejxFdhEftygFkJXcQjezk99fkTmKaX"
C = "8Lgivur5fsuYUvG7bJkryjfuvQwCkLDTcFcWJ9A9pump"
CHANNEL = "faycalldegen"


def post(num, text, t=NOON, quote=None, edited=False, forwarded=False, channel=CHANNEL):
    """One post, in the page's real markup (copied from t.me/s/faycalldegen)."""
    when = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(t))
    reply = (f'<a class="tgme_widget_message_reply user-color-default" href="https://t.me/{channel}/1"><div class="tgme_widget_message_author accent_color"><span class="tgme_widget_message_author_name" dir="auto">Degen Diary</span></div>'
             f'<div class="tgme_widget_message_text js-message_reply_text" dir="auto">{quote}</div></a>') if quote else ""
    fwd = '<div class="tgme_widget_message_forwarded_from accent_color">Forwarded from</div>' if forwarded else ""
    meta = ',&nbsp;edited &nbsp;' if edited else ''
    return (f'<div class="tgme_widget_message_wrap js-widget_message_wrap"><div class="tgme_widget_message text_not_supported_wrap js-widget_message" data-post="{channel}/{num}">{fwd}{reply}'
            f'<div class="tgme_widget_message_text js-message_text" dir="auto">{text}</div><div class="tgme_widget_message_footer compact js-message_footer"><div class="tgme_widget_message_info short js-message_info">'
            f'<span class="tgme_widget_message_meta"><span class="tgme_widget_message_from_author" dir="auto">Fay</span>{meta}<a class="tgme_widget_message_date" href="https://t.me/{channel}/{num}"><time datetime="{when}" class="time">12:00</time></a></span></div></div></div></div>')


def page(*posts):
    return "<html>" + "".join(posts) + "</html>"


def one(*a, **k):
    return parse_posts(page(post(*a, **k)))[0]


def link(url):
    return f'<a href="{url}" rel="noopener">{url}</a>'


class TestParsing(unittest.TestCase):
    def test_a_post_reads_as_it_is(self):
        p = one(9249, f"{link('https://pump.fun/coin/' + A)}<br/><br/>bundle out i think")
        self.assertEqual((p["num"], p["url"], p["time"][:16], p["t"]), (9249, f"https://t.me/{CHANNEL}/9249", time.strftime("%Y-%m-%dT%H:%M", time.gmtime(NOON)), NOON))
        self.assertEqual(p["cas"], [A])
        self.assertIn("bundle out i think", p["text"])
        self.assertFalse(p["reply"] or p["edited"] or p["forwarded"])

    def test_every_way_this_channel_writes_a_contract(self):
        for text in (f"{link('https://gmgn.ai/sol/token/' + A)}", f"{A}<br/>Aped this dip", f"$PEPE - small gamble - {A}", f"CA: {A}"):
            self.assertEqual(one(1, text)["cas"], [A], text)

    def test_posts_come_oldest_first(self):
        self.assertEqual([p["num"] for p in parse_posts(page(post(3, "c"), post(1, "a"), post(2, "b")))], [1, 2, 3])

    def test_a_replys_quoted_original_isnt_what_the_reply_says(self):
        p = one(9263, "X4", quote=f"{A} Aped this dip")
        self.assertEqual((p["text"], p["cas"], p["reply"]), ("X4", [], True))

    def test_a_reply_can_still_make_its_own_call(self):
        p = one(10, f"{B} this one now", quote=f"{A} old one")
        self.assertEqual((p["cas"], p["reply"]), ([B], True))

    def test_edited_and_forwarded_are_noticed(self):
        self.assertTrue(one(1, "x", edited=True)["edited"])
        self.assertTrue(one(1, "x", forwarded=True)["forwarded"])
        self.assertFalse(one(1, "not edited at all")["edited"])

    def test_the_current_parser_would_be_fooled_by_a_quote(self):
        from nightshift.feeds.telegram import parse_page
        raw = parse_page(page(post(9263, "X4", quote=f"{A} Aped this dip")))[0]
        self.assertEqual(raw["cas"], [A])                                # which is why posts.py takes the quote out first


class TestContracts(unittest.TestCase):
    def test_a_malformed_address_is_rejected_and_counted(self):
        bad = A[:20] + "0OIl" + A[24:]                                   # not base58
        self.assertEqual(one(1, bad)["cas"], [])
        self.assertEqual(malformed("1" * 40), ["1" * 40])                # base58, but not 32 bytes
        self.assertEqual(malformed(f"{A} and https://x.com/{'1' * 40}"), [])    # a good one, and a URL isn't an address

    def test_the_currencies_themselves_arent_calls(self):
        self.assertEqual(one(1, "So11111111111111111111111111111111111111112")["cas"], [])

    def test_evm_and_robinhood_chain_contracts_are_ignored(self):
        p = one(9253, "Watching this OG $4 0xFA8FD0595065242a4527bAE9A7bEFbCE57fdAd89 Dyor 8k MC")
        self.assertEqual(p["cas"], [])
        self.assertEqual(triage(p, {}, NOON), ("evm_only", []))


class TestTriage(unittest.TestCase):
    def go(self, text, known=(), late=30.0, **k):
        return triage(one(1, text, **k), set(known), NOON + late)

    def test_a_first_mention_is_a_call(self):
        self.assertEqual(self.go(f"{A} Aped this dip"), ("call", [A]))

    def test_a_post_with_several_new_contracts_makes_several_calls(self):
        self.assertEqual(self.go(f"{A} and {B}"), ("call", [A, B]))
        self.assertEqual(self.go(f"{A} and {B}", known=[A]), ("call", [B]))

    def test_a_repost_isnt_a_call(self):
        self.assertEqual(self.go(f"$PEPE small gamble {A}", known=[A]), ("duplicate", []))

    def test_result_only_messages_are_ignored(self):
        for text in ("X4", "X4, hj jet", "x12 🔥🔥", "X2, x10 coming pls", "12x", "+340%"):
            self.assertEqual(self.go(text), ("result_only", []), text)

    def test_a_result_figure_in_a_replys_own_words_doesnt_need_the_quote(self):
        p = one(9263, "X4", quote=f"{A} Aped this dip")
        self.assertEqual(triage(p, {A}, NOON), ("result_only", []))

    def test_ordinary_chat_isnt_mistaken_for_a_result(self):
        self.assertEqual(self.go("he is dev https://x.com/Mr_Lumus"), ("no_contract", []))
        self.assertEqual(self.go("1m views and reposted by elonmusk"), ("no_contract", []))

    def test_a_call_that_hopes_for_a_multiple_is_still_a_call(self):
        self.assertEqual(self.go(f"{A} could 100x"), ("call", [A]))
        self.assertEqual(self.go(f"{A} 9k mc"), ("call", [A]))

    def test_victory_claims_and_recaps_arent_calls(self):
        for text in (f"{A} did X4 from my call", f"Achievement Unlocked : x9! made a x9+ call on {A}", f"Top calls this week: {A}", f"{A} {B} {C} x4 x12 x2"):
            self.assertEqual(self.go(text)[0], "retrospective", text)

    def test_an_edited_victory_claim_isnt_a_call(self):
        self.assertEqual(self.go(f"{A} X4", edited=True), ("edited_claim", []))

    def test_an_edited_post_first_seen_late_cant_be_trusted(self):
        self.assertEqual(self.go(f"{A} Aped this", edited=True, late=601.0), ("edited_claim", []))

    def test_an_edited_post_seen_at_once_is_still_a_call(self):
        self.assertEqual(self.go(f"{A} Aped this", edited=True, late=30.0), ("call", [A]))


class Fake:
    """What the monitor talks to, with a moved clock and no network."""

    def __init__(self, d, cfg_over=None, pages=None):
        self.d, self.now = Path(d), NOON
        self.cfg = TgCfg(**{"state_dir": f"{d}/state", "log_dir": f"{d}/logs", "tape_dir": f"{d}/tape", "backfill_pages": 2, **(cfg_over or {})})
        (self.d / "tape").mkdir(exist_ok=True)
        self.pages, self.fetched, self.down, self.market, self.route = pages or {}, [], False, {}, {"route": True, "roundtrip_cost_pct": 1.0}
        self.ds_down, self.jup_down, self.jup = False, False, {}
        self.build()

    def build(self):
        self.store = Store(self.cfg.state_path / "calls.json")
        self.log = EventLog(self.d / "logs" / "monitor.jsonl")
        facts = StubFacts()
        feed = MoversFeed(Reports(http=StubHTTP()))
        feed.enrich = self.enrich

        async def fetch(url):
            self.fetched.append(url)
            if self.down:
                raise OSError("telegram down")
            return self.pages.get(url.split("?before=")[-1] if "?before=" in url else "latest", "<html>nothing</html>")

        async def pairs(mints, now):
            if self.ds_down:
                raise OSError("dexscreener down")
            return {m: snap(m, now, *self.market[m]) for m in mints if m in self.market}

        async def quote(mint):
            return self.route

        async def nosleep(_):
            return None

        async def jup_market(mints, now):
            if self.jup_down:
                raise OSError("jupiter down")
            return {m: Snapshot("$C", m, "", now, self.jup[m][0], self.jup[m][1], 0.0, 0.0, 0, 0, 30.0, mcap=3000.0) for m in mints if m in self.jup}
        self.m = TgMonitor(self.cfg, self.store, self.log, TapeIndex(self.cfg.tape_path), quick_config(f"{self.cfg.state_path}-b"), feed, facts, pairs, quote, fetch=fetch, clock=lambda: self.now, sleep=nosleep, jup_market=jup_market)

    async def enrich(self, s):
        for k, v in CLEAN.items():
            setattr(s, k, v)
        return s

    def go(self, coro):
        return asyncio.run(coro)

    def events(self):
        return [json.loads(x) for x in (self.d / "logs" / "monitor.jsonl").read_text().splitlines()]

    def close(self):
        self.log.close()


class StubHTTP:
    async def get_json(self, url, retries=0):
        return None


CLEAN = {"mint_revoked": True, "freeze_revoked": True, "lp_locked_pct": 100.0, "lp_lock_days": 9999.0, "dev_wallet_pct": 1.0, "top10_pct": 20.0, "rugcheck_score": 10.0, "danger_flags": [], "risky_extensions": [],
         "insider_pct": 1.0, "holders": 5000, "rugged": False, "na_checks": ["dev selling", "launch bundles", "creator's launch buy", "launch snipers"]}
GOOD_FACTS = {"t": NOON, "market_cap_usd": 5e6, "liquidity_usd": 500_000.0, "liquidity_to_market_cap_pct": 10.0, "buyers_5m": 40, "sellers_5m": 20, "top_buyer_pct": 10.0, "churn_pct": 20.0, "flow_window_covered": True,
              "price_change_6h_pct": 5.0, "price_change_12h_pct": 5.0, "price_change_24h_pct": 5.0, "price_change_6h_pct_applies": True, "price_change_12h_pct_applies": True, "price_change_24h_pct_applies": True,
              "txns_5m": 80, "route": {"route": True, "roundtrip_cost_pct": 1.0}}


class StubFacts:
    def __init__(self, f=None):
        self.f, self.api, self.calls = {**GOOD_FACTS, **(f or {})}, {}, 0

    def count(self, source, ok):
        row = self.api.setdefault(source, {"calls": 0, "failures": 0})
        row["calls"] += 1
        row["failures"] += 0 if ok else 1

    async def get(self, s):
        self.calls += 1
        return self.f


def snap(mint, t, price=1.0, liq=500_000.0, v5=5000.0, buys=60, sells=20):
    return Snapshot("$X", mint, "PAIR", t, price, liq, v5, 20_000.0, buys, sells, 5000.0)


class WithFake(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.d = self._tmp.name

    def fake(self, **k):
        f = Fake(self.d, **k)
        self.addCleanup(f.close)
        return f


class TestMonitor(WithFake):
    def started(self, pages=None, **k):
        f = self.fake(pages={"latest": page(post(5, "before the start"))} if pages is None else pages, **k)
        f.store.data.update(started_at=NOON, backfilled=True, last_id=5)
        return f

    def test_a_first_call_is_recorded_and_watched_and_thats_all(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} Aped this dip", t=NOON - 40))
        f.market[A] = (1.0, 500_000.0)
        f.go(f.m.poll_channel())
        c = f.store.data["calls"][0]
        self.assertEqual((c["mint"], c["id"], c["url"], c["t_msg"], c["delay_s"], c["late"], c["category"]), (A, 6, f"https://t.me/{CHANNEL}/6", NOON - 40, 40.0, False, "tradable"))
        self.assertIn("Aped this dip", c["text"])                        # the original text, kept for research
        self.assertIn(A, f.m.feed.watch)
        self.assertEqual(f.m.feed.picks if hasattr(f.m.feed, "picks") else None, None)    # no pick: nothing can buy because of the post
        self.assertEqual(c["evaluation"]["playbook"], "quick")
        self.assertTrue(c["evaluation"]["passed"])

    def test_every_post_is_kept_with_what_was_decided(self):
        f = self.started()
        f.pages["latest"] = page(post(6, "X4"), post(7, f"{A} go"), post(8, f"again {A}"), post(9, "0xFA8FD0595065242a4527bAE9A7bEFbCE57fdAd89"))
        f.go(f.m.poll_channel())
        self.assertEqual(f.store.data["kinds"], {"result_only": 1, "call": 1, "duplicate": 1, "evm_only": 1})
        self.assertEqual([(e["id"], e["kind"]) for e in f.events() if e["e"] == "post"], [(6, "result_only"), (7, "call"), (8, "duplicate"), (9, "evm_only")])
        self.assertEqual(next(e for e in f.events() if e["e"] == "post")["text"], "X4")

    def test_a_contract_in_an_ignored_post_is_still_known(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} did X4 from my call"), post(7, f"{A} now aping"))
        f.go(f.m.poll_channel())
        self.assertEqual(f.store.data["calls"], [])
        self.assertEqual(f.store.data["kinds"], {"retrospective": 1, "duplicate": 1})

    def test_restart_keeps_ids_contracts_and_calls(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))
        f.market[A] = (1.0, 500_000.0)
        f.go(f.m.poll_channel())
        pages = f.pages
        f.close()
        g = self.fake(pages=pages)
        self.assertEqual((g.store.data["last_id"], len(g.store.data["calls"]), g.store.data["started_at"]), (6, 1, NOON))
        self.assertIn(A, g.m.feed.watch)                                 # back on the lanes' watch list
        g.pages["latest"] = page(post(6, f"{A} go"), post(7, f"{A} again"))
        g.go(g.m.poll_channel())
        self.assertEqual(len(g.store.data["calls"]), 1)                  # 6 isn't read twice, and 7 is a repost
        self.assertEqual(g.store.data["kinds"], {"call": 1, "duplicate": 1})

    def test_a_post_edited_after_it_was_read_isnt_read_again(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))
        f.go(f.m.poll_channel())
        f.pages["latest"] = page(post(6, f"{A} X12 called it", edited=True))
        f.go(f.m.poll_channel())
        self.assertEqual(f.store.data["kinds"], {"call": 1})

    def test_history_teaches_it_what_was_called_and_nothing_from_it_is_scored(self):
        f = self.fake(pages={"latest": page(post(9, f"{A} old call"), post(10, "chat")), "9": page(post(7, f"{B} older call"), post(8, "chat"))})
        f.go(f.m.backfill())
        d = f.store.data
        self.assertTrue(d["backfilled"])
        self.assertEqual((d["last_id"], d["started_at"], d["calls"]), (10, NOON, []))
        self.assertEqual(set(d["known"]), {A, B})
        self.assertTrue(d["known"][A]["pre_start"])
        f.pages["latest"] = page(post(11, f"{A} back again"), post(12, f"{C} new"))
        f.go(f.m.poll_channel())
        self.assertEqual([c["mint"] for c in f.store.data["calls"]], [C])

    def test_stopping_during_the_history_read_stops_it_and_it_starts_again_next_time(self):
        f = self.fake(pages={"latest": page(post(9, f"{A} old call")), "9": page(post(7, "chat"))}, cfg_over={"backfill_pages": 40})
        stop = asyncio.Event()

        async def stop_soon(_):
            stop.set()
        f.m.sleep = stop_soon
        f.go(f.m.backfill(stop))
        self.assertEqual(len(f.fetched), 1)                              # one page read, then it listened
        self.assertFalse(f.store.data["backfilled"])
        self.assertIsNone(f.store.data["started_at"])                    # nothing counts until the history has all been read

    def test_failures_wait_longer_each_time_up_to_a_cap_then_recover(self):
        f = self.started(cfg_over={"poll_seconds": 60.0, "backoff_max_seconds": 300.0})
        f.down = True
        waits = []
        for _ in range(4):
            f.go(f.m.poll_channel())
            waits.append(f.m.next_poll - f.now)
        self.assertEqual(waits, [120.0, 240.0, 300.0, 300.0])
        self.assertEqual(f.store.data["api"]["telegram"], {"calls": 4, "failures": 4})
        f.down = False
        f.pages["latest"] = page(post(6, "chat"))
        f.go(f.m.poll_channel())
        self.assertEqual(f.m.next_poll - f.now, 60.0)

    def test_a_page_with_no_posts_is_a_failure_not_silence(self):
        f = self.started()
        f.pages["latest"] = "<html>blocked</html>"
        f.go(f.m.poll_channel())
        self.assertEqual(f.m.fails, 1)
        self.assertEqual(f.store.data["api"]["telegram"], {"calls": 1, "failures": 1})
        self.assertIn("couldn't read the channel", f.store.data["warnings"][-1][1])

    def test_a_telegram_failure_doesnt_stop_prices(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))
        f.market[A] = (1.0, 500_000.0)
        f.go(f.m.poll_channel())
        f.down = True
        f.now += 120

        async def run():
            stop = asyncio.Event()
            task = asyncio.ensure_future(f.m.run(stop))
            await asyncio.sleep(0.05)
            stop.set()
            await task
        f.go(run())
        self.assertEqual(f.m.fails, 1)
        self.assertEqual(len(PathLog(f.cfg.log_path / "paths").read(A)), 1)

    def test_more_than_a_page_of_new_posts_reads_back_to_them(self):
        f = self.started()
        f.pages["latest"] = page(post(30, f"{A} newest"))
        f.pages["30"] = page(post(6, f"{B} missed while we were away", t=NOON - 3600))
        f.go(f.m.poll_channel())
        got = {c["mint"]: c for c in f.store.data["calls"]}
        self.assertEqual(set(got), {A, B})
        self.assertTrue(got[B]["late"])                                  # recorded, and left out of the latency results
        self.assertFalse(got[A]["late"])

    def test_a_failed_lookup_cant_lose_the_call(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))

        async def boom(*a):
            raise RuntimeError("look-up failed")
        f.m.pairs = boom
        f.go(f.m.poll_channel())
        self.assertEqual(len(f.store.data["calls"]), 1)
        self.assertIn("first look incomplete", f.store.data["calls"][0]["warnings"][0])

    def test_nightshift_seeing_it_first_or_later_is_recorded(self):
        f = self.started()
        with open(f.d / "tape" / "tape-20261030-090000.jsonl", "w") as fh:
            fh.write(json.dumps({"t": NOON - 3600, "mint": "other", "p": 1.0}) + "\n")
            fh.write(json.dumps({"t": NOON - 1800, "mint": A, "p": 0.7}) + "\n")
        f.m.tape.update()
        f.pages["latest"] = page(post(6, f"{A} go"), post(7, f"{B} go"))
        f.go(f.m.poll_channel())
        got = {c["mint"]: c["nightshift_at_call"] for c in f.store.data["calls"]}
        self.assertEqual((got[A]["seen"], got[A]["first_t"], got[A]["lead_s"]), (True, NOON - 1800, -1800.0))
        self.assertFalse(got[B]["seen"])

    def test_the_first_market_look_happens_once_when_a_pool_appears(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))
        f.go(f.m.poll_channel())
        c = f.store.data["calls"][0]
        self.assertEqual(c["category"], "no_pool")
        f.now += 60
        f.market[A] = (2.0, 500_000.0)
        f.go(f.m.prices())
        look, liq = c["market"]["t"], c["market"]["liq"]
        self.assertEqual((look, liq, c["category"]), (f.now, 500_000, "tradable"))
        f.now += 60
        f.market[A] = (2.0, 900_000.0)
        f.go(f.m.prices())
        self.assertEqual((c["market"]["t"], c["market"]["liq"]), (look, liq))   # as it stood then: never read again

    def test_a_token_is_untradeable_for_a_reason(self):
        for market, route, want in (((1.0, 10_000.0), {"route": True, "roundtrip_cost_pct": 1.0}, "thin_pool"), ((1.0, 500_000.0), {"route": False}, "no_route"),
                                    ((1.0, 500_000.0), None, "route_unknown"), ((1.0, 500_000.0), {"route": True, "roundtrip_cost_pct": 4.5}, "route_too_costly")):
            with self.subTest(want), tempfile.TemporaryDirectory() as d:
                f = Fake(d, pages={"latest": page(post(6, f"{A} go"))})
                self.addCleanup(f.close)
                f.store.data.update(backfilled=True, last_id=5)
                f.market[A], f.route = market, route
                f.go(f.m.poll_channel())
                self.assertEqual(f.store.data["calls"][0]["category"], want)

    def test_no_pool_on_a_good_poll_and_no_poll_at_all_read_differently(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))
        f.go(f.m.poll_channel())
        f.go(f.m.prices())                                               # asked, no pool
        f.ds_down = True
        f.now += 30
        f.go(f.m.prices())                                               # didn't get to ask
        rows = PathLog(f.cfg.log_path / "paths").read(A)
        self.assertEqual([r[1] for r in rows], [None])
        self.assertEqual(f.store.data["api"]["dexscreener"], {"calls": 2, "failures": 1})

    def test_a_token_on_a_launch_curve_is_followed_on_jupiters_price(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))
        f.jup[A] = (0.001, 3000.0)
        f.go(f.m.poll_channel())
        c = f.store.data["calls"][0]
        self.assertEqual((c["category"], c["market"]["source"], c["market"]["liq"]), ("thin_pool", "jupiter", 3000))   # seen, and untradeable by the rules
        f.go(f.m.prices())
        f.now += 61
        f.jup[A] = (0.002, 3000.0)
        f.go(f.m.prices())
        self.assertEqual(c["forward"]["marks"]["1m"]["gross_pct"], 100.0)
        self.assertEqual([r[1] for r in PathLog(f.cfg.log_path / "paths").read(A)], [0.001, 0.002])

    def test_a_curve_token_that_graduates_moves_to_dexscreeners_price(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))
        f.jup[A] = (0.001, 3000.0)
        f.go(f.m.poll_channel())
        f.market[A] = (0.002, 90_000.0)
        f.now += 30
        f.go(f.m.prices())
        self.assertEqual(PathLog(f.cfg.log_path / "paths").read(A)[-1][1:], [0.002, 90000])
        self.assertEqual(f.store.data["calls"][0]["market"]["source"], "jupiter")   # the first look stays as it was

    def test_no_market_anywhere_reads_as_no_market(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))
        f.go(f.m.poll_channel())
        f.go(f.m.prices())
        self.assertEqual(f.store.data["calls"][0]["category"], "no_pool")
        self.assertEqual(PathLog(f.cfg.log_path / "paths").read(A)[0][1], None)

    def test_jupiter_failing_leaves_a_hole_not_a_vanished_pool(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))
        f.jup[A] = (0.001, 3000.0)
        f.go(f.m.poll_channel())
        f.go(f.m.prices())
        f.jup_down = True
        for _ in range(4):
            f.now += 30
            f.go(f.m.prices())
        self.assertEqual([r[1] for r in PathLog(f.cfg.log_path / "paths").read(A)], [0.001])
        self.assertEqual(f.store.data["api"]["jupiter"]["failures"], 4)

    def test_a_token_leaves_the_watch_list_after_its_day_but_prices_go_on_a_little(self):
        f = self.started()
        f.pages["latest"] = page(post(6, f"{A} go"))
        f.market[A] = (1.0, 500_000.0)
        f.go(f.m.poll_channel())
        f.now += 24.1 * 3600
        f.go(f.m.prices())
        self.assertNotIn(A, f.m.feed.watch)
        self.assertEqual(len(PathLog(f.cfg.log_path / "paths").read(A)), 1)   # still priced, to finish any trade under way
        f.now += 2 * 3600
        f.go(f.m.prices())
        self.assertEqual(len(PathLog(f.cfg.log_path / "paths").read(A)), 1)

    def test_a_full_watch_list_turns_a_call_away_and_counts_it(self):
        f = self.started(cfg_over={"max_watch": 1})
        f.pages["latest"] = page(post(6, f"{A} go"), post(7, f"{B} go"))
        f.go(f.m.poll_channel())
        self.assertEqual(f.store.data["turned_away"], 1)
        self.assertNotIn(B, f.m.feed.watch)
        self.assertEqual(len(f.store.data["calls"]), 2)                  # still recorded, and lane A still follows it


class TestForwardFromACall(unittest.TestCase):
    def test_lane_a_records_every_horizon_with_best_and_worst(self):
        ec = quick_config("/tmp/unused").exec
        fw = forward.start(1000.0, 0.0)
        for t, p in ((1000, 100.0), (1030, 130.0), (1060, 110.0), (1300, 90.0), (1900, 120.0), (2800, 80.0), (4600, 150.0), (15400, 200.0), (87400, 50.0)):
            forward.update(fw, t, p, 1e6, ec, 3.0, horizons=HORIZONS)
        self.assertEqual({k: fw["marks"][k]["gross_pct"] for k, _ in HORIZONS}, {"1m": 10.0, "5m": -10.0, "15m": 20.0, "30m": -20.0, "60m": 50.0, "4h": 100.0, "24h": -50.0})
        self.assertEqual((fw["marks"]["1m"]["mfe_pct"], fw["marks"]["1m"]["mae_pct"]), (30.0, 0.0))
        self.assertEqual((fw["marks"]["24h"]["mfe_pct"], fw["marks"]["24h"]["mae_pct"]), (100.0, -50.0))
        self.assertTrue(fw["done"])

    def test_a_one_minute_mark_read_late_says_so(self):
        ec = quick_config("/tmp/unused").exec
        fw = forward.start(1000.0, 0.0)
        forward.update(fw, 1000, 100.0, 1e6, ec, 3.0, horizons=HORIZONS)
        forward.update(fw, 1130, 110.0, 1e6, ec, 3.0, horizons=HORIZONS)
        self.assertTrue(fw["marks"]["1m"]["stale"])


class TestDepth(unittest.TestCase):
    def test_the_ratio(self):
        f = depth_fields({"marketCap": 1_000_000, "fdv": 9_000_000, "liquidity": {"usd": 50_000}})
        self.assertEqual((f["market_cap_usd"], f["liquidity_usd"], f["liquidity_to_market_cap_pct"], f["fdv_usd"]), (1_000_000.0, 50_000.0, 5.0, 9_000_000.0))

    def test_missing_or_zero_market_cap_gives_no_ratio_and_fdv_isnt_used_instead(self):
        for pair in ({"fdv": 9e6, "liquidity": {"usd": 50_000}}, {"marketCap": 0, "fdv": 9e6, "liquidity": {"usd": 50_000}}, {"marketCap": None, "liquidity": {"usd": 50_000}}, {"marketCap": "n/a", "liquidity": {"usd": 50_000}}, None):
            self.assertIsNone(depth_fields(pair)["liquidity_to_market_cap_pct"], pair)

    def test_missing_liquidity_gives_no_ratio(self):
        self.assertIsNone(depth_fields({"marketCap": 1e6})["liquidity_to_market_cap_pct"])
        self.assertIsNone(depth_fields({"marketCap": 1e6, "liquidity": {"usd": 0}})["liquidity_to_market_cap_pct"])

    def test_an_impossible_ratio_means_the_market_cap_cant_be_relied_on(self):
        self.assertIsNone(depth_fields({"marketCap": 10_000, "liquidity": {"usd": 50_000}})["liquidity_to_market_cap_pct"])

    def test_best_pair_is_this_tokens_most_liquid_solana_pool(self):
        doc = [{"chainId": "solana", "baseToken": {"address": A}, "liquidity": {"usd": 5}, "marketCap": 1}, {"chainId": "solana", "baseToken": {"address": A}, "liquidity": {"usd": 9}, "marketCap": 2},
               {"chainId": "base", "baseToken": {"address": A}, "liquidity": {"usd": 99}}, {"chainId": "solana", "baseToken": {"address": B}, "liquidity": {"usd": 99}}]
        self.assertEqual(best_pair(doc, A)["marketCap"], 2)
        self.assertIsNone(best_pair(None, A))


def trade(who, side, usd, ago):
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOON - ago))
    other = "So11111111111111111111111111111111111111112"
    return {"attributes": {"block_timestamp": ts, "tx_from_address": who, "volume_in_usd": usd, "to_token_address": A if side == "buy" else other, "from_token_address": other if side == "buy" else A}}


class TestFlow(unittest.TestCase):
    def go(self, rows):
        return flow_fields({"data": rows}, A, NOON)

    def test_distinct_wallets_arent_transactions(self):
        f = self.go([trade("w1", "buy", 10, 10)] * 50 + [trade("w2", "buy", 10, 20), trade("w3", "sell", 5, 30), trade("w3", "sell", 5, 40), trade("old", "buy", 1, 400)])
        self.assertEqual((f["buyers_5m"], f["sellers_5m"]), (2, 1))

    def test_the_largest_buyer(self):
        self.assertEqual(self.go([trade("w1", "buy", 75, 10), trade("w2", "buy", 25, 20), trade("x", "buy", 1, 400)])["top_buyer_pct"], 75.0)

    def test_churn_is_buy_volume_from_wallets_that_also_sold(self):
        f = self.go([trade("both", "buy", 60, 10), trade("both", "sell", 60, 20), trade("clean", "buy", 40, 30), trade("x", "buy", 1, 400)])
        self.assertEqual(f["churn_pct"], 60.0)

    def test_trades_that_dont_reach_back_five_minutes_dont_cover_it(self):
        self.assertFalse(self.go([trade("w", "buy", 1, i) for i in range(100, 200)])["flow_window_covered"])
        self.assertTrue(self.go([trade("w", "buy", 1, 100), trade("w", "buy", 1, 301)])["flow_window_covered"])

    def test_no_trades_is_missing_not_zero(self):
        for doc in (None, {"data": []}):
            f = flow_fields(doc, A, NOON)
            self.assertEqual((f["buyers_5m"], f["top_buyer_pct"], f["churn_pct"], f["flow_window_covered"]), (None, None, None, False))


class TestCrash(unittest.TestCase):
    H = 3600.0

    def rows(self, *pairs):
        return [(NOON + h * self.H, c) for h, c in pairs]

    def test_the_change_over_a_window(self):
        rows = self.rows((-7, 2.0), (-1, 1.5))                           # closed at -6h: 2.00
        self.assertEqual(change_at(rows, 1.0, NOON, 6), -50.0)

    def test_only_candles_closed_by_the_decision_count(self):
        past = self.rows((-7, 2.0))
        future = self.rows((-7, 2.0), (-6, 900.0), (-3, 800.0), (0, 700.0), (5, 600.0))
        self.assertEqual(change_at(future, 1.0, NOON, 6), change_at(past, 1.0, NOON, 6))     # a later candle changes nothing
        self.assertIsNone(change_at(self.rows((-6, 2.0), (0, 2.0)), 1.0, NOON, 6))           # the one at -6h closed at -5h: not known 6 hours ago

    def test_a_candle_from_too_long_before_gives_no_answer(self):
        self.assertEqual(change_at(self.rows((-9, 2.0)), 1.0, NOON, 6), -50.0)               # closed 2 hours before: the limit
        self.assertIsNone(change_at(self.rows((-10, 2.0)), 1.0, NOON, 6))

    def test_no_price_no_answer(self):
        self.assertIsNone(change_at(self.rows((-7, 2.0)), 0.0, NOON, 6))
        self.assertIsNone(change_at([], 1.0, NOON, 6))

    def test_candles_read_from_geckoterminal(self):
        doc = {"data": {"attributes": {"ohlcv_list": [[2000, 1, 2, 0.5, 1.5, 9], [1000, 1, 2, 0.5, 1.2, 9], [500], [400, 1, 1, 1, 0, 0]]}}}
        self.assertEqual(candles(doc), [(1000.0, 1.2), (2000.0, 1.5)])
        self.assertEqual(candles(None), [])

    def test_all_three_windows_and_whether_each_applies_to_a_young_token(self):
        rows = self.rows((-25, 4.0), (-13, 2.0), (-7, 1.0))
        f = crash_fields(rows, 1.0, NOON, age_min=8 * 60)
        self.assertEqual((f["price_change_6h_pct"], f["price_change_12h_pct"], f["price_change_24h_pct"]), (0.0, -50.0, -75.0))
        self.assertEqual((f["price_change_6h_pct_applies"], f["price_change_12h_pct_applies"], f["price_change_24h_pct_applies"]), (True, False, False))


class TestJupiterPrices(unittest.TestCase):
    def test_a_launch_curve_token_reads_as_a_snapshot_with_no_pool(self):
        doc = [{"id": A, "symbol": "wanted", "usdPrice": 2.9e-06, "liquidity": 2908.2, "mcap": 2908.3, "fdv": 2908.3, "firstPool": {"id": "x", "createdAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOON - 3600))}, "stats5m": {"buyVolume": 10, "sellVolume": 5, "numBuys": 3, "numSells": 1}},
               {"id": B}, {"id": C, "usdPrice": 0}, "junk"]
        got = jupiter_snapshots(doc, NOON)
        self.assertEqual(list(got), [A])
        s = got[A]
        self.assertEqual((s.sym, s.pair, s.price, round(s.liquidity_usd), s.mcap, s.vol_5m, s.buys_5m, s.sells_5m, s.age_min), ("$WANTED", "", 2.9e-06, 2908, 2908.3, 15.0, 3, 1, 60.0))
        self.assertEqual(jupiter_snapshots(None, NOON), {})

    def test_a_mark_with_no_liquidity_has_no_net_figure_rather_than_a_wrong_one(self):
        ec = quick_config("/tmp/unused").exec
        fw = forward.start(1000.0, 0.0)
        forward.update(fw, 1000, 1.0, 0.0, ec, 3.0, horizons=HORIZONS)
        forward.update(fw, 1060, 2.0, 0.0, ec, 3.0, horizons=HORIZONS)
        self.assertEqual((fw["marks"]["1m"]["gross_pct"], fw["marks"]["1m"]["net_pct"]), (100.0, None))
        self.assertEqual(forward.summarize([{"forward": fw}], "1m")["n"], 1)


class TestChecks(unittest.TestCase):
    cfg = TgCfg()

    def failed(self, checks):
        return [d for _, ok, d in checks if not ok]

    def test_good_flow_passes_and_each_limit_is_exact(self):
        self.assertEqual(self.failed(flow_checks(GOOD_FACTS, self.cfg)), [])
        self.assertEqual(self.failed(flow_checks({**GOOD_FACTS, "buyers_5m": 10, "top_buyer_pct": 30.0, "churn_pct": 50.0}, self.cfg)), [])
        self.assertIn("9 distinct", self.failed(flow_checks({**GOOD_FACTS, "buyers_5m": 9}, self.cfg))[0])
        self.assertIn("largest buyer", self.failed(flow_checks({**GOOD_FACTS, "top_buyer_pct": 30.1}, self.cfg))[0])
        self.assertIn("also sold", self.failed(flow_checks({**GOOD_FACTS, "churn_pct": 50.1}, self.cfg))[0])

    def test_missing_flow_never_passes_and_says_so(self):
        got = self.failed(flow_checks({"flow_window_covered": False}, self.cfg))
        self.assertEqual(len(got), 4)
        self.assertTrue(all(x.startswith("missing") for x in got))
        self.assertEqual(self.failed(flow_checks({**GOOD_FACTS, "flow_window_covered": False}, self.cfg)), ["missing: the trades don't cover the whole 5 minutes"])

    def test_depth_and_crash_limits(self):
        self.assertEqual(self.failed(depth_checks(GOOD_FACTS, self.cfg)), [])
        edge = {**GOOD_FACTS, "liquidity_to_market_cap_pct": 5.0, "price_change_6h_pct": -30.0, "price_change_12h_pct": -40.0, "price_change_24h_pct": -50.0}
        self.assertEqual(self.failed(depth_checks(edge, self.cfg)), [])
        for k, v, words in (("liquidity_to_market_cap_pct", 4.9, "of market cap"), ("price_change_6h_pct", -30.1, "6 hours"), ("price_change_12h_pct", -40.1, "12 hours"), ("price_change_24h_pct", -50.1, "24 hours")):
            self.assertIn(words, self.failed(depth_checks({**GOOD_FACTS, k: v}, self.cfg))[0])

    def test_missing_depth_or_crash_never_passes(self):
        for k in ("liquidity_to_market_cap_pct", "price_change_6h_pct", "price_change_12h_pct", "price_change_24h_pct"):
            self.assertTrue(self.failed(depth_checks({**GOOD_FACTS, k: None}, self.cfg))[0].startswith("missing"), k)

    def test_a_token_younger_than_a_window_isnt_refused_for_it(self):
        f = {**GOOD_FACTS, "price_change_24h_pct": None, "price_change_24h_pct_applies": False}
        self.assertEqual(self.failed(depth_checks(f, self.cfg)), [])

    def test_no_sell_route_never_passes(self):
        self.assertEqual(self.failed(route_check(GOOD_FACTS, self.cfg)), [])
        self.assertTrue(self.failed(route_check({"route": None}, self.cfg))[0].startswith("missing"))
        self.assertEqual(self.failed(route_check({"route": {"route": False}}, self.cfg)), ["no route on Jupiter"])
        self.assertIn("cap 4%", self.failed(route_check({"route": {"route": True, "roundtrip_cost_pct": 4.1}}, self.cfg))[0])
        self.assertTrue(self.failed(route_check({"route": {"route": True}}, self.cfg)))


class StubGet:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    async def get_json(self, url, retries=0):
        self.calls.append(url)
        for k, v in self.answers.items():
            if k in url:
                if isinstance(v, Exception):
                    raise v
                return v
        return None


class TestFacts(unittest.TestCase):
    def facts(self, gt=None, pro=None, budget=None, now=None):
        ds = StubGet({"tokens/v1": [{"chainId": "solana", "baseToken": {"address": A}, "liquidity": {"usd": 50_000}, "marketCap": 1_000_000}]})
        self.now = now or [NOON]

        async def quote(m):
            return {"route": True, "roundtrip_cost_pct": 1.0}
        return Facts(ds, gt or StubGet({"trades": {"data": [trade("w", "buy", 10, 10), trade("w", "buy", 1, 301)]}}), quote, pro, budget, clock=lambda: self.now[0])

    def test_it_gathers_the_fields_at_the_moment_of_the_decision(self):
        f = asyncio.run(self.facts().get(snap(A, NOON)))
        self.assertEqual((f["market_cap_usd"], f["liquidity_to_market_cap_pct"], f["buyers_5m"], f["flow_window_covered"], f["txns_5m"]), (1_000_000.0, 5.0, 1, True, 80))
        self.assertEqual(f["t"], NOON)
        self.assertEqual(f["route"]["route"], True)

    def test_each_lane_asking_in_the_same_minute_costs_one_set_of_calls(self):
        facts = self.facts()
        asyncio.run(facts.get(snap(A, NOON)))
        n = len(facts.ds.calls)
        asyncio.run(facts.get(snap(A, NOON)))
        self.assertEqual(len(facts.ds.calls), n)
        self.now[0] += 61
        asyncio.run(facts.get(snap(A, NOON)))
        self.assertEqual(len(facts.ds.calls), n + 1)

    def test_it_asks_for_candles_only_up_to_now(self):
        facts = self.facts()
        asyncio.run(facts.get(snap(A, NOON)))
        self.assertTrue(any(f"before_timestamp={int(NOON)}" in u for u in facts.gt.calls))

    def test_a_failed_source_leaves_that_fact_missing_and_is_counted(self):
        facts = self.facts(gt=StubGet({"trades": ApiError(429, "slow", "u"), "ohlcv": OSError("down")}))
        f = asyncio.run(facts.get(snap(A, NOON)))
        self.assertIsNone(f["buyers_5m"])
        self.assertIsNone(f["price_change_6h_pct"])
        self.assertEqual(facts.api["geckoterminal"]["failures"], 2)
        self.assertEqual(f["market_cap_usd"], 1_000_000.0)               # the others still came through

    def test_an_answer_cut_off_mid_transfer_leaves_that_fact_missing(self):
        import http.client
        facts = self.facts(gt=StubGet({"trades": http.client.IncompleteRead(b"x", 5), "ohlcv": http.client.RemoteDisconnected("gone")}))
        f = asyncio.run(facts.get(snap(A, NOON)))
        self.assertIsNone(f["buyers_5m"])
        self.assertEqual(facts.api["geckoterminal"]["failures"], 2)
        self.assertEqual(f["market_cap_usd"], 1_000_000.0)

    def test_paid_credits_only_when_free_refuses_and_only_up_to_the_cap(self):
        budget = Budget({}, 1, 0, 30.0, clock=lambda: NOON)
        pro = StubGet({"trades": {"data": [trade("p", "buy", 10, 10)]}})
        facts = self.facts(gt=StubGet({"trades": ApiError(429, "slow", "u")}), pro=pro, budget=budget)
        f = asyncio.run(facts.get(snap(A, NOON)))
        self.assertEqual(f["buyers_5m"], 1)
        self.assertEqual(len(pro.calls), 1)                              # the candles then found the day's one credit used
        self.assertEqual(budget.state["used"], 1)
        free_ok = StubGet({"trades": {"data": []}, "ohlcv": {"data": {}}})
        paid = StubGet({})
        asyncio.run(self.facts(gt=free_ok, pro=paid, budget=Budget({}, 5, 0, 30.0, clock=lambda: NOON)).get(snap(A, NOON)))
        self.assertEqual(paid.calls, [])


RULES = {"stop_pct": 30.0, "target_pct": 15.0, "limit_min": 45.0, "pull_pct": 30.0}


class TestSimulate(unittest.TestCase):
    def go(self, *points, t_from=1000.0, **k):
        return simulate([list(p) for p in points], t_from, RULES, **k)

    def test_the_target(self):
        r = self.go((1000, 1.0, 100), (1030, 1.1, 100), (1060, 1.2, 100))
        self.assertEqual((r["status"], r["reason"], r["exit_t"], r["gross_pct"]), ("closed", "target", 1060, 20.0))

    def test_the_stop_fills_at_the_price_it_gapped_to(self):
        r = self.go((1000, 1.0, 100), (1030, 0.5, 100))
        self.assertEqual((r["reason"], r["gross_pct"]), ("stop", -50.0))

    def test_the_time_limit(self):
        r = self.go(*[(1000 + i * 120, 1.0 + 0.001 * i, 100) for i in range(30)])
        self.assertEqual(r["reason"], "time")
        self.assertEqual(r["exit_t"], 1000 + 23 * 120)

    def test_liquidity_pulled_comes_first(self):
        r = self.go((1000, 1.0, 100), (1030, 2.0, 60))
        self.assertEqual(r["reason"], "liquidity pulled")

    def test_a_vanished_pool_is_nearly_everything_lost(self):
        r = self.go((1000, 1.0, 100), (1030, None, None), (1060, None, None), (1090, None, None))
        self.assertEqual((r["reason"], r["gross_pct"]), ("pool vanished", -95.0))

    def test_a_blip_isnt_a_vanished_pool(self):
        r = self.go((1000, 1.0, 100), (1030, None, None), (1060, None, None), (1090, 1.2, 100))
        self.assertEqual(r["reason"], "target")

    def test_latency_moves_the_entry(self):
        path = [(1000, 1.0, 100), (1060, 1.1, 100), (1300, 1.3, 100), (1400, 1.6, 100)]
        one = self.go(*path, t_from=1060.0)
        five = self.go(*path, t_from=1300.0)
        self.assertEqual((one["entry_p"], five["entry_p"]), (1.1, 1.3))
        self.assertEqual((one["reason"], one["gross_pct"]), ("target", 18.182))     # it reached +15% from the 1-minute price
        self.assertEqual((five["reason"], five["gross_pct"]), ("target", 23.077))

    def test_no_price_in_time_is_no_trade_not_a_trade_at_a_later_price(self):
        self.assertEqual(self.go((1000, None, None), (1500, 1.0, 100))["status"], "no_entry")
        self.assertEqual(self.go((1500, 1.0, 100))["status"], "no_entry")
        self.assertEqual(self.go(t_from=1000.0)["status"], "open")

    def test_a_hole_in_our_own_readings_isnt_scored(self):
        r = self.go((1000, 1.0, 100), (1500, 0.5, 100))
        self.assertEqual(r["status"], "data_gap")

    def test_a_trade_still_running_is_open(self):
        self.assertEqual(self.go((1000, 1.0, 100), (1030, 1.01, 100))["status"], "open")

    def test_its_exit_rules_match_the_real_executors(self):
        cfg = quick_config("/tmp/unused")
        rules = exit_rules(cfg)
        self.assertEqual((rules["stop_pct"], rules["target_pct"], rules["limit_min"], rules["pull_pct"]), (30.0, 15.0, 45.0, 30.0))
        ec = book_config(cfg, cfg.playbook[0]).exec
        for prices, want in (((1.0, 1.2), "target"), ((1.0, 0.6), "stop"), ((1.0, 1.01), "time")):
            ex = PaperExecutor(ec)
            s0 = Snapshot("$X", A, "P", 1000.0, prices[0], 1e9, 1, 1, 1, 1, 5000)
            p = ex.enter(s0, SizeDecision(True, usd=3.0, pct=3.0), "t", ec.stop_pct).position
            when = 1000.0 + (46 * 60 if want == "time" else 60)
            s1 = Snapshot("$X", A, "P", when, prices[1], 1e9, 1, 1, 1, 1, 5000)
            reason = ex._exit_reason(p, s1)[0]
            ours = simulate([[1000.0, prices[0], 1e9], [when, prices[1], 1e9]], 1000.0, rules)
            self.assertIn({"target": "take-profit", "stop": "stop", "time": "time"}[want], reason)
            self.assertEqual(ours.get("reason", "time"), want)


class TestCosts(unittest.TestCase):
    cfg = TgCfg()

    def test_normal_and_bad_case(self):
        c = costs({"route": True, "roundtrip_cost_pct": 1.0}, self.cfg)
        self.assertEqual((c["normal"], c["bad"], c["source"]), (3.0, 6.0, "quote"))     # 1 + 2 ($0.06 on $3); 2 + 2 + 2

    def test_no_quote_means_no_cost_unless_the_model_was_offered(self):
        self.assertIsNone(costs(None, self.cfg))
        self.assertIsNone(costs({"route": False}, self.cfg))
        ec = quick_config("/tmp/unused").exec
        c = costs(None, self.cfg, 500_000.0, ec)
        self.assertEqual(c["source"], "model")
        self.assertGreater(c["normal"], 2.0)
        self.assertGreater(c["bad"], c["normal"])


class TestBoard(unittest.TestCase):
    def rows(self, nets, start=NOON, step=86400):
        return [{"t": start + i * step, "net_pct": n, "mint": f"m{i}"} for i, n in enumerate(nets)]

    def test_the_figures(self):
        b = board(self.rows([10.0, -5.0, 20.0, -5.0]))
        self.assertEqual((b["n"], b["mean"], b["median"], b["up_pct"], b["total_usd"]), (4, 5.0, 2.5, 50, 0.6))
        self.assertEqual((b["first_half"], b["second_half"]), (2.5, 7.5))
        self.assertEqual(b["without_best"], 0.0)
        self.assertEqual(b["largest_share_pct"], 66.7)                   # the +20 of +30 in gains

    def test_drawdown_is_in_percent_of_the_lanes_100_at_3_a_trade(self):
        b = board(self.rows([100.0, -100.0, -100.0, 100.0]))
        self.assertEqual(b["max_dd_pct"], 6.0)

    def test_it_sorts_by_time_first(self):
        rows = self.rows([1.0, 2.0])
        self.assertEqual(board(rows[::-1])["first_half"], 1.0)

    def test_weeks(self):
        b = board(self.rows([1.0, -2.0], step=7 * 86400))
        self.assertEqual(len(b["weeks"]), 2)
        self.assertEqual(b["weeks_up_pct"], 50)

    def test_empty(self):
        self.assertEqual(board([]), {"n": 0})


class TestPassOrFail(unittest.TestCase):
    def boards(self, nets, bad=None):
        rows = [{"t": NOON + i * 86400, "net_pct": n, "mint": f"m{i}"} for i, n in enumerate(nets)]
        rows_bad = [{**r, "net_pct": r["net_pct"] - 1 if bad is None else bad} for r in rows]
        return {(lat, "normal"): board(rows) for lat in (60, 300)} | {(lat, "bad"): board(rows_bad) for lat in (60, 300)}

    def result(self, nets, days=29, calls=100, bad=None):
        return lane_test(self.boards(nets, bad), NOON, NOON + days * 86400, calls, [60, 300])

    def test_a_lane_that_meets_everything_passes(self):
        res = self.result([5.0, -1.0, 4.0] * 12)
        self.assertTrue(all(ok is True for _, ok, _ in res), [r for r in res if r[1] is not True])

    def test_too_few_days_calls_or_trades_isnt_a_pass(self):
        nets = [5.0, -1.0, 4.0] * 12
        for res, words in ((self.result(nets, days=27), "28 days"), (self.result(nets, calls=99), "100 scoreable"), (self.result([5.0, -1.0, 4.0] * 9), "30 scored")):
            self.assertIn(False, [ok for name, ok, _ in res if words in name])

    def fails(self, nets, words, **k):
        self.assertIn(False, [ok for name, ok, _ in self.result(nets, **k) if words in name], words)

    def test_each_test_can_fail(self):
        self.fails([-1.0, -2.0, 0.5] * 12, "mean above zero at normal")
        self.fails([5.0, -1.0, 4.0] * 12, "bad-case", bad=-1.0)
        self.fails([20.0, -1.0, -1.0] * 12, "median above zero")
        self.fails([-3.0] * 18 + [9.0] * 18, "first half")
        self.fails([9.0] * 18 + [-3.0] * 18, "second half")
        self.fails([1000.0] * 4 + [-2.0] * 32, "median above zero")

    def test_one_huge_winner_cant_pass(self):
        nets = [1000.0] + [1.0, -1.0] * 18
        res = dict((name, ok) for name, ok, _ in self.result(nets))
        self.assertIs(res["1-minute delay: no trade over half the profit"], False)

    def test_a_big_drawdown_cant_pass(self):
        res = dict((name, ok) for name, ok, _ in self.result([-20.0] * 30 + [40.0] * 30))
        self.assertIs(res["1-minute delay: drawdown at most 15%"], False)

    def test_both_delays_must_pass(self):
        rows = [{"t": NOON + i * 86400, "net_pct": n, "mint": f"m{i}"} for i, n in enumerate([5.0, -1.0, 4.0] * 12)]
        worse = [{**r, "net_pct": -abs(r["net_pct"])} for r in rows]
        boards = {(60, "normal"): board(rows), (60, "bad"): board(rows), (300, "normal"): board(worse), (300, "bad"): board(worse)}
        res = lane_test(boards, NOON, NOON + 29 * 86400, 100, [60, 300])
        self.assertTrue(any(ok is False for name, ok, _ in res if name.startswith("5-minute")))
        self.assertTrue(all(ok is True for name, ok, _ in res if name.startswith("1-minute")))


class Canned(MoversFeed):
    """The lanes' real feed with its market canned: the real engine, scanner, rug check and paper fills."""

    def __init__(self, snaps_for, stop, polls=8):
        super().__init__(Reports(http=StubHTTP()))
        self.snaps_for, self.stop, self.polls, self.n, self.jup = snaps_for, stop, polls, 0, None

    async def step(self, t):
        self.n += 1
        if self.n >= self.polls:
            self.stop.set()
        out = [self.snaps_for(m, t) for m in self.watch]
        self.by_source = {"dexscreener": out}
        return out

    async def enrich(self, s):
        for k, v in CLEAN.items():
            setattr(s, k, v)
        return s


class TestLanes(unittest.TestCase):
    """B to E through the real run_lanes."""

    def run_lanes(self, d, snaps_for=None, facts=None, only=None, mints=(A,)):
        journal = []
        tg = TgCfg(state_dir=f"{d}/state", log_dir=f"{d}/logs")
        lanes = build_lanes(tg, time.strftime("%Y%m%d-%H%M%S"), StubFacts(facts), journal.append)
        for ln in lanes:
            self.addCleanup(ln.logger.close)
            ln.cfg.run.tick_seconds, ln.cfg.run.fast_price_s = 0.01, 0.01
        lanes = [ln for ln in lanes if only is None or ln.id in only]
        stop = asyncio.Event()
        feed = Canned(snaps_for or (lambda m, t: snap(m, t)), stop)
        feed.track(mints)
        asyncio.run(run_lanes(lanes, stop, feed=feed))
        return {ln.id: ln for ln in lanes}, journal

    def bought(self, ln):
        return [e["mint"] for e in ln.logger.events if e["e"] == "enter"]

    def test_a_token_with_no_signal_of_its_own_is_never_bought(self):
        with tempfile.TemporaryDirectory() as d:
            lanes, journal = self.run_lanes(d, snaps_for=lambda m, t: snap(m, t, v5=100.0))   # safe, but no volume spike
            for ln in lanes.values():
                self.assertEqual(self.bought(ln), [], ln.id)
                self.assertNotIn("flag", [e["e"] for e in ln.logger.events])
            self.assertEqual(journal, [])                                # nothing even reached a decision

    def test_its_own_signal_and_every_check_gets_a_paper_trade_in_every_lane(self):
        with tempfile.TemporaryDirectory() as d:
            lanes, journal = self.run_lanes(d)
            self.assertEqual(set(lanes), {x[0] for x in LANES})
            for ln in lanes.values():
                self.assertEqual(self.bought(ln), [A], ln.id)
                enter = next(e for e in ln.logger.events if e["e"] == "enter")
                self.assertEqual((enter["playbook"], enter["usd"], enter["sig"]), ("quick", 3.0, None))
            self.assertEqual({e["lane"] for e in journal}, set(lanes))
            self.assertTrue(all(e["passed"] for e in journal))

    def test_each_lane_refuses_only_for_its_own_checks(self):
        cases = (({"buyers_5m": 2}, {"tg_b_rules", "tg_d_depth"}, "distinct buying wallets"), ({"flow_window_covered": False}, {"tg_b_rules", "tg_d_depth"}, "missing"), ({"top_buyer_pct": 90.0}, {"tg_b_rules", "tg_d_depth"}, "largest buyer"), ({"churn_pct": 90.0}, {"tg_b_rules", "tg_d_depth"}, "also sold"),
                 ({"liquidity_to_market_cap_pct": 1.0}, {"tg_b_rules", "tg_c_flow"}, "of market cap"), ({"liquidity_to_market_cap_pct": None}, {"tg_b_rules", "tg_c_flow"}, "missing"), ({"price_change_6h_pct": -60.0}, {"tg_b_rules", "tg_c_flow"}, "6 hours"), ({"price_change_24h_pct": -60.0}, {"tg_b_rules", "tg_c_flow"}, "24 hours"))
        for facts, buyers, words in cases:
            with self.subTest(facts), tempfile.TemporaryDirectory() as d:
                lanes, journal = self.run_lanes(d, facts=facts)
                self.assertEqual({k for k, ln in lanes.items() if self.bought(ln)}, buyers)
                refusal = next(e for e in journal if not e["passed"])
                self.assertIn(words, refusal["reason"])
                filtered = next(e for ln in lanes.values() for e in ln.logger.events if e["e"] == "filter")
                self.assertIn(words, filtered["reason"])                 # the lane's own log says why, too

    def test_no_sell_route_is_refused_by_every_lane(self):
        for route in ({"route": False}, None):
            with self.subTest(route), tempfile.TemporaryDirectory() as d:
                lanes, journal = self.run_lanes(d, facts={"route": route})
                self.assertEqual([k for k, ln in lanes.items() if self.bought(ln)], [])
                self.assertTrue(all(not e["passed"] for e in journal))

    def test_missing_data_is_counted_as_missing(self):
        with tempfile.TemporaryDirectory() as d:
            _, journal = self.run_lanes(d, facts={"buyers_5m": None, "top_buyer_pct": None, "churn_pct": None})
            c = next(e for e in journal if e["lane"] == "tg_c_flow")
            self.assertEqual(len(c["missing"]), 3)
            self.assertEqual(next(e for e in journal if e["lane"] == "tg_b_rules")["missing"], [])

    def test_a_critical_failure_cant_be_excused(self):
        with tempfile.TemporaryDirectory() as d:
            tg = TgCfg(state_dir=f"{d}/state", log_dir=f"{d}/logs")
            lanes = build_lanes(tg, "20261030-120000", StubFacts(), lambda e: None)
            for ln in lanes:
                self.addCleanup(ln.logger.close)
                ln.cfg.run.tick_seconds, ln.cfg.run.fast_price_s = 0.01, 0.01
            stop = asyncio.Event()
            feed = Canned(lambda m, t: snap(m, t), stop)

            async def bad(s):
                for k, v in {**CLEAN, "mint_revoked": False}.items():
                    setattr(s, k, v)
                return s
            feed.enrich = bad
            feed.track([A])
            asyncio.run(run_lanes(lanes, stop, feed=feed))
            for ln in lanes:
                self.assertEqual(self.bought(ln), [], ln.id)
                self.assertIn("mint authority", next(e for e in ln.logger.events if e["e"] == "filter")["reason"])

    def test_results_cant_leak_between_lanes(self):
        with tempfile.TemporaryDirectory() as d:
            lanes, _ = self.run_lanes(d, facts={"buyers_5m": 2})         # B and D buy, C and E don't
            b, c = lanes["tg_b_rules"], lanes["tg_c_flow"]
            self.assertEqual((len(b.executor.positions), len(c.executor.positions)), (1, 0))
            self.assertNotEqual(b.cfg.live.state_dir, c.cfg.live.state_dir)
            self.assertIsNot(b.eng, c.eng)
            self.assertIsNot(b.eng.scanner, c.eng.scanner)
            self.assertIsNot(b.eng.equity, c.eng.equity)
            self.assertIsNot(b.eng.account, c.eng.account)
            self.assertNotEqual(b.logger.path, c.logger.path)
            self.assertEqual(c.eng.equity.closed, 100.0)
            self.assertTrue(json.loads(Path(b.executor.state_path).read_text())["positions"])
            self.assertEqual(json.loads(Path(c.executor.state_path).read_text())["positions"], [])

    def test_a_lanes_positions_survive_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            self.run_lanes(d, only={"tg_b_rules"})
            time.sleep(1.1)
            lanes, _ = self.run_lanes(d, only={"tg_b_rules"})
            ln = lanes["tg_b_rules"]
            self.assertEqual(len(ln.executor.positions), 1)
            self.assertIn("restore", [e["e"] for e in ln.logger.events])
            self.assertEqual(self.bought(ln), [])

    def test_only_the_quick_playbook_and_the_real_rules(self):
        cfg = quick_config("/tmp/unused")
        self.assertEqual([e["name"] for e in cfg.playbook], ["quick"])
        self.assertEqual(cfg.playbook[0], next(e for e in playbooks(quick_config("/tmp/unused2")) if e["name"] == "quick"))
        book = book_config(cfg, cfg.playbook[0])
        self.assertEqual((book.rug.max_top10_pct, cfg.rug.max_launch_bundle_pct, book.scanner.min_vol_spike, book.scanner.min_age_min), (30, 20, 2.0, 60))
        self.assertEqual((book.exec.stop_pct, book.exec.take_profit_pct, book.exec.time_stop_min, book.sizer.fixed_pct), (30.0, 15.0, 45.0, 3.0))


class TestReport(WithFake):
    def with_call(self, category_market=(1.0, 500_000.0), route=None):
        f = self.fake(pages={"latest": page(post(6, f"{A} Aped this dip", t=NOON - 40), post(7, "X4"), post(8, f"{A} again"), post(9, "0xFA8FD0595065242a4527bAE9A7bEFbCE57fdAd89"))})
        f.store.data.update(started_at=NOON, backfilled=True, last_id=5)
        if category_market:
            f.market[A] = category_market
        if route is not None:
            f.route = route
        f.go(f.m.poll_channel())
        return f

    def test_it_counts_every_post_and_shows_each_call(self):
        f = self.with_call()
        for i in range(1, 6):
            f.now += 60
            f.go(f.m.prices())
        text = build_report(f.store.data, f.cfg, now=f.now)
        for needed in ("| A first-time call | 1 (1 contracts) |", "| Repeats a contract already called | 1 |", "| Only a result (X4, 12x) | 1 |", "| EVM or Robinhood Chain only | 1 |", f"`{A}`", f"https://t.me/{CHANNEL}/6",
                       "Only Telegram: Nightshift never saw it", "Tradable by the rules when first checked | 1", "A: blind copy", "B: existing rules", "E: flow, depth and crash", "Weekly", "Why each lane refused", "What each added check did", "API use", "The pre-registered test"):
            self.assertIn(needed, text)

    def test_untradeable_tokens_are_reported_and_cant_win(self):
        f = self.with_call(route={"route": False})
        text = build_report(f.store.data, f.cfg, now=f.now)
        self.assertIn("| no route on Jupiter | 1 |", text)
        self.assertNotIn("| A: blind copy (reference) | 1 min | normal cost | 1 |", text)
        self.assertIn("| Tradable by the rules when first checked | 0 |", text)
        self.assertIn(f"`{A}`", text)                                    # still listed, call by call

    def scored_blind(self, f, mint=A):
        """Prices that close a trade at the target, from just after the call."""
        logged = PathLog(f.cfg.log_path / "paths")
        t = f.store.data["calls"][0]["t_msg"]
        for dt, price in ((61, 1.0), (91, 1.2), (301, 1.0), (331, 1.2)):
            logged.add(mint, t + dt, price, 500_000.0)
        return build_report(f.store.data, f.cfg, now=f.now + 3600)

    def test_a_tradable_call_is_scored_at_both_delays(self):
        text = self.scored_blind(self.with_call())
        self.assertIn("| A: blind copy (reference) | 1 min | normal cost | 1 |", text)
        self.assertIn("| A: blind copy (reference) | 5 min | normal cost | 1 |", text)

    def test_a_launch_curve_call_with_a_route_is_scored_in_lane_a(self):
        f = self.with_call(category_market=(1.0, 3000.0))                # under the rules' $30k minimum, but a $3 trade can be made
        self.assertEqual(f.store.data["calls"][0]["category"], "thin_pool")
        text = self.scored_blind(f)
        self.assertIn("| A: blind copy (reference) | 1 min | normal cost | 1 |", text)
        self.assertIn("| pool or launch curve under the $30k minimum | 1 |", text)

    def test_a_quote_over_the_cap_isnt_scored(self):
        text = self.scored_blind(self.with_call(route={"route": True, "roundtrip_cost_pct": 4.1}))
        self.assertIn("| A: blind copy (reference) | 1 min | normal cost | 0 |", text)

    def test_an_untradeable_call_cant_be_scored_as_a_win(self):
        text = self.scored_blind(self.with_call(route={"route": False}))
        self.assertIn("| A: blind copy (reference) | 1 min | normal cost | 0 |", text)
        self.assertIn("| no route on Jupiter | 1 |", text)

    def test_a_call_seen_too_late_isnt_scored_at_either_delay(self):
        f = self.with_call()
        f.store.data["calls"][0]["late"] = True
        text = self.scored_blind(f)
        self.assertIn("| A: blind copy (reference) | 1 min | normal cost | 0 |", text)
        self.assertIn("Seen too late to score (over 10 min after the post) | 1 |", text)

    def test_a_token_with_no_pool_is_reported_too(self):
        f = self.with_call(category_market=None)
        self.assertIn("| no market anywhere | 1 |", build_report(f.store.data, f.cfg, now=f.now))

    def test_it_claims_nothing_without_the_full_sample(self):
        f = self.with_call()
        text = build_report(f.store.data, f.cfg, now=f.now + 86400)
        self.assertIn("not passed", text)
        self.assertNotIn("passed every test", text)
        self.assertIn("claims nothing", text)

    def test_an_empty_experiment_still_reports(self):
        f = self.fake()
        self.assertIn("no first-time calls yet", build_report(f.store.data, f.cfg, now=NOON))

    def test_it_spends_nothing(self):
        f = self.with_call()
        fetched = len(f.fetched)
        build_report(f.store.data, f.cfg, now=f.now)
        self.assertEqual(len(f.fetched), fetched)


class TestPaperOnly(unittest.TestCase):
    FORBIDDEN = ("live_executor", "keystore", "chain.jupiter", "chain.tx", "chain.transfer", "wallet_cli", "wallet_console")

    def sources(self):
        return {p.name: p.read_text(encoding="utf-8") for p in PKG.glob("*.py")}

    def test_every_lane_is_paper(self):
        with tempfile.TemporaryDirectory() as d:
            for ln in build_lanes(TgCfg(state_dir=f"{d}/state", log_dir=f"{d}/logs"), "20261030-120000", StubFacts(), lambda e: None):
                ln.logger.close()
                assert_paper_lane(ln)
                self.assertEqual(ln.cfg.run.trade, "paper")
                self.assertIs(type(ln.executor), SavedPaperExecutor)
                self.assertFalse(ln.executor.live or ln.executor.funded)
                self.assertIsNone(ln.picks)                              # no picks: a post has no way to start a trade

    def test_real_is_refused(self):
        cfg = quick_config("/tmp/unused")
        assert_paper(cfg)
        cfg.run.trade = "real"
        with self.assertRaises(PaperOnly):
            assert_paper(cfg)

    def test_the_config_and_command_line_cant_ask_for_real_money(self):
        from nightshift.tgcalls.__main__ import main
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "t.toml"
            p.write_text('[telegram]\ntrade = "real"\n')
            with self.assertRaises(ValueError):
                load_cfg(p)
        for argv in (["run", "--trade", "real"], ["--trade", "real", "run"], ["trade"], ["run", "--buy"]):
            with self.assertRaises(SystemExit), mock.patch("sys.stderr"):
                main(argv)

    def test_running_it_loads_no_wallet_or_swap_code(self):
        code = ("import sys, nightshift.tgcalls.__main__ as m\nfrom nightshift.chain.rpc import rpc_url\nimport nightshift.feeds.launch\n"
                f"bad = [n for n in sys.modules if n.startswith('nightshift') and any(k in n for k in {self.FORBIDDEN!r})]\nprint(bad)\nsys.exit(1 if bad else 0)\n")
        r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_nothing_here_can_send_sign_or_execute(self):
        for name, src in self.sources().items():
            for node in ast.walk(ast.parse(src)):
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, ("send", "execute", "sign", "simulate", "post_json", "confirm", "aenter", "aclose"), f"{name}:{node.lineno}")
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    names = [a.name for a in node.names] + ([node.module] if isinstance(node, ast.ImportFrom) and node.module else [])
                    self.assertFalse(any(k in m for m in names for k in (*self.FORBIDDEN, "solders")), f"{name}:{node.lineno}")

    def test_a_post_has_no_way_to_start_a_trade(self):
        src = self.sources()["monitor.py"]
        self.assertNotIn("picks", src)
        self.assertNotIn("_consider", src)
        self.assertNotIn("Flag(", src)

    def test_memetrader_is_never_contacted(self):
        for name, src in self.sources().items():
            tree = ast.parse(src)
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and not (name == "__init__.py"):
                    self.assertNotIn("memetrader", node.value.lower(), name)
        self.assertNotIn("memetrader", (ROOT / "config" / "tgcalls.toml").read_text().lower())

    def test_it_reads_a_public_page_with_no_login(self):
        self.assertIn('f"https://t.me/s/{c.channel}"', self.sources()["monitor.py"])
        self.assertEqual(load_cfg().channel, "faycalldegen")


class TestKeptApart(unittest.TestCase):
    def test_nothing_else_imports_it(self):
        for p in (ROOT / "nightshift").rglob("*.py"):
            if PKG in p.parents:
                continue
            for node in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
                names = [a.name for a in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) else []
                mod = node.module or "" if isinstance(node, ast.ImportFrom) else ""
                self.assertFalse(any("tgcalls" in x for x in [mod, *names]), f"{p} imports it")

    def test_no_other_lane_or_script_names_it(self):
        for f in ("compare.toml", "compare-chains.toml", "real_profile.toml", "live.toml", "movers.toml"):
            self.assertNotIn("tgcalls", (ROOT / "config" / f).read_text())
        for script in ("dryrun.sh", "real.sh", "chains.sh", "movers.sh"):
            self.assertNotIn("tgcalls", (ROOT / "tools" / script).read_text())

    def test_the_live_telegram_channel_list_isnt_changed(self):
        self.assertNotIn("faycalldegen", (ROOT / "config" / "live.toml").read_text())

    def test_its_folders_are_its_own(self):
        cfg = load_cfg()
        self.assertEqual((cfg.state_dir, cfg.log_dir), ("state-tgcalls", "logs/tgcalls"))
        from nightshift.experiments import runs_from
        taken = {f"state-{rid}" for rid, _ in runs_from()}
        self.assertFalse({"state-tgcalls", *(f"state-tgcalls-{x[2]}" for x in LANES)} & taken)

    def test_its_settings_match_the_preregistered_document(self):
        doc = (ROOT / "logs" / "research" / "PREREGISTERED-2026-10-30-telegram-discovery.md").read_text()
        cfg = load_cfg()
        for words, value in (("at least **10 distinct buying wallets**", cfg.min_buyers_5m == 10), ("at most **30%** of buy volume", cfg.max_top_buyer_pct == 30), ("at most **50%** of buy volume", cfg.max_churn_pct == 50), ("at least **5%** of market cap", cfg.min_liq_to_mcap_pct == 5),
                             ("**30%** over 6 hours", cfg.max_drop_6h_pct == 30), ("**40%** over 12 hours", cfg.max_drop_12h_pct == 40), ("**50%** over 24 hours", cfg.max_drop_24h_pct == 50), ("**60 seconds**", cfg.latencies_s[0] == 60), ("**300 seconds**", cfg.latencies_s[1] == 300)):
            self.assertIn(words, doc)
            self.assertTrue(value, words)


if __name__ == "__main__":
    unittest.main()
