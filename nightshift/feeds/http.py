"""Tiny stdlib HTTP client with per-host rate limiting and 429 back-off."""
from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request


class ApiError(Exception):
    def __init__(self, status: int, body, url: str):
        super().__init__(f"HTTP {status} from {url.split('?')[0]}: {str(body)[:300]}")
        self.status = status
        self.body = body


class RateLimitedClient:
    def __init__(self, per_minute: int, timeout: float = 10.0, headers: dict | None = None,
                 none_on: tuple[int, ...] = (404,)):
        self.min_interval = 60.0 / per_minute
        self.timeout = timeout
        self.headers = {"Accept": "application/json", "User-Agent": "nightshift/0.1", **(headers or {})}
        self.none_on = none_on            # statuses that mean "nothing here" (RugCheck answers 400 for unknown tokens)
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def get_json(self, url: str, retries: int = 3):
        return await self._request(url, None, retries)

    async def post_json(self, url: str, payload, retries: int = 0):
        """POSTs are not retried by default: a resent transaction or RPC write must be a deliberate choice."""
        return await self._request(url, json.dumps(payload).encode(), retries)

    async def _request(self, url: str, data: bytes | None, retries: int):
        for attempt in range(retries + 1):
            async with self._lock:
                wait = self._last + self.min_interval - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._last = time.monotonic()
            try:
                # hard deadline: urlopen's timeout is per socket operation, so DNS stalls or a server
                # trickling bytes can otherwise block for minutes
                return await asyncio.wait_for(asyncio.to_thread(self._do, url, data), self.timeout * 2)
            except ApiError as e:
                if e.status == 429 and attempt < retries:
                    await asyncio.sleep(2 ** attempt * 5)
                    continue
                if e.status in self.none_on:
                    return None
                raise
            except (urllib.error.URLError, TimeoutError, asyncio.TimeoutError):
                if attempt < retries:
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise

    def _do(self, url: str, data: bytes | None):
        headers = dict(self.headers)
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                body = json.loads(raw)
            except ValueError:
                body = raw
            raise ApiError(e.code, body, url) from None
