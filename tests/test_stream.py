"""The live chain stream: a stdlib WebSocket client, tested against a local server. No network."""
import asyncio
import base64
import hashlib
import json
import time
import unittest

from nightshift.feeds.stream import GUID, ChainStream, frame, read_frame

MINT = "51SfaAyrYaR8FpibXT4TXtxEpnZSNoDwYVRojtKupump"


def server_frame(payload: bytes, opcode: int = 1) -> bytes:       # servers don't mask
    n = len(payload)
    head = bytes([0x80 | opcode]) + (bytes([n]) if n < 126 else bytes([126]) + n.to_bytes(2, "big"))
    return head + payload


class FakeReader:
    def __init__(self, data):
        self.data = data

    async def readexactly(self, n):
        out, self.data = self.data[:n], self.data[n:]
        return out


class TestFrames(unittest.TestCase):
    def test_masked_client_frames_round_trip(self):
        for size in (5, 125, 126, 70_000):
            data = b"x" * size
            fin, op, got = asyncio.run(read_frame(FakeReader(frame(data))))
            self.assertEqual((fin, op, got), (True, 1, data))


async def fake_rpc(reader, writer, notify_after=0.05):
    head = (await reader.readuntil(b"\r\n\r\n")).decode()
    key = [l.split(":", 1)[1].strip() for l in head.split("\r\n") if l.lower().startswith("sec-websocket-key")][0]
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    writer.write(f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode())
    while True:
        try:
            fin, op, data = await read_frame(reader)
        except asyncio.IncompleteReadError:
            writer.close()                                   # the client hung up: close our side too
            return
        if op != 1:
            continue
        msg = json.loads(data)
        if msg.get("method") == "logsSubscribe":
            assert msg["params"][0] == {"mentions": [MINT]}
            writer.write(server_frame(json.dumps({"jsonrpc": "2.0", "result": 42, "id": msg["id"]}).encode()))
            await asyncio.sleep(notify_after)
            note = {"jsonrpc": "2.0", "method": "logsNotification", "params": {"subscription": 42, "result": {"value": {"signature": "s"}}}}
            writer.write(server_frame(json.dumps(note).encode()))
            await writer.drain()


class TestChainStream(unittest.TestCase):
    def test_subscribe_and_get_a_transaction(self):
        async def go():
            server = await asyncio.start_server(fake_rpc, "127.0.0.1", 0)
            port = server.sockets[0].getsockname()[1]
            s = ChainStream(f"http://127.0.0.1:{port}/?api-key=SECRET")
            s.start()
            for _ in range(50):
                if s.connected:
                    break
                await asyncio.sleep(0.02)
            t0 = time.time()
            s.want([MINT])
            await asyncio.wait_for(s.changed.wait(), 2)
            took = time.time() - t0
            h = s.health()
            await s.stop()
            server.close()
            await server.wait_closed()
            return s, h, took
        s, h, took = asyncio.run(go())
        self.assertIn(MINT, s.moved)
        self.assertEqual((h["connected"], h["tokens"], h["events"]), (True, 1, 1))
        self.assertLess(took, 1.0)

    def test_errors_never_show_the_key(self):
        async def go():
            s = ChainStream("http://127.0.0.1:1/?api-key=SECRET")     # nothing listens there
            s.start()
            await asyncio.sleep(0.3)
            await s.stop()
            return s
        s = asyncio.run(go())
        self.assertFalse(s.connected)
        self.assertNotIn("SECRET", s.last_error + json.dumps(s.health()))


class TestReacts(unittest.TestCase):
    def test_a_trade_triggers_a_reprice_before_the_fallback(self):
        from test_compare import TestFastPrices, lane
        import tempfile
        from nightshift.engine import _wait_fast
        calls = []

        class Feed:
            async def fast_prices(self, mints):
                calls.append(time.time())
                return {}

        class Stream:
            def __init__(self):
                self.changed = asyncio.Event()

            def want(self, mints):
                self.mints = mints

        async def go(ln):
            st = Stream()
            asyncio.get_running_loop().call_later(0.2, st.changed.set)
            t0 = time.time()
            await _wait_fast([ln], Feed(), None, t0 + 1.2, 5.0, st)       # fallback re-price every 5 s
            return t0, st
        with tempfile.TemporaryDirectory() as d:
            ln = lane(d, "a")
            ln.eng = TestFastPrices().engine()
            t0, st = asyncio.run(go(ln))
        self.assertEqual(sorted(st.mints), ["X", "Y"])                      # follows what's held
        self.assertTrue(calls and calls[0] - t0 < 0.6, calls)               # ~0.2 s, not 5 s


if __name__ == "__main__":
    unittest.main()
