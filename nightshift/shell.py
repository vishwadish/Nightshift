"""The one console: every bot behind one page, picked from a sidebar (SOL wallet, SOL, Compare). ETH, BASE and BNB were
archived on 30 Oct to concentrate on Solana and save API credits: they come back here if tools/chains.sh is started.

  python -m nightshift shell            # http://127.0.0.1:8787 (tools/dryrun.sh start runs it)

Each bot keeps its own process, server and port (a crash or restart in one never stops the others, and the real
wallet's process stays apart from everything else); this page shows each bot's own console in a frame, and their
consoles allow being framed by this page only. The buttons inside a frame talk to that bot's server with that
server's token, as when it's opened on its own. This server reads, never controls:
  GET /             the page (dashboard/shell.html)
  GET /api/bots     every bot: up or not, and its rule sets' numbers (each bot's GET /api/runs)
  GET /experiments  the comparison of every rule set and chain, from the logs on disk (as on any console)
Binds 127.0.0.1 only and checks the Host header, like the bots' servers.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from pathlib import Path

from .server import DASH_DIR, EXPERIMENT_LOGS, SHELL_PORT, Hub, csp, hindsight_report

SHELL = DASH_DIR / "shell.html"
EXPERIMENTS = DASH_DIR / "experiments.html"


@dataclass
class Bot:
    key: str            # the sidebar's id, also the page's #hash
    label: str          # SOL, ETH, BASE, BNB
    title: str
    chain: str
    kind: str           # "real" | "paper"
    port: int
    start: str          # how to start it, shown while it isn't running
    archived: bool = False   # stopped on purpose: off the sidebar unless it's running again


REAL_CMD = "tools/real.sh"
BOTS = [
    Bot("wallet", "SOL", "Real wallet", "solana", "real", 8790, f"in your Terminal (it asks for your passphrase): {REAL_CMD}"),
    Bot("sol", "SOL", "Solana", "solana", "paper", 8788, "tools/dryrun.sh start"),
    Bot("eth", "ETH", "Ethereum", "ethereum", "paper", 8791, "tools/chains.sh start", True),
    Bot("base", "BASE", "Base", "base", "paper", 8792, "tools/chains.sh start", True),
    Bot("bnb", "BNB", "BNB Chain", "bsc", "paper", 8793, "tools/chains.sh start", True),
]
# the page frames only its own comparison page and the bots' consoles, and nothing may frame it
SHELL_CSP = csp("'none'", "'self' " + " ".join(f"http://127.0.0.1:{b.port}" for b in BOTS))
EXP_CSP = csp("'self'")


async def get_json(port: int, path: str, timeout: float = 2.0):
    """GET http://127.0.0.1:<port><path> -> parsed JSON, or None (not running, slow, not JSON)."""
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), timeout)
    except (OSError, asyncio.TimeoutError):
        return None
    try:
        writer.write(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n".encode())
        await writer.drain()
        data = await asyncio.wait_for(reader.read(4_000_000), timeout)
        head, _, body = data.partition(b"\r\n\r\n")
        parts = head.split(b" ", 2)
        return json.loads(body) if len(parts) > 1 and parts[1] == b"200" else None
    except (OSError, ValueError, asyncio.TimeoutError):
        return None
    finally:
        writer.close()


class Shell:
    def __init__(self, port: int = SHELL_PORT, bots: list[Bot] | None = None, exp_dir: Path = EXPERIMENT_LOGS):
        self.port = port
        self.bots = bots or BOTS
        self.exp_dir = exp_dir
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    async def bots_status(self) -> dict:
        found = await asyncio.gather(*(get_json(b.port, "/api/runs") for b in self.bots))
        out = []
        for b, doc in zip(self.bots, found):
            if b.archived and doc is None:
                continue
            out.append({"key": b.key, "label": b.label, "title": b.title, "chain": b.chain, "kind": b.kind,
                        "port": b.port, "url": f"http://127.0.0.1:{b.port}/", "online": doc is not None,
                        "embed": bool(doc and doc.get("embed")),     # older bots refuse to be framed
                        "runs": (doc or {}).get("runs") or [], "start": b.start})
        return {"bots": out, "updated": time.strftime("%H:%M:%S")}

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = (await reader.readline()).decode("latin-1").split()
            headers = {}
            while True:
                h = await reader.readline()
                if h in (b"\r\n", b"\n", b""):
                    break
                k, _, v = h.decode("latin-1").partition(":")
                headers[k.strip().lower()] = v.strip()
            method = line[0] if line else "GET"
            path = (line[1] if len(line) > 1 else "/").partition("?")[0]
            send = Hub._send
            if headers.get("host") not in self.hosts:
                send(writer, 403, "text/plain", b"forbidden host")
            elif method != "GET":
                send(writer, 405, "text/plain", b"read-only: the bots' own servers take the controls")
            elif path in ("/", "/index.html"):
                self._page(writer, SHELL, SHELL_CSP)
            elif path == "/experiments":
                self._page(writer, EXPERIMENTS, EXP_CSP)
            elif path == "/api/bots":
                self._json(writer, await self.bots_status())
            elif path == "/api/experiments":       # in a worker thread: the first read of the logs takes a while
                from .experiments import summarize
                self._json(writer, await asyncio.to_thread(summarize, self.exp_dir))
            elif path == "/api/chains":
                from .experiments import chains
                self._json(writer, chains(self.exp_dir.parent / "chains", self.exp_dir))
            elif path == "/api/hindsight":
                self._json(writer, hindsight_report(self.exp_dir))
            else:
                send(writer, 404, "text/plain", b"not found")
            await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    @staticmethod
    def _json(writer, obj: dict) -> None:
        Hub._send(writer, 200, "application/json", json.dumps(obj).encode())

    @staticmethod
    def _page(writer, page: Path, csp: str) -> None:
        head = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
                '<meta name="ns-token" content=""><meta name="ns-controls" content="off">'
                '<meta name="ns-send" content="off"><meta name="ns-picks" content="off">').encode()
        Hub._send(writer, 200, "text/html; charset=utf-8", head + page.read_bytes() + b"</body></html>",
                  {"Content-Security-Policy": csp, "X-Frame-Options": None})


async def serve(port: int = SHELL_PORT, host: str = "127.0.0.1"):
    shell = Shell(port)
    server = await asyncio.start_server(shell.handle, host, port)
    print(f"one console → http://{host}:{port}", flush=True)
    return server
