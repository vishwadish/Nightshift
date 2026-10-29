"""Send from the console: the same checks as `wallet send`, plus your passphrase on every send.

Only the console's authenticated endpoints call this, in sessions that have a wallet. The strategy and
executor code never import it: the bot can't move funds out on its own.
"""
from __future__ import annotations

import asyncio

from .chain import keystore, transfer
from .chain.rpc import LAMPORTS, Rpc, rpc_url
from .config import Config

MAX_WRONG_PASSPHRASES = 5


class ConsoleWallet:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.path = cfg.live.keystore
        self.address = keystore.address(self.path)
        self.wrong = 0

    def _rpc(self) -> Rpc:
        return Rpc(rpc_url(self.cfg.live.rpc_url), self.cfg.live.rpc_rpm)

    async def _plan(self, to: str, amount: str, token: str) -> transfer.SendPlan:
        rpc = self._rpc()
        return await transfer.simulate(rpc, self.address, await transfer.plan(rpc, self.address, to, amount, token))

    async def preview(self, to: str, amount: str, token: str) -> dict:
        p = await self._plan(to, amount, token)
        return {"to": p.to, "amount": p.ui, "symbol": p.symbol, "fee_sol": round(p.fee_lamports / LAMPORTS, 6),
                "creates_account": p.creates_account, "warnings": p.warnings, "check": p.sim}

    async def send(self, to: str, amount: str, token: str, passphrase: str, confirm: str) -> dict:
        if self.wrong >= MAX_WRONG_PASSPHRASES:
            raise transfer.SendError("too many wrong passphrases: sending is locked until the bot restarts")
        if (confirm or "").strip() != (to or "").strip()[:4]:
            raise transfer.SendError("those 4 characters don't match the start of the recipient address")
        try:
            kp = await asyncio.to_thread(keystore.load, self.path, passphrase or "")
        except keystore.KeystoreError:
            self.wrong += 1
            raise transfer.SendError(f"wrong passphrase ({MAX_WRONG_PASSPHRASES - self.wrong} tries left)") from None
        if str(kp.pubkey()) != self.address:
            raise transfer.SendError("keystore doesn't match this session's wallet")
        self.wrong = 0
        p = await self._plan(to, amount, token)                  # fresh plan and simulation, right before signing
        sig = await transfer.execute(self._rpc(), kp, p)
        return {"signature": sig, "explorer": f"https://solscan.io/tx/{sig}", "amount": p.ui, "symbol": p.symbol, "to": p.to}
