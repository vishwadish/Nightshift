"""Public Telegram channels, read from their public web page (t.me/s/<channel>): no account, no login, no API key.

Each read returns a channel's latest ~20 posts. The bot logs every new one ("tg" events, shown in the console's
Telegram card) and hands each Solana token address in it to Your picks, as "check" by default: graded on every rule
the bot uses, and never bought unless you set [telegram] mode = "buy". Only public channels have this page. Private
groups, and the Telegram app's own data on this Mac (it's encrypted), can't be read without logging in as you, which
this project doesn't do.
"""
from __future__ import annotations

import asyncio
import html
import json
import re
import urllib.request
from pathlib import Path

from ..calls import ADDR, SKIP, is_pubkey

HANDLE = re.compile(r"[A-Za-z][A-Za-z0-9_]{3,31}")
_POST = re.compile(r'data-post="([A-Za-z0-9_]+)/(\d+)"')
_TEXT = re.compile(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', re.S)
_TIME = re.compile(r'<time datetime="([^"]+)"')


def parse_page(page: str) -> list[dict]:
    """t.me/s/<channel> HTML -> [{"channel", "num", "post", "url", "time", "text", "cas"}], oldest first."""
    out = []
    for chunk in page.split('class="tgme_widget_message_wrap')[1:]:
        m = _POST.search(chunk)
        if not m:
            continue
        body = _TEXT.search(chunk)
        raw = body.group(1) if body else ""
        links = " ".join(html.unescape(h) for h in re.findall(r'href="([^"]+)"', raw))
        text = re.sub(r"<br\s*/?>", "\n", raw)
        text = html.unescape(re.sub(r"<[^>]+>", "", text))
        text = re.sub(r"[ \t]+", " ", text).strip()
        cas = []
        for a in ADDR.findall(f"{text} {links}"):
            if a not in cas and a not in SKIP and is_pubkey(a):
                cas.append(a)
        when = _TIME.search(chunk)
        ch, num = m.group(1), int(m.group(2))
        out.append({"channel": ch, "num": num, "post": f"{ch}/{num}", "url": f"https://t.me/{ch}/{num}",
                    "time": when.group(1) if when else "", "text": text, "cas": cas})
    return sorted(out, key=lambda p: p["num"])


async def _get(url: str) -> str:
    def go():
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (nightshift; reading a public channel)"})
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.read(3_000_000).decode("utf-8", "replace")
    return await asyncio.wait_for(asyncio.to_thread(go), 25)


class TelegramWatcher:
    """Reads each channel every `every_s` seconds and returns the posts it hasn't seen before."""

    def __init__(self, channels, every_s: float = 120.0, state_path: Path | None = None, fetch=None):
        self.channels = [c.lstrip("@") for c in channels if HANDLE.fullmatch(str(c).lstrip("@"))]
        self.every_s = max(float(every_s), 30.0)        # a polite pace for a public page
        self.state_path = Path(state_path) if state_path else None
        self.fetch = fetch or _get
        self.seen: dict[str, int] = {}
        self.errors = 0
        self._next = 0.0
        if self.state_path and self.state_path.exists():
            try:
                self.seen = {k: int(v) for k, v in json.loads(self.state_path.read_text()).items()}
            except (OSError, ValueError):
                self.seen = {}

    def due(self, now: float) -> bool:
        return bool(self.channels) and now >= self._next

    async def poll(self, now: float) -> list[dict]:
        self._next = now + self.every_s
        new = []
        for ch in self.channels:
            try:
                posts = parse_page(await self.fetch(f"https://t.me/s/{ch}"))
            except Exception:
                self.errors += 1
                continue
            last = self.seen.get(ch)
            fresh = [p for p in posts if last is None or p["num"] > last]
            if last is None:
                fresh = fresh[-3:]                      # first look at a channel: its latest few, not the whole page
            if posts:
                self.seen[ch] = max(last or 0, posts[-1]["num"])
            new += fresh
        if self.state_path:
            try:
                self.state_path.parent.mkdir(parents=True, exist_ok=True)
                self.state_path.write_text(json.dumps(self.seen))
            except OSError:
                pass
        return new
