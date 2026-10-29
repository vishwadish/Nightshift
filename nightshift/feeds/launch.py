"""Who bought a token in its first seconds, and how much of it they still hold: bundles and snipers.

A launchpad token (pump.fun and the like) starts with one transaction that mints the whole supply into its bonding
curve, usually with the creator's own first buy in it. The trades right after it show what trading tools call:
  bundle   a block with 4 or more buys (Axiom's definition), the creator's included: one team buying through
           several wallets at once, to look like demand and to hold a big share cheaply
  sniper   a wallet other than the creator that bought in the token's first 5 blocks (~2 s): bots that sell into
           the first real buyers
What they held when those first blocks were over never changes (the liquidity side, the curve and the pool it moves
to, doesn't count). What they still hold now is the risk: that supply can be sold on us.

Two Helius calls and a third for owners:
  getTransactionsForAddress(mint, oldest first, 100, full)    the first trades (one call, ~10 credits)
  getTokenLargestAccounts(mint) + getMultipleAccounts          the 20 biggest holders now, and who owns them
Holders outside the top 20 are small, so they're left out. Tokens that didn't start on a curve are not measured.
"""
from __future__ import annotations

from collections import defaultdict

WINDOW_SLOTS = 5          # "snipers": bought within the first 5 blocks after the launch block (~2 s)
BUNDLE_BUYS = 4           # "bundle": 4+ buys in one block
FIRST_TXS = 100


def _amounts(balances, mint: str) -> dict[str, float]:
    out: dict[str, float] = defaultdict(float)
    for b in balances or []:
        if b.get("mint") != mint or not b.get("owner"):
            continue
        ui = b.get("uiTokenAmount") or {}
        out[b["owner"]] += float(ui.get("uiAmountString") or ui.get("uiAmount") or 0)
    return out


def _signer(tx: dict) -> str | None:
    keys = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    k = keys[0] if keys else None
    return k.get("pubkey") if isinstance(k, dict) else k


def parse_launch(txs: list[dict], mint: str) -> dict | None:
    """The first transactions of a mint (oldest first, jsonParsed) -> who bought what in its first blocks.
    None when it didn't start on a curve (nothing like a launch to measure)."""
    rows = []
    for t in txs or []:
        meta = t.get("meta") or {}
        if meta.get("err") is not None or "slot" not in t:
            continue
        pre, post = _amounts(meta.get("preTokenBalances"), mint), _amounts(meta.get("postTokenBalances"), mint)
        delta = {o: post.get(o, 0.0) - pre.get(o, 0.0) for o in set(pre) | set(post)}
        rows.append((t["slot"], {o: v for o, v in delta.items() if abs(v) > 1e-9}, _signer(t)))
    if not rows:
        return None
    slot0, first, creator = rows[0]
    supply = sum(v for v in first.values() if v > 0)
    curve = max(first, key=first.get) if first else None
    if not curve or supply <= 0 or first[curve] < 0.5 * supply:
        return None
    # the liquidity side never counts as a buyer: the curve, and whatever took its tokens when it sold out (the new
    # pool; some launches fill the curve and move to their pool inside the first block)
    liquidity, left = {curve}, 0.0
    net: dict[str, float] = defaultdict(float)                # each wallet's position at the end of the window
    buys: dict[int, set[str]] = defaultdict(set)              # block -> wallets that bought in it
    for slot, delta, _ in rows:
        if slot - slot0 >= WINDOW_SLOTS:
            break
        before, left = left, left + delta.get(curve, 0.0)
        if before > 0 and left <= 0.001 * supply:
            liquidity |= {o for o, v in delta.items() if v > 0}
        for o, v in delta.items():
            if o in liquidity:
                continue
            net[o] += v
            if v > 0:
                buys[slot].add(o)
    bundle_slots = [s for s, who in buys.items() if len(who) >= BUNDLE_BUYS]
    bundlers = {o for s in bundle_slots for o in buys[s]}
    snipers = {o for who in buys.values() for o in who if o != creator}
    pct = lambda who: round(min(sum(max(net[o], 0.0) for o in who) / supply * 100, 100.0), 2)
    return {
        "supply": supply, "creator": creator, "curve": curve,
        "bundlers": sorted(bundlers), "snipers": sorted(snipers),
        # what each group held when the first 5 blocks were over
        "dev_bought_pct": pct({creator}), "bundle_bought_pct": pct(bundlers), "sniper_bought_pct": pct(snipers),
        "early_buys": sum(len(who) for who in buys.values()),
        "complete": rows[-1][0] - slot0 >= WINDOW_SLOTS,        # saw past the window (100 txs may not reach it)
    }


def held_now(launch: dict, holders: dict[str, float]) -> dict:
    """The share of supply the bundlers and the snipers still hold, from the top holders now."""
    supply = launch["supply"]
    held = lambda who: round(sum(holders.get(o, 0.0) for o in who) / supply * 100, 2)
    return {"bundle_pct": held(launch["bundlers"]), "sniper_pct": held(launch["snipers"])}


async def first_trades(rpc, mint: str) -> list[dict]:
    r = await rpc.call("getTransactionsForAddress", [mint, {"transactionDetails": "full", "sortOrder": "asc",
                                                             "limit": FIRST_TXS, "encoding": "jsonParsed",
                                                             "maxSupportedTransactionVersion": 1}])
    return (r.get("data") if isinstance(r, dict) else r) or []


async def top_holders(rpc, mint: str) -> dict[str, float]:
    """Owner wallet -> tokens, for the 20 biggest token accounts."""
    r = await rpc.call("getTokenLargestAccounts", [mint])
    accts = [(a["address"], float(a.get("uiAmountString") or a.get("uiAmount") or 0)) for a in (r or {}).get("value") or []]
    if not accts:
        return {}
    info = await rpc.call("getMultipleAccounts", [[a for a, _ in accts], {"encoding": "jsonParsed"}])
    out: dict[str, float] = defaultdict(float)
    for (_, amount), acc in zip(accts, (info or {}).get("value") or []):
        owner = ((((acc or {}).get("data") or {}).get("parsed") or {}).get("info") or {}).get("owner")
        if owner:
            out[owner] += amount
    return out

