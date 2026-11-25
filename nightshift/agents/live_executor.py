"""Agent 4, live: real fills through Jupiter Swap API v2. Exit rules are the paper executor's, unchanged.

Modes
  dry-run  real Jupiter quotes for every entry and exit (and, if the wallet is funded, a full
           simulation of the signed swap). Nothing is sent. Use it before risking money.
  real     signs and sends. Jupiter /execute lands the transaction.

Before every buy:  hard $ caps (per position, total exposure) · SOL reserve for fees · quoted price
impact <= slippage cap · quote not above the signal price by more than the chase cap · a sell quote for
the same tokens exists and the round trip loses <= max_roundtrip_loss_pct (honeypot guard) · the swap is
simulated and may only spend the base amount and <= max_sol_per_tx SOL, nothing else in the wallet.
Before every sell: the same simulation guard. Exits retry with slippage widening toward
emergency_slippage_bps; "liquidity pulled" and vanished pairs start there.

Open positions are saved to state/positions-<mode>-<wallet>.json after every fill and reloaded and
checked against the wallet on start, so a crash or restart never orphans a position. The bot only ever
sells tokens it bought itself, and has no code path that sends funds out of the wallet.
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import asdict
from pathlib import Path

from ..chain import spl
from ..chain.jupiter import Jupiter, JupiterError, network_fee_lamports, order_problem, price_impact_pct, sign
from ..chain.rpc import LAMPORTS, Rpc, RpcError, guard_swap, redact, rpc_url
from ..chain.tx import close_empty_account
from ..config import Config
from ..feeds.http import ApiError
from ..models import Position, SizeDecision, Snapshot
from .executor import EntryResult, ExitResult, PaperExecutor

_NET_ERRORS = (JupiterError, RpcError, ApiError, OSError, asyncio.TimeoutError, KeyError, ValueError)


class LiveExecutor(PaperExecutor):
    live = True

    def __init__(self, cfg: Config, keypair, mode: str = "dry-run", rpc: Rpc | None = None, jup: Jupiter | None = None):
        if mode not in ("dry-run", "real"):
            raise ValueError("mode must be 'dry-run' or 'real'")
        super().__init__(cfg.exec)
        self.full = cfg
        self.lc = cfg.live
        self.kp = keypair
        self.address = str(keypair.pubkey())
        self.mode = mode
        self.rpc = rpc or Rpc(rpc_url(self.lc.rpc_url), self.lc.rpc_rpm)
        self.jup = jup or Jupiter(self.lc.jupiter_url, self.lc.jupiter_rpm)
        self.base_sym = self.lc.base.upper()
        if self.base_sym not in ("USDC", "SOL"):
            raise ValueError("live.base must be USDC or SOL")
        self.base_mint, self.base_dec = spl.KNOWN[self.base_sym]
        self.halted_reason: str | None = None
        self.failures = 0
        self.funded = False
        self.start_equity = 0.0
        self.notes: list[str] = []
        self._sol_usd = (0.0, 0.0)
        self._mints: dict[str, tuple[int, str]] = {}
        self._bg: set[asyncio.Task] = set()
        self.state_path = Path(self.lc.state_dir) / f"positions-{mode}-{self.address[:8]}.json"

    # ------------------------------------------------------------------ setup
    async def connect(self) -> dict:
        """Read the wallet, restore saved positions, and work out the starting equity."""
        lc = self.lc
        sol_usd = await self.sol_usd()
        try:
            lamports = await self.rpc.balance(self.address)
            accounts = await self.rpc.token_accounts(self.address)
        except (ApiError, RpcError, OSError) as e:
            if self.mode == "real":                # real money can't start without reading the wallet
                raise
            # A dry run never sends anything, so an RPC that won't answer can't be allowed to stop it (24 Nov: the
            # Helius key had run out of credits, "max usage reached", and every restart died here). It carries on as
            # the unfunded test wallet it is, and says so.
            lamports, accounts = 0, []
            self.notes.append(f"wallet not read ({redact(str(e))[:120]}); the dry run carries on unfunded")
        held = {}
        for a in accounts:
            held[a["mint"]] = held.get(a["mint"], 0) + a["raw"]
        base_usd = await self._tradable_usd(lamports, held)
        self.funded = base_usd >= self.full.sizer.min_ticket_usd

        for p in self._load_state():
            onchain = min(held.get(p.mint, 0), p.raw_qty) if self.mode == "real" else p.raw_qty
            if onchain <= 0:
                self.notes.append(f"dropped saved position {p.sym}: no longer in the wallet")
                continue
            if onchain < p.raw_qty:
                self.notes.append(f"{p.sym}: wallet holds {onchain} units, state said {p.raw_qty}; using the wallet")
                p.cost_open *= onchain / p.raw_qty
                p.qty = onchain / 10 ** p.decimals
                p.raw_qty = onchain
            self.positions[p.id] = p
            self._next_id = max(self._next_id, p.id + 1)
        open_cost = sum(p.cost_open for p in self.positions.values())

        if self.mode == "real":
            if lamports < lc.sol_reserve * LAMPORTS:
                raise RpcError(f"wallet has {lamports / LAMPORTS:.4f} SOL; keep at least {lc.sol_reserve:g} SOL for fees")
            if not self.funded and not self.positions:
                raise RpcError(f"wallet has ${base_usd:.2f} of {self.base_sym} to trade with; deposit some first")
            self.start_equity = base_usd + open_cost
        else:   # kept paper positions were bought out of this same balance, which a restart doesn't lower
            self.start_equity = base_usd if self.funded else self.full.run.start_balance
        self.save_state()
        return {"address": self.address, "mode": self.mode, "base": self.base_sym, "sol": lamports / LAMPORTS,
                "sol_usd": sol_usd, "tradable_usd": round(base_usd, 2), "funded": self.funded,
                "restored": len(self.positions), "start_equity": round(self.start_equity, 2),
                "jupiter_key": self.jup.keyed, "jupiter_key_from": getattr(self.jup, "key_source", "?"), "rpc": redact(self.rpc.url), "notes": self.notes}

    async def sol_usd(self) -> float:
        price, at = self._sol_usd
        if time.time() - at > 60 or not price:
            got = (await self.jup.prices([spl.SOL_MINT])).get(spl.SOL_MINT)
            if got:
                self._sol_usd = price, at = got, time.time()
        if not price:
            raise JupiterError("no SOL price")
        return price

    async def _tradable_usd(self, lamports: int, held: dict[str, int]) -> float:
        if self.base_sym == "SOL":
            return max(lamports / LAMPORTS - self.lc.sol_reserve, 0.0) * await self.sol_usd()
        return held.get(self.base_mint, 0) / 10 ** self.base_dec

    async def _to_usd(self, raw_base: int) -> float:
        if self.base_sym == "SOL":
            return raw_base / LAMPORTS * await self.sol_usd()
        return raw_base / 10 ** self.base_dec

    async def _from_usd(self, usd: float) -> int:
        if self.base_sym == "SOL":
            return int(usd / await self.sol_usd() * LAMPORTS)
        return int(usd * 10 ** self.base_dec)

    async def _mint_meta(self, s: Snapshot) -> tuple[int, str]:
        if s.mint not in self._mints:
            if s.decimals is not None and s.token_program:
                self._mints[s.mint] = (s.decimals, s.token_program)
            else:
                program, dec = await self.rpc.mint_info(s.mint)
                self._mints[s.mint] = (dec, program)
        return self._mints[s.mint]

    async def _token_raw(self, mint: str) -> int:
        return sum(a["raw"] for a in await self.rpc.token_accounts(self.address) if a["mint"] == mint)

    def _fail(self, why: str) -> None:
        self.failures += 1
        self.notes.append(why)
        if self.failures >= self.lc.max_failures and not self.halted_reason:
            self.halted_reason = f"{self.failures} failed swaps in a row: no new entries (exits keep trying)"

    async def _guard(self, tx_b64: str, spend_mint: str, spend_raw: int, extra_sol: int = 0) -> tuple[bool, str]:
        accounts = await self.rpc.token_accounts(self.address)
        allowed = {a["account"]: spend_raw for a in accounts if a["mint"] == spend_mint}
        return await guard_swap(self.rpc, tx_b64, self.address, accounts, allowed,
                                int(self.lc.max_sol_per_tx * LAMPORTS) + extra_sol)

    # ------------------------------------------------------------------ entries
    async def aenter(self, s: Snapshot, size: SizeDecision, reason: str,
                     stop_pct: float | None = None, trail_pct: float | None = None, playbook: str = "") -> EntryResult:
        c, lc = self.cfg, self.lc
        if self.halted_reason:
            return EntryResult(False, reason=self.halted_reason)
        exposure = sum(p.cost_open for p in self.positions.values())
        usd = min(size.usd, lc.max_position_usd, lc.max_exposure_usd - exposure)
        if usd < self.full.sizer.min_ticket_usd:
            return EntryResult(False, reason=f"live caps leave ${max(usd, 0):.2f} (< ${self.full.sizer.min_ticket_usd:g} ticket)")
        taker = self.address if (self.mode == "real" or self.funded) else None
        try:
            dec, program = await self._mint_meta(s)
            sol_usd = await self.sol_usd()
            if self.mode == "real":
                lamports = await self.rpc.balance(self.address)
                if lamports < lc.sol_reserve * LAMPORTS:
                    self.halted_reason = f"SOL {lamports / LAMPORTS:.4f} below the {lc.sol_reserve:g} reserve: no new entries"
                    return EntryResult(False, reason=self.halted_reason)
            amount_in = await self._from_usd(usd)
            pre_raw = await self._token_raw(s.mint) if self.mode == "real" else 0   # tokens you already hold
            o = await self.jup.order(self.base_mint, s.mint, amount_in, taker=taker,
                                     slippage_bps=lc.buy_slippage_bps, priority_cap_lamports=lc.priority_fee_cap_lamports)
            why = order_problem(o, taker)
            if why:
                return EntryResult(False, reason=f"buy: {why}")
            impact = price_impact_pct(o)
            if impact > c.slippage_cap_pct:
                return EntryResult(False, reason=f"price impact {impact:.2f}% > cap {c.slippage_cap_pct:g}%")
            quoted_raw = int(o["outAmount"])
            in_usd = await self._to_usd(int(o.get("inAmount") or amount_in))
            quote_px = in_usd / (quoted_raw / 10 ** dec)
            ran = (quote_px / s.price - 1) * 100 - impact
            if ran > c.max_chase_pct:
                return EntryResult(False, reason=f"quote {ran:+.1f}% above signal price (chase cap {c.max_chase_pct:g}%)")
            if lc.sellability_check:
                back = await self.jup.order(s.mint, self.base_mint, quoted_raw)
                if order_problem(back, None):
                    return EntryResult(False, reason="no sell route for this token (possible honeypot)")
                rt = (1 - await self._to_usd(int(back["outAmount"])) / in_usd) * 100
                if rt > lc.max_roundtrip_loss_pct:
                    return EntryResult(False, reason=f"buying and selling now would lose {rt:.1f}% "
                                                     f"(cap {lc.max_roundtrip_loss_pct:g}%)")
            if o.get("transaction") and lc.simulate_before_sign:
                ok, note = await self._guard(o["transaction"], self.base_mint, amount_in,
                                             amount_in if self.base_sym == "SOL" else 0)
                if not ok:
                    if self.mode == "real":
                        self._fail(f"buy {s.sym} blocked by guard: {note}")
                    return EntryResult(False, reason=f"guard: {note}")
        except _NET_ERRORS as e:
            return EntryResult(False, reason=f"buy error: {str(e)[:200]}")

        fee_usd = network_fee_lamports(o) / LAMPORTS * sol_usd + float(o.get("feeBps") or 0) / 1e4 * in_usd
        if self.mode == "dry-run":
            got_raw, spent_raw, sig = quoted_raw, int(o.get("inAmount") or amount_in), "dry-run"
        else:
            got_raw, spent_raw, sig, err = await self._execute_buy(o, s.mint, pre_raw)
            if got_raw <= 0:
                self._fail(f"buy {s.sym} failed: {err}")
                return EntryResult(False, reason=f"buy failed: {err}")
            self.failures = 0

        # from here on the tokens are (or, in dry-run, would be) in the wallet: record it no matter what
        spent_usd = await self._to_usd(spent_raw)
        qty = got_raw / 10 ** dec
        cost = spent_usd + network_fee_lamports(o) / LAMPORTS * sol_usd
        avg = cost / qty
        slip = (spent_usd / qty / s.price - 1) * 100 if s.price > 0 else 0.0
        sized = SizeDecision(True, usd=cost, pct=size.pct * cost / size.usd if size.usd else 0.0, reason=size.reason)
        p = self.open_position(s, sized, reason, avg, qty, cost, fee_usd, slip, stop_pct, trail_pct, playbook)
        p.raw_qty, p.decimals, p.token_program = got_raw, dec, program
        p.signatures.append(sig)
        self.save_state()
        return EntryResult(True, p, slip, fee_usd)

    async def _execute_buy(self, o: dict, mint: str, pre_raw: int) -> tuple[int, int, str, str]:
        """(tokens received, base spent, signature, error). pre_raw: balance of this token before the buy."""
        try:
            r = await self.jup.execute(sign(o["transaction"], self.kp, self.address), o["requestId"])
        except _NET_ERRORS as e:
            # unknown outcome: it may still have landed, so look in the wallet before giving up
            await asyncio.sleep(8)
            try:
                got = max(await self._token_raw(mint) - pre_raw, 0)
            except _NET_ERRORS:
                got = 0
            return got, int(o.get("inAmount") or 0), "", f"execute error ({e}); found {got} units in wallet"
        if r.get("status") != "Success":
            return 0, 0, r.get("signature", ""), f"{r.get('error') or 'failed'} (code {r.get('code')})"
        got = int(r.get("totalOutputAmount") or r.get("outputAmountResult") or 0)
        if got <= 0:
            try:
                got = max(await self._token_raw(mint) - pre_raw, 0)
            except _NET_ERRORS:
                got = int(o.get("outAmount") or 0)      # it landed: record the quote rather than lose the position
        return got, int(r.get("totalInputAmount") or r.get("inputAmountResult") or o.get("inAmount") or 0), \
            r.get("signature", ""), ""

    # ------------------------------------------------------------------ exits
    async def aclose(self, p: Position, s: Snapshot, reason: str, fraction: float = 1.0) -> ExitResult | None:
        lc = self.lc
        emergency = reason.startswith("liquidity pulled") or not s.pair
        held = p.raw_qty
        if self.mode == "real":
            try:
                held = min(await self._token_raw(p.mint), p.raw_qty)   # never sell more than the bot bought
            except _NET_ERRORS:
                held = p.raw_qty
            if held <= 0:
                x = self.book_exit(p, s, f"{reason} · tokens no longer in wallet", 1.0, p.qty, 0.0, 0.0, 0.0, 0.0)
                self.save_state()
                return x
        raw = held if fraction >= 1 else int(held * fraction)
        if raw <= 0:
            return None
        n = max(lc.exit_retries, 1)
        lo = lc.emergency_slippage_bps if emergency else lc.sell_slippage_bps
        ladder = [int(lo + (lc.emergency_slippage_bps - lo) * i / max(n - 1, 1)) for i in range(n)]
        taker = self.address if self.mode == "real" else None
        last = "no attempt"
        got = 0
        sig = ""
        o: dict = {}
        for bps in ladder:
            try:
                o = await self.jup.order(p.mint, self.base_mint, raw, taker=taker, slippage_bps=bps,
                                         priority_cap_lamports=lc.priority_fee_cap_lamports)
                why = order_problem(o, taker)
                if why:
                    last = why
                    continue
                if self.mode == "dry-run":
                    got, sig = int(o["outAmount"]), "dry-run"
                    break
                if lc.simulate_before_sign:
                    ok, note = await self._guard(o["transaction"], p.mint, raw)
                    if not ok:
                        last = f"guard: {note}"
                        continue
                r = await self.jup.execute(sign(o["transaction"], self.kp, self.address), o["requestId"])
                if r.get("status") == "Success":
                    got = int(r.get("totalOutputAmount") or r.get("outputAmountResult") or 0)
                    raw = int(r.get("totalInputAmount") or r.get("inputAmountResult") or raw)
                    sig = r.get("signature", "")
                    break
                last = f"{r.get('error') or 'failed'} (code {r.get('code')}) at {bps / 100:g}% slippage"
            except _NET_ERRORS as e:
                last = str(e)[:200]
        if got <= 0:
            if self.mode == "real":
                self._fail(f"sell {p.sym} failed: {last}")
            return None
        if self.mode == "real":
            self.failures = 0

        try:
            sol_usd = await self.sol_usd()
        except _NET_ERRORS:
            sol_usd = self._sol_usd[0]
        net_fee = network_fee_lamports(o) / LAMPORTS * sol_usd
        gross = await self._to_usd(got)
        fee_usd = net_fee + float(o.get("feeBps") or 0) / 1e4 * gross
        sold = raw / 10 ** p.decimals
        partial = raw < held
        avg = gross / sold if sold else 0.0
        slip = (1 - avg / s.price) * 100 if s.price > 0 else 0.0
        x = self.book_exit(p, s, reason, fraction if partial else 1.0, sold if partial else p.qty,
                           gross - net_fee, avg, slip, fee_usd, sig)
        if partial:
            p.raw_qty = held - raw
        elif self.mode == "real" and lc.reclaim_rent:
            self._spawn(self._reclaim(p.mint))
        self.save_state()
        return x

    async def aclose_all(self, snaps: dict[str, Snapshot], t: float, reason: str) -> list[ExitResult]:
        out = []
        for p in list(self.positions.values()):
            x = await self.aclose(p, self._last_known(p, snaps, t), reason)
            if x is not None:
                out.append(x)
        await self.drain()
        return out

    # ------------------------------------------------------------------ housekeeping
    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def drain(self) -> None:
        if self._bg:
            await asyncio.gather(*self._bg, return_exceptions=True)

    async def _reclaim(self, mint: str) -> None:
        """Close the emptied token account, and any other empty one a multi-hop route opened for a token in between
        (29 Oct: a USDC -> pSo1… -> JUP buy left the pSo1 account open). ~0.0015 SOL rent each comes back.
        Never the base, wrapped SOL or a token with an open position."""
        await asyncio.sleep(5)
        keep = {self.base_mint, spl.SOL_MINT} | {p.mint for p in self.positions.values()}
        try:
            for a in await self.rpc.token_accounts(self.address):
                if a["raw"] == 0 and (a["mint"] == mint or a["mint"] not in keep):
                    await close_empty_account(self.rpc, self.kp, a["account"], a["program"])
        except _NET_ERRORS as e:
            self.notes.append(f"could not reclaim rent for {mint[:6]}…: {e}")

    async def reconcile(self, book_equity: float) -> dict:
        """Wallet vs the bot's books, for the log."""
        try:
            lamports = await self.rpc.balance(self.address)
            held = {}
            for a in await self.rpc.token_accounts(self.address):
                held[a["mint"]] = held.get(a["mint"], 0) + a["raw"]
            base_usd = await self._tradable_usd(lamports, held)
        except _NET_ERRORS as e:
            return {"error": str(e)[:200]}
        open_cost = sum(p.cost_open for p in self.positions.values())
        out = {"address": self.address, "sol": round(lamports / LAMPORTS, 6), "base": self.base_sym,
               "tradable_usd": round(base_usd, 2), "open_cost_usd": round(open_cost, 2),
               "book_equity_usd": round(book_equity, 2), "mode": self.mode}
        if self.mode == "real":
            out["drift_usd"] = round(base_usd + open_cost - book_equity, 2)   # SOL fees + rounding
        if self.notes:
            out["notes"], self.notes = self.notes[-10:], []
        return out

    def save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        data = {"wallet": self.address, "mode": self.mode, "base": self.base_sym, "saved": time.time(),
                "positions": [asdict(p) for p in self.positions.values()]}
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.replace(tmp, self.state_path)

    def _load_state(self) -> list[Position]:
        if not self.state_path.exists():
            return []
        d = json.loads(self.state_path.read_text())
        if d.get("wallet") != self.address:
            self.notes.append(f"{self.state_path} belongs to another wallet; ignored")
            return []
        return [Position(**p) for p in d.get("positions", [])]
