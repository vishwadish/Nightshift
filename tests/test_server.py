"""The console server: page, controls, and the checks that stop other websites from driving it."""
import asyncio
import json
import re
import socket
import tempfile
import unittest
from pathlib import Path

from nightshift.agents import Logger
from nightshift.server import serve


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def request(port, method, path, headers=None, body=b""):
    r, w = await asyncio.open_connection("127.0.0.1", port)
    h = {"Host": f"127.0.0.1:{port}", **(headers or {})}
    if body:
        h["Content-Length"] = str(len(body))
    w.write(f"{method} {path} HTTP/1.1\r\n".encode() + "".join(f"{k}: {v}\r\n" for k, v in h.items()).encode()
            + b"\r\n" + body)
    await w.drain()
    raw = await r.read()
    w.close()
    head, _, payload = raw.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    status = int(lines[0].split()[1])
    hdrs = {k.lower(): v.strip() for k, _, v in (l.partition(":") for l in lines[1:])}
    return status, hdrs, payload


class TestConsoleServer(unittest.TestCase):
    def run_with_server(self, fn, controls=True):
        async def go():
            port = free_port()
            with tempfile.TemporaryDirectory() as d:
                lg = Logger(None)
                server = await serve(lg, port=port, control_dir=Path(d) if controls else None)
                try:
                    return await fn(port, Path(d), lg)
                finally:
                    server.close()
        return asyncio.run(go())

    def test_page_has_token_csp_and_only_the_one_console_frames_it(self):
        async def fn(port, d, lg):
            status, h, body = await request(port, "GET", "/")
            token = re.search(rb'name="ns-token" content="([^"]*)"', body).group(1)
            _, jh, runs = await request(port, "GET", "/api/runs")
            return status, h, token, jh, json.loads(runs)
        status, h, token, jh, runs = self.run_with_server(fn)
        self.assertEqual(status, 200)
        self.assertGreater(len(token), 20)
        ancestors = re.search(r"frame-ancestors ([^;]+)", h["content-security-policy"]).group(1).split()
        self.assertEqual(ancestors, ["http://127.0.0.1:8787", "http://localhost:8787"])   # the one console, nobody else
        self.assertNotIn("x-frame-options", h)             # it can't name another port; the CSP decides
        self.assertEqual(jh["x-frame-options"], "DENY")    # everything that isn't a page still can't be framed
        self.assertTrue(runs["embed"])

    def test_icon_and_title_stay_in_head(self):
        from html.parser import HTMLParser

        class Where(HTMLParser):
            def __init__(self):
                super().__init__()
                self.in_body, self.seen = False, {}

            def handle_starttag(self, tag, attrs):
                if tag in ("header", "div", "main", "body"):
                    self.in_body = True
                if tag in ("title", "link", "style") and tag not in self.seen:
                    self.seen[tag] = "body" if self.in_body else "head"

        async def fn(port, d, lg):
            return (await request(port, "GET", "/"))[2].decode()
        p = Where()
        p.feed(self.run_with_server(fn))
        self.assertEqual(p.seen, {"title": "head", "link": "head", "style": "head"})

    def test_controls_need_host_origin_and_token(self):
        async def fn(port, d, lg):
            _, _, page = await request(port, "GET", "/")
            token = re.search(rb'name="ns-token" content="([^"]*)"', page).group(1).decode()
            ok_hdr = {"Origin": f"http://127.0.0.1:{port}", "X-NS-Token": token, "Content-Type": "application/json"}
            stop = json.dumps({"action": "stop"}).encode()
            results = {
                "evil host (DNS rebinding)": (await request(port, "POST", "/api/control", {**ok_hdr, "Host": f"evil.example:{port}"}, stop))[0],
                "other website": (await request(port, "POST", "/api/control", {**ok_hdr, "Origin": "https://evil.example"}, stop))[0],
                "no token": (await request(port, "POST", "/api/control", {k: v for k, v in ok_hdr.items() if k != "X-NS-Token"}, stop))[0],
                "wrong token": (await request(port, "POST", "/api/control", {**ok_hdr, "X-NS-Token": "guess"}, stop))[0],
                "GET": (await request(port, "GET", "/api/control", ok_hdr))[0],
            }
            refused_all = not (d / "STOP").exists()
            results["genuine stop"] = (await request(port, "POST", "/api/control", ok_hdr, stop))[0]
            stop_made = (d / "STOP").exists()
            await request(port, "POST", "/api/control", ok_hdr, json.dumps({"action": "resume"}).encode())
            resumed = not (d / "STOP").exists()
            await request(port, "POST", "/api/control", ok_hdr, json.dumps({"action": "flatten"}).encode())
            return results, refused_all, stop_made, resumed, (d / "FLATTEN").exists(), [e for e in lg.events if e["e"] == "control"]
        results, refused_all, stop_made, resumed, flat, logged = self.run_with_server(fn)
        for case in ("evil host (DNS rebinding)", "other website", "no token", "wrong token"):
            self.assertEqual(results[case], 403, case)
        self.assertEqual(results["GET"], 405)
        self.assertTrue(refused_all)
        self.assertEqual(results["genuine stop"], 200)
        self.assertTrue(stop_made and resumed and flat)
        self.assertEqual([e["action"] for e in logged], ["stop", "resume", "flatten"])

    def test_every_route_rejects_foreign_host(self):
        async def fn(port, d, lg):
            return [(await request(port, "GET", p, {"Host": "attacker.example"}))[0] for p in ("/", "/events", "/log.jsonl")]
        self.assertEqual(self.run_with_server(fn), [403, 403, 403])

    def test_no_controls_without_a_wallet_session(self):
        async def fn(port, d, lg):
            _, _, page = await request(port, "GET", "/")
            st, _, body = await request(port, "POST", "/api/control", {"Origin": f"http://127.0.0.1:{port}", "X-NS-Token": ""},
                                        b'{"action":"flatten"}')
            return page, st
        page, st = self.run_with_server(fn, controls=False)
        self.assertIn(b'name="ns-controls" content="off"', page)
        self.assertEqual(st, 409)

    def test_classic_view_still_served(self):
        async def fn(port, d, lg):
            return (await request(port, "GET", "/classic"))[0]
        self.assertEqual(self.run_with_server(fn), 200)


if __name__ == "__main__":
    unittest.main()
