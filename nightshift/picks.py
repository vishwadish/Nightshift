"""Your picks: token addresses you paste into the console.

The bot polls each one like a token it found itself and grades it on the same rules: pool and liquidity, age,
every rug check, volatility, the no-chase rule, and its own limits (open positions, losing-streak pause...).
"check" picks are graded for 30 minutes and never bought. "buy" picks are watched for up to 24 hours (before
launch too: until a pool shows up) and bought once every line passes, with the normal size caps, stop and exits.
A live buy adds the executor's own checks on top: a sell route must exist, price impact and the round-trip loss
are capped, and the swap is simulated before signing.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .calls import ADDR, SKIP, is_pubkey

MODES = ("check", "buy")
WATCH_H = {"check": 0.5, "buy": 24.0}


def parse_address(text: str) -> str | None:
    """The first real Solana address in what was pasted: a bare address, or a DexScreener / pump.fun /
    Birdeye / Solscan link that contains one. None for anything else, and for SOL/USDC/USDT themselves."""
    for m in ADDR.findall(str(text or "")[:400]):
        if is_pubkey(m) and m not in SKIP:
            return m
    return None


class Picks:
    """mint -> {"mode", "added", "until"}. Saved to the state folder, so picks survive a restart."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path) if path else None
        self.items: dict[str, dict] = {}
        if self.path and self.path.exists():
            try:
                now = time.time()
                self.items = {m: v for m, v in json.loads(self.path.read_text()).items()
                              if isinstance(v, dict) and v.get("mode") in MODES and v.get("until", 0) > now}
            except (OSError, ValueError):
                self.items = {}

    def add(self, mint: str, mode: str, now: float | None = None) -> dict:
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        now = now or time.time()
        item = {"mode": mode, "added": now, "until": now + WATCH_H[mode] * 3600}
        self.items[mint] = item
        self.save()
        return item

    def remove(self, mint: str) -> bool:
        hit = self.items.pop(mint, None) is not None
        if hit:
            self.save()
        return hit

    def rename(self, old: str, new: str) -> None:
        """A pasted pair address resolved to its token's mint."""
        if old in self.items:
            self.items[new] = self.items.pop(old)
            self.save()

    def save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.items))
            tmp.replace(self.path)
        except OSError:
            pass
