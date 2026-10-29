"""Live on-chain activity over a WebSocket (Helius; any Solana RPC that speaks the standard pubsub API).

The bot subscribes (logsSubscribe, mentions = the token's mint) to the tokens it holds. Every transaction that touches
one arrives as it lands, typically well under a second after the block. Each one marks the token "moved"; the engine
then re-prices it from Jupiter and re-checks its stop, take-half, trailing stop and target at once, instead of at the
next 3 s re-price or 15 s poll. A token trading hundreds of times a second is handed back to the 3 s re-price, because
it would flood the connection and the credits.

Standard library only: a minimal RFC 6455 client (text frames, ping/pong, close), so there's no new dependency to
audit. The URL carries the API key: it is never logged.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import ssl
import struct
import time
from urllib.parse import urlsplit

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
BUSY_PER_S = 100                       # a token busier than this goes back to the 3 s re-price


def _mask_key(url: str) -> str:
    return re.sub(r"(api[-_]key=)[^&\s]+", r"\1…", url)


def frame(payload: bytes, opcode: int = 1, mask: bytes | None = None) -> bytes:
    """One client frame: FIN set, masked (clients must mask)."""
    mask = mask or os.urandom(4)
    n = len(payload)
    head = bytes([0x80 | opcode])
    if n < 126:
        head += bytes([0x80 | n])
    elif n < 65536:
        head += bytes([0x80 | 126]) + struct.pack(">H", n)
    else:
        head += bytes([0x80 | 127]) + struct.pack(">Q", n)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


async def read_frame(reader: asyncio.StreamReader) -> tuple[bool, int, bytes]:
    """(fin, opcode, payload) of the next frame from the server."""
    b0, b1 = await reader.readexactly(2)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack(">H", await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack(">Q", await reader.readexactly(8))[0]
    mask = await reader.readexactly(4) if b1 & 0x80 else None
    data = await reader.readexactly(n)
    if mask:
        data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return bool(b0 & 0x80), b0 & 0x0F, data


class WebSocket:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    @classmethod
    async def connect(cls, url: str, timeout: float = 15.0) -> "WebSocket":
        u = urlsplit(url)
        secure = u.scheme in ("wss", "https")
        port = u.port or (443 if secure else 80)
        ctx = ssl.create_default_context() if secure else None
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(u.hostname, port, ssl=ctx, server_hostname=u.hostname if secure else None), timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = (u.path or "/") + (f"?{u.query}" if u.query else "")
        writer.write((f"GET {path} HTTP/1.1\r\nHost: {u.hostname}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                      f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: nightshift\r\n\r\n").encode())
        await writer.drain()
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
        lines = head.decode("latin-1").split("\r\n")
        if " 101 " not in lines[0] + " ":
            writer.close()
            raise ConnectionError(f"websocket upgrade refused: {lines[0][:80]}")
        accept = {k.strip().lower(): v.strip() for k, _, v in (l.partition(":") for l in lines[1:] if l)}.get("sec-websocket-accept")
        want = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        if accept != want:
            writer.close()
            raise ConnectionError("websocket handshake: bad Sec-WebSocket-Accept")
        return cls(reader, writer)

    async def send(self, obj) -> None:
        self.writer.write(frame(json.dumps(obj).encode()))
        await self.writer.drain()

    async def ping(self) -> None:
        self.writer.write(frame(b"", opcode=9))
        await self.writer.drain()

    async def recv(self) -> str | None:
        """The next text message; None when the server closes."""
        parts = []
        while True:
            fin, op, data = await read_frame(self.reader)
            if op == 8:
                return None
            if op == 9:
                self.writer.write(frame(data, opcode=10))
                await self.writer.drain()
                continue
            if op == 10:
                continue
            parts.append(data)
            if fin:
                return b"".join(parts).decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self.writer.write(frame(b"", opcode=8))
            self.writer.close()
        except Exception:
            pass

    async def aclose(self) -> None:
        self.close()
        try:
            await asyncio.wait_for(self.writer.wait_closed(), 2)
        except Exception:
            pass


class ChainStream:
    """Keeps one subscription per wanted token, reconnects on its own, and sets `changed` on every transaction."""

    def __init__(self, url: str):
        self.url = re.sub(r"^http", "ws", url)
        self.wanted: set[str] = set()
        self.subs: dict[int, str] = {}           # subscription id -> mint
        self.pending: dict[int, str] = {}        # request id -> mint, waiting for its subscription id
        self.moved: dict[str, float] = {}        # mint -> time of its last transaction
        self.busy: dict[str, float] = {}         # mint -> until when it's left to the 3 s re-price
        self.changed = asyncio.Event()
        self.connected = False
        self.events = 0
        self.reconnects = 0
        self.last_error = ""
        self._counts: dict[str, list] = {}
        self._ws: WebSocket | None = None
        self._next_id = 1
        self._task: asyncio.Task | None = None

    # ---- what to follow
    def want(self, mints) -> None:
        now = time.time()
        wanted = {m for m in mints if self.busy.get(m, 0) < now}
        if wanted == self.wanted:
            return
        self.wanted = wanted
        if self._ws is not None and self.connected:
            asyncio.ensure_future(self._sync())

    async def _sync(self) -> None:
        ws = self._ws
        if ws is None:
            return
        have = set(self.subs.values()) | set(self.pending.values())
        for m in self.wanted - have:
            rid = self._next_id
            self._next_id += 1
            self.pending[rid] = m
            await ws.send({"jsonrpc": "2.0", "id": rid, "method": "logsSubscribe",
                           "params": [{"mentions": [m]}, {"commitment": "processed"}]})
        for sid, m in list(self.subs.items()):
            if m not in self.wanted:
                del self.subs[sid]
                await ws.send({"jsonrpc": "2.0", "id": self._next_id, "method": "logsUnsubscribe", "params": [sid]})
                self._next_id += 1

    # ---- the connection
    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.ensure_future(self._run())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
        if self._ws:
            await self._ws.aclose()
            self._ws = None

    async def _run(self) -> None:
        backoff = 2.0
        while True:
            try:
                self._ws = await WebSocket.connect(self.url)
                self.connected, backoff = True, 2.0
                self.subs, self.pending = {}, {}
                await self._sync()
                pinger = asyncio.ensure_future(self._keepalive())
                try:
                    while True:
                        msg = await self._ws.recv()
                        if msg is None:
                            raise ConnectionError("closed by the server")
                        self._handle(msg)
                finally:
                    pinger.cancel()
            except asyncio.CancelledError:
                return
            except Exception as e:
                self.last_error = _mask_key(f"{type(e).__name__}: {e}")[:200]
            self.connected = False
            self._ws = None
            self.reconnects += 1
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60.0)

    async def _keepalive(self) -> None:
        while True:
            await asyncio.sleep(30)
            if self._ws:
                await self._ws.ping()

    def _handle(self, msg: str) -> None:
        try:
            d = json.loads(msg)
        except ValueError:
            return
        if "id" in d and d.get("id") in self.pending:
            m = self.pending.pop(d["id"])
            if isinstance(d.get("result"), int):
                if m in self.wanted:
                    self.subs[d["result"]] = m
                elif self._ws:                   # dropped while we waited for the id
                    asyncio.ensure_future(self._ws.send({"jsonrpc": "2.0", "id": 0, "method": "logsUnsubscribe",
                                                         "params": [d["result"]]}))
            else:
                self.last_error = str(d.get("error", {}).get("message", "subscribe refused"))[:200]
            return
        if d.get("method") != "logsNotification":
            return
        m = self.subs.get((d.get("params") or {}).get("subscription"))
        if m is None:
            return
        now = time.time()
        self.events += 1
        self.moved[m] = now
        window = self._counts.setdefault(m, [now, 0])
        if now - window[0] > 10:
            window[0], window[1] = now, 0
        window[1] += 1
        if window[1] > BUSY_PER_S * 10:            # flooding: back to the 3 s re-price for ten minutes
            self.busy[m] = now + 600
            self.want(self.wanted - {m})
        self.changed.set()

    def health(self) -> dict:
        return {"connected": self.connected, "tokens": len(self.subs), "events": self.events,
                "reconnects": self.reconnects, "busy": len([1 for t in self.busy.values() if t > time.time()]),
                "error": self.last_error or None}
