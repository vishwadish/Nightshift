"""Minimal async Solana JSON-RPC client (stdlib HTTP), plus the pre-sign simulation guard."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import time
from pathlib import Path

from ..feeds.http import RateLimitedClient
from . import spl

LAMPORTS = 1_000_000_000
RPC_ENV = "NIGHTSHIFT_RPC_URL"
SETTINGS = Path("~/.config/nightshift/settings.json")


class RpcError(Exception):
    pass


def rpc_url(configured: str, settings: Path = SETTINGS) -> str:
    """$NIGHTSHIFT_RPC_URL, else `rpc_url` in ~/.config/nightshift/settings.json, else the config value.

    Private RPC URLs carry an API key, so they live outside the project folder, never in config/*.toml.
    """
    if os.environ.get(RPC_ENV):
        return os.environ[RPC_ENV]
    try:
        url = json.loads(Path(os.path.expanduser(str(settings))).read_text()).get("rpc_url")
    except (OSError, ValueError, AttributeError):
        url = None
    return url or configured


def redact(url: str) -> str:
    """For logs and screens: drop the query string, where providers put the API key."""
    return url.split("?")[0]


PUBLIC_RPC = "api.mainnet-beta.solana.com"


class Rpc:
    def __init__(self, url: str, per_minute: int = 0):
        """per_minute 0 = auto: 100/min on the public endpoint, 300/min (5/s) on a private one
        (Helius Free allows 10/s, so this leaves room for `wallet` commands running alongside)."""
        self.url = url
        self.http = RateLimitedClient(per_minute or (100 if PUBLIC_RPC in url else 300), timeout=20)

    async def call(self, method: str, params: list | None = None):
        # every call we make is idempotent (re-sending the same signed transaction can only land once)
        r = await self.http.post_json(self.url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or []},
                                      retries=2)
        if r is None:
            raise RpcError(f"{method}: empty response")
        if r.get("error"):
            raise RpcError(f"{method}: {r['error'].get('message', r['error'])}")
        return r.get("result")

    # ---- reads ---------------------------------------------------------------
    async def balance(self, address: str) -> int:
        return (await self.call("getBalance", [address, {"commitment": "confirmed"}]))["value"]

    async def token_accounts(self, owner: str) -> list[dict]:
        """Every token account the wallet owns, both token programs: mint, raw amount, decimals, account, program."""
        out = []
        for program in (spl.TOKEN_PROGRAM, spl.TOKEN_2022_PROGRAM):
            res = await self.call("getTokenAccountsByOwner", [owner, {"programId": program},
                                                              {"encoding": "jsonParsed", "commitment": "confirmed"}])
            for acc in res["value"]:
                info = acc["account"]["data"]["parsed"]["info"]
                ta = info["tokenAmount"]
                out.append({"account": acc["pubkey"], "mint": info["mint"], "raw": int(ta["amount"]),
                            "decimals": int(ta["decimals"]), "ui": float(ta.get("uiAmountString") or 0),
                            "program": program, "state": info.get("state")})
        return out

    async def mint_info(self, mint: str) -> tuple[str, int]:
        """(owning token program, decimals) for a mint."""
        res = await self.call("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
        v = res and res.get("value")
        if not v:
            raise RpcError(f"mint {mint} not found")
        return v["owner"], int(v["data"]["parsed"]["info"]["decimals"])

    async def account_exists(self, address: str) -> bool:
        res = await self.call("getAccountInfo", [address, {"encoding": "base64"}])
        return bool(res and res.get("value"))

    async def latest_blockhash(self) -> tuple[str, int]:
        v = (await self.call("getLatestBlockhash", [{"commitment": "confirmed"}]))["value"]
        return v["blockhash"], int(v["lastValidBlockHeight"])

    async def block_height(self) -> int:
        return int(await self.call("getBlockHeight", [{"commitment": "confirmed"}]))

    # ---- writes --------------------------------------------------------------
    async def simulate(self, tx_b64: str, accounts: list[str] | None = None) -> dict:
        cfg = {"encoding": "base64", "sigVerify": False, "replaceRecentBlockhash": True, "commitment": "confirmed"}
        if accounts:
            cfg["accounts"] = {"encoding": "base64", "addresses": accounts}
        return (await self.call("simulateTransaction", [tx_b64, cfg]))["value"]

    async def send(self, tx_b64: str) -> str:
        return await self.call("sendTransaction", [tx_b64, {"encoding": "base64", "skipPreflight": False,
                                                            "preflightCommitment": "confirmed", "maxRetries": 5}])

    async def confirm(self, sig: str, last_valid_height: int, timeout_s: float = 90) -> dict:
        """Poll until confirmed, failed, or the blockhash expired. Returns the signature status."""
        end = time.monotonic() + timeout_s
        while time.monotonic() < end:
            st = (await self.call("getSignatureStatuses", [[sig], {"searchTransactionHistory": True}]))["value"][0]
            if st and st.get("err"):
                raise RpcError(f"transaction failed on chain: {st['err']}")
            if st and st.get("confirmationStatus") in ("confirmed", "finalized"):
                return st
            if await self.block_height() > last_valid_height:
                raise RpcError("transaction expired before it landed (blockhash too old)")
            await asyncio.sleep(2)
        raise RpcError(f"not confirmed after {timeout_s:.0f}s; check {explorer(sig)}")


def explorer(sig: str) -> str:
    return f"https://solscan.io/tx/{sig}"


def token_amount_from_data(data_b64: str) -> int:
    """SPL token account layout (both programs): mint 32 | owner 32 | amount u64 LE."""
    raw = base64.b64decode(data_b64)
    return struct.unpack_from("<Q", raw, 64)[0] if len(raw) >= 72 else 0


async def guard_swap(rpc: Rpc, tx_b64: str, wallet: str, accounts: list[dict], allowed: dict[str, int],
                     max_sol_spend: int) -> tuple[bool, str]:
    """Simulate a swap we're about to sign and check it only moves what it should.

    accounts: the wallet's token accounts ({account, raw}). allowed: token account -> max raw decrease
    (the account we're spending from). Every other token account must not go down, and the wallet's
    SOL may drop by at most max_sol_spend lamports. Returns (ok, reason).
    """
    # the account we spend from first, then everything else (a dedicated bot wallet has only a few)
    watch = sorted(accounts, key=lambda a: a["account"] not in allowed)[:40]
    addrs = [wallet] + [a["account"] for a in watch]
    pre_sol = await rpc.balance(wallet)
    v = await rpc.simulate(tx_b64, addrs)
    if v.get("err"):
        logs = " | ".join((v.get("logs") or [])[-3:])
        return False, f"simulation failed: {v['err']} {logs[:300]}"
    post = v.get("accounts") or []
    if not post or post[0] is None:
        return False, "simulation returned no wallet state"
    spent = pre_sol - int(post[0]["lamports"])
    if spent > max_sol_spend:
        return False, f"would spend {spent / LAMPORTS:.6f} SOL (> guard {max_sol_spend / LAMPORTS:.6f})"
    for a, acc in zip(watch, post[1:]):
        after = token_amount_from_data(acc["data"][0]) if acc else 0
        drop = a["raw"] - after
        if drop > allowed.get(a["account"], 0):
            return False, f"would move {drop} units out of token account {a['account'][:6]}… (not part of this trade)"
    return True, f"simulated ok · {v.get('unitsConsumed', '?')} CU · SOL spend {spent / LAMPORTS:.6f}"
