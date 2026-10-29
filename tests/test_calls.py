"""Telegram call backtester: export parsing, address validation, first-touch outcomes. No network."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from nightshift.calls import backtest, first_touch, is_pubkey, parse_export, summary

PUMP = "FhkWVS7xSCUrnJwVhtv5vzxXVnnKF8J8qoYxm5LRpump"
BONK = "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
POOL = "5FYtVFTpxNpqwsqJSeonbuZZ8D19UtoKZU63FD3n5DeY"
T0 = 1_793_160_000


class TestParse(unittest.TestCase):
    def export(self, messages):
        d = tempfile.mkdtemp()
        p = Path(d) / "result.json"
        p.write_text(json.dumps({"name": "calls", "type": "public_channel", "messages": messages}))
        return p

    def test_addresses_links_and_duplicates(self):
        p = self.export([
            {"id": 1, "type": "service", "date_unixtime": str(T0), "text": PUMP},
            {"id": 2, "type": "message", "date_unixtime": str(T0 + 60),
             "text": ["🚀 NEW GEM ", {"type": "bold", "text": "$FROG"}, f" CA: {PUMP}"]},
            {"id": 3, "type": "message", "date_unixtime": str(T0 + 120),
             "text": [{"type": "link", "text": "chart", "href": f"https://dexscreener.com/solana/{POOL}"}]},
            {"id": 4, "type": "message", "date_unixtime": str(T0 + 180), "text": f"again {PUMP} and SOL "
             "So11111111111111111111111111111111111111112 and junk zzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzzz"},
            {"id": 5, "type": "message", "date_unixtime": str(T0 + 240), "text": f"{BONK}"},
        ])
        calls = parse_export(p)
        self.assertEqual([c.addr for c in calls], [PUMP, POOL, BONK])     # first mention only, in order
        self.assertEqual(calls[0].t, T0 + 60)                              # the service message doesn't count
        self.assertIn("$FROG", calls[0].text)

    def test_pubkey_check(self):
        self.assertTrue(is_pubkey("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"))
        self.assertTrue(is_pubkey("11111111111111111111111111111111"))
        self.assertFalse(is_pubkey("z" * 44))                              # decodes to more than 32 bytes
        self.assertFalse(is_pubkey("2" * 32))                              # fewer than 32 bytes


def candles(prices, start=T0, step=60):
    """One candle per minute: open = previous close."""
    out, prev = [], prices[0]
    for i, p in enumerate(prices):
        lo, hi = (p, prev) if p < prev else (prev, p)
        out.append([start + i * step, prev, hi, lo, p, 1000])
        prev = p
    return out[::-1]                                                       # GeckoTerminal sends newest first


class TestFirstTouch(unittest.TestCase):
    def test_target_stop_and_time(self):
        up = candles([1.0] * 3 + [1.1, 1.2, 1.35] + [1.3] * 60)
        r = first_touch(up, T0, 1, 30, 15, 60, now=T0 + 10_000)
        self.assertEqual((r["outcome"], r["ret"], r["entry"]), ("target", 30, 1.0))
        down = candles([1.0] * 3 + [0.9, 0.8] + [0.8] * 60)
        self.assertEqual(first_touch(down, T0, 1, 30, 15, 60, now=T0 + 10_000)["outcome"], "stop")
        flat = candles([1.0] * 3 + [1.05] * 70)
        r = first_touch(flat, T0, 1, 30, 15, 60, now=T0 + 10_000)
        self.assertEqual(r["outcome"], "time")
        self.assertAlmostEqual(r["ret"], 5.0)

    def test_one_candle_spanning_both_counts_as_stop(self):
        cs = [[T0 + 60, 1.0, 1.5, 0.7, 1.2, 1], [T0 + 7200, 1.2, 1.2, 1.2, 1.2, 1]]
        self.assertEqual(first_touch(cs, T0, 1, 30, 15, 60, now=T0 + 10_000)["outcome"], "stop")

    def test_dead_token_is_a_loss_not_a_gap(self):
        cs = candles([1.0, 1.0, 0.95, 0.9])                                # trading stops 3 min in, for good
        r = first_touch(cs, T0, 1, 30, 15, 60, now=T0 + 10_000)
        self.assertEqual(r["outcome"], "time")
        self.assertLess(r["ret"], 0)
        self.assertIsNone(first_touch(cs, T0, 1, 30, 15, 60, now=T0 + 600))  # too recent to judge

    def test_pre_post_run(self):
        cs = candles([0.5] * 6 + [1.0] * 80, start=T0 - 20 * 60)           # doubled in the 15 min before the post
        r = first_touch(cs, T0, 1, 30, 15, 60, now=T0 + 10_000)
        self.assertAlmostEqual(r["pre_run"], 100.0)


class FakeGT:
    def __init__(self):
        self.urls = []

    async def get_json(self, url, retries=3):
        self.urls.append(url)
        if f"/tokens/{PUMP}/pools" in url:
            return {"data": [{"attributes": {"address": POOL}}]}
        if "/tokens/" in url:
            return None                                                    # 404: not a token
        if "/ohlcv/" in url:
            return {"data": {"attributes": {"ohlcv_list": candles([1.0] * 3 + [1.2, 1.4] + [1.4] * 60)}}}
        return None


class TestBacktest(unittest.TestCase):
    def test_end_to_end_with_fake_api(self):
        from nightshift.calls import Call
        fake = FakeGT()
        rows = asyncio.run(backtest([Call(PUMP, T0, "gem"), Call(BONK, T0, "x"), Call(PUMP, T0 - 200 * 86400, "old")],
                                    fake, now=T0 + 10_000))
        self.assertEqual(rows[0]["outcome"], "target")
        self.assertAlmostEqual(rows[0]["net"], 28.0)                        # +30% minus the 2% round trip
        self.assertIn("skip", rows[1])
        self.assertIn("older than 180 days", rows[2]["skip"])
        self.assertEqual(len([u for u in fake.urls if f"/tokens/{PUMP}/pools" in u]), 1)    # none for the old one
        self.assertIn(f"token={PUMP}", [u for u in fake.urls if "ohlcv" in u][0])
        self.assertIn("n=1", summary(rows, 1, 30, 15, 60, 2))


if __name__ == "__main__":
    unittest.main()
