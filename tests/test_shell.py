"""The one console (nightshift/shell.py): every bot behind one page, read-only, framing only the bots' consoles."""
import asyncio
import json
import re
import unittest

from nightshift.shell import Bot, Shell
from tests.test_server import free_port, request


class TestShell(unittest.TestCase):
    def with_bots(self, fn):
        """Two fake bots (one current, one older that can't be framed) and one that isn't running."""
        async def go():
            async def fake(runs, embed):
                async def handle(r, w):
                    await r.readuntil(b"\r\n\r\n")
                    body = json.dumps({"runs": runs, **({"embed": True} if embed else {})}).encode()
                    w.write(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
                    await w.drain()
                    w.close()
                port = free_port()
                return await asyncio.start_server(handle, "127.0.0.1", port), port
            new, p1 = await fake([{"id": "router", "pnl": 1.5, "status": "running"}], True)
            old, p2 = await fake([{"id": "main", "equity": 87.38, "status": "halted"}], False)
            bots = [Bot("wallet", "SOL", "Real wallet", "solana", "real", p2, ""),
                    Bot("eth", "ETH", "Ethereum", "ethereum", "paper", p1, ""),
                    Bot("bnb", "BNB", "BNB Chain", "bsc", "paper", free_port(), "tools/chains.sh start")]
            port = free_port()
            shell = Shell(port, bots)
            server = await asyncio.start_server(shell.handle, "127.0.0.1", port)
            try:
                return await fn(port, bots)
            finally:
                for s in (server, new, old):
                    s.close()
        return asyncio.run(go())

    def test_the_sidebar_answers_while_the_comparison_is_being_read(self):
        """2 Nov: the comparison read every log on the one console's only thread, 26 s a time, and the page went dead."""
        import time as _time
        from unittest import mock

        def slow(*a, **k):
            _time.sleep(1.5)                                     # a cold read of the logs, in a worker thread
            return {"runs": [], "found": False}

        async def fn(port, bots):
            t = _time.monotonic()                                # from before: a blocked loop would stop a later clock too
            busy = asyncio.create_task(request(port, "GET", "/api/experiments"))
            await asyncio.sleep(0.2)
            status = (await request(port, "GET", "/api/bots"))[0]
            waited = _time.monotonic() - t
            await busy
            return status, waited
        with mock.patch("nightshift.experiments.summarize", slow):
            status, waited = self.with_bots(fn)
        self.assertEqual(status, 200)
        self.assertLess(waited, 1.0)

    def test_bots_status(self):
        async def fn(port, bots):
            return json.loads((await request(port, "GET", "/api/bots"))[2])
        d = {b["key"]: b for b in self.with_bots(fn)["bots"]}
        self.assertEqual((d["eth"]["online"], d["eth"]["embed"], d["eth"]["runs"][0]["pnl"]), (True, True, 1.5))
        self.assertEqual((d["wallet"]["online"], d["wallet"]["embed"]), (True, False))   # shown as numbers, not framed
        self.assertEqual((d["bnb"]["online"], d["bnb"]["runs"]), (False, []))

    def test_an_archived_bot_leaves_the_sidebar_until_it_runs_again(self):
        async def fn(port, bots):
            bots[2].archived = True                                      # stopped: gone
            gone = json.loads((await request(port, "GET", "/api/bots"))[2])
            bots[1].archived = True                                      # still running: still shown
            kept = json.loads((await request(port, "GET", "/api/bots"))[2])
            return [b["key"] for b in gone["bots"]], [b["key"] for b in kept["bots"]]
        self.assertEqual(self.with_bots(fn), (["wallet", "eth"], ["wallet", "eth"]))

    def test_page_frames_only_the_bots_and_cant_be_framed(self):
        async def fn(port, bots):
            return await request(port, "GET", "/"), bots
        (status, h, body), bots = self.with_bots(fn)
        self.assertEqual(status, 200)
        csp = h["content-security-policy"]
        self.assertIn("frame-ancestors 'none'", csp)
        frames = re.search(r"frame-src ([^;]+)", csp).group(1).split()
        self.assertEqual(frames[0], "'self'")
        self.assertTrue(all(re.fullmatch(r"http://127\.0\.0\.1:\d+", f) for f in frames[1:]))
        self.assertIn(b'id="nav"', body)

    def test_read_only_and_host_checked(self):
        async def fn(port, bots):
            post = await request(port, "POST", "/api/bots", {"Origin": f"http://127.0.0.1:{port}"}, b"{}")
            evil = await request(port, "GET", "/api/bots", {"Host": "evil.example:80"})
            return post[0], evil[0]
        self.assertEqual(self.with_bots(fn), (405, 403))


if __name__ == "__main__":
    unittest.main()
