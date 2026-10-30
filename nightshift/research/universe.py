"""An unbiased universe: pump.fun graduations as they happened, dead ones included, sampled by time.

Every graduation moves a token from its bonding curve into a new pool, in a transaction pump.fun's migration authority
signs. Helius returns those transactions for any past window (getTransactionsForAddress with a blockTime filter). A
token can't choose whether its graduation falls in a sampled window, so the sample doesn't favour survivors, unlike
"tokens alive today". Windows: one random 10-minute window in each 4-hour block of each day (every hour of the day
gets covered), seeded, so the same sample comes back every run.
"""
from __future__ import annotations

import random
import time

MIGRATION = "39azUYFWPz3VHgKCf3VChUwbpURdCHRxjWVowf5jUJjg"   # pump.fun's migration authority
QUOTES = {"So11111111111111111111111111111111111111112": "SOL",
          "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USD",                     # USDC
          "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USD",                     # USDT
          "USD1ttGY1N17NEEHLmELoaybftRBUSErhqYiQzvEmuB": "USD"}                      # USD1
WINDOW_S = 600
BLOCK_H = 4


def parse_migration(tx: dict) -> dict | None:
    """A graduation transaction -> the token, its new pool and the pool's opening reserves; None if it isn't one.
    The pool is the account that ends up holding both the token (100M+ of it) and a quote currency (~85 SOL)."""
    meta = tx.get("meta") or {}
    if meta.get("err") is not None:
        return None
    owners: dict[str, dict[str, float]] = {}
    for b in meta.get("postTokenBalances") or []:
        ui = b.get("uiTokenAmount") or {}
        owners.setdefault(b.get("owner") or "", {})[b["mint"]] = float(ui.get("uiAmountString") or ui.get("uiAmount") or 0)
    for owner, held in owners.items():
        coins = [(m, v) for m, v in held.items() if m not in QUOTES and v >= 1e8]
        quotes = [m for m in held if m in QUOTES]
        if owner and coins and quotes:
            mint, reserve = max(coins, key=lambda mv: mv[1])
            sig = ((tx.get("transaction") or {}).get("signatures") or [None])[0]
            return {"mint": mint, "pool": owner, "quote": QUOTES[quotes[0]], "quote_mint": quotes[0],
                    "token_reserve": reserve, "quote_reserve": held[quotes[0]],       # the pool's opening reserves
                    "t": tx.get("blockTime"), "slot": tx.get("slot"), "sig": sig}
    return None


def windows(start: float, end: float, seed: int = 29) -> list[tuple[float, float]]:
    """One random WINDOW_S window in each BLOCK_H-hour block between start and end."""
    rng, out = random.Random(seed), []
    t = start - start % (BLOCK_H * 3600)
    while t < end:
        w0 = t + rng.uniform(0, BLOCK_H * 3600 - WINDOW_S)
        if start <= w0 and w0 + WINDOW_S <= end:
            out.append((w0, w0 + WINDOW_S))
        t += BLOCK_H * 3600
    return out


async def graduations_in(rpc, t0: float, t1: float) -> tuple[list[dict], int]:
    """Every graduation between t0 and t1 (and how many successful transactions were read)."""
    found, read, token = [], 0, None
    while True:
        q = {"transactionDetails": "full", "sortOrder": "asc", "limit": 100, "encoding": "jsonParsed",
             "maxSupportedTransactionVersion": 1, "filters": {"blockTime": {"gte": int(t0), "lt": int(t1)},
                                                               "status": "succeeded"}}
        if token:
            q["paginationToken"] = token
        r = await rpc.call("getTransactionsForAddress", [MIGRATION, q])
        rows = (r.get("data") if isinstance(r, dict) else r) or []
        read += len(rows)
        found += [g for g in (parse_migration(t) for t in rows) if g]
        token = r.get("paginationToken") if isinstance(r, dict) else None
        if not token or not rows:
            return found, read
