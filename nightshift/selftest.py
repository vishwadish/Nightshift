"""One small round trip through the bot's own buy and sell code, before trusting it with a session.

  .venv/bin/python -m nightshift selftest            # real quotes, the buy simulated as signed; nothing is sent
  .venv/bin/python -m nightshift selftest --real     # buys $3 of JUP and sells it straight back (a few cents)

It is the same LiveExecutor a session uses, with the same guards: dollar caps, SOL reserve, price impact, chase cap,
the sell-back (honeypot) check, and the simulation that lets a swap spend only the base and <= max_sol_per_tx SOL.
Then the emptied token account is closed and its rent comes back. A deep, well-known token (JUP) stands in for a
memecoin, so the only thing being tested is the plumbing: wallet, RPC, Jupiter key, signing, landing, cleanup.
A position left over by an interrupted test is sold first.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path

from .chain import spl
from .chain.rpc import LAMPORTS
from .models import SizeDecision, Snapshot

JUP_MINT = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"


async def _balances(ex) -> tuple[int, dict[str, int]]:
    held: dict[str, int] = {}
    for a in await ex.rpc.token_accounts(ex.address):
        held[a["mint"]] = held.get(a["mint"], 0) + a["raw"]
    return await ex.rpc.balance(ex.address), held


async def _snap(ex, mint: str) -> Snapshot:
    price = (await ex.jup.prices([mint])).get(mint)
    if not price:
        raise SystemExit(f"no Jupiter price for {mint}")
    return Snapshot("$JUP" if mint == JUP_MINT else "$TEST", mint, "selftest", time.time(), price,
                    10_000_000, 0, 0, 0, 0, 10_000)


async def _arrived(ex, mint: str, want: int, timeout_s: float = 30) -> int:
    """Wait until the RPC shows the tokens (it can lag the swap by a second or two)."""
    end = time.time() + timeout_s
    while True:
        got = (await _balances(ex))[1].get(mint, 0)
        if got >= want or time.time() > end:
            return got
        await asyncio.sleep(1.5)


async def run(cfg, keypair, real: bool, usd: float, mint: str = JUP_MINT, confirm=input, wait_s: float = 30,
              make=None) -> bool:
    from .agents.live_executor import LiveExecutor
    cfg = replace(cfg, live=replace(cfg.live, state_dir=str(Path(cfg.live.state_dir) / "selftest")))  # never a session's
    ex = (make or LiveExecutor)(cfg, keypair, "real" if real else "dry-run")
    summary = await ex.connect()
    sol_usd = summary["sol_usd"]
    print(f"wallet   {ex.address}\n         {summary['sol']:.4f} SOL · ${summary['tradable_usd']:.2f} {summary['base']} · "
          f"Jupiter key: {'yes' if summary['jupiter_key'] else 'NO (slow public limits)'} · RPC {summary['rpc']}")
    for note in summary["notes"]:
        print(f"         note: {note}")
    if not summary["funded"]:
        print(f"\nnot funded: needs ${cfg.sizer.min_ticket_usd:g}+ of {summary['base']} (and "
              f"{cfg.live.sol_reserve:g}+ SOL). Fund it, then run this again.")
        return False
    if real:
        last4 = ex.address[-4:]
        typed = confirm(f"\nREAL MONEY: buys ${usd:g} of JUP and sells it straight back. Type TRADE {last4} to go: ").strip()
        if typed not in (f"TRADE {last4}", last4):
            print("not confirmed, nothing sent")
            return False
    ok = True
    for p in list(ex.positions.values()):                                   # an interrupted earlier test
        print(f"\nleftover from an earlier test: {p.qty:g} {p.sym}; selling it first")
        x = await ex.aclose(p, await _snap(ex, p.mint), "self-test leftover")
        print(f"         {'sold' if x else 'could not sell: ' + '; '.join(ex.notes[-1:])}")
        ok = ok and x is not None
    await ex.drain()                                                        # its rent reclaim
    sol0, held0 = await _balances(ex)                                       # the cost line covers this test only

    s = await _snap(ex, mint)
    t0 = time.time()
    r = await ex.aenter(s, SizeDecision(True, usd=usd, pct=0, reason="self-test"), "self-test", 15, 10)
    if not r.ok:
        print(f"\nbuy      refused: {r.reason}")
        return False
    p = r.position
    sig = p.signatures[-1] if p.signatures else ""
    print(f"\nbuy      ${p.cost_open:.2f} -> {p.qty:g} {p.sym} at ${p.entry_price:.4f} (Jupiter price ${s.price:.4f}, "
          f"slip {r.slip_pct:+.2f}%) · {time.time() - t0:.1f}s")
    if real:
        print(f"         https://solscan.io/tx/{sig}")
        if await _arrived(ex, mint, held0.get(mint, 0) + p.raw_qty, wait_s) < held0.get(mint, 0) + p.raw_qty:
            print("         the RPC doesn't show the tokens yet; trying the sell anyway")
    else:
        print("         dry run: quoted, the sell-back checked and the signed swap simulated against this wallet; "
              "nothing sent")

    t0 = time.time()
    x = await ex.aclose(p, await _snap(ex, mint), "self-test")
    if x is None:
        print(f"\nsell     FAILED: {'; '.join(ex.notes[-2:])}\n         the {p.sym} stays in the wallet and in "
              f"{ex.state_path}; run this again to sell it")
        return False
    print(f"sell     {x.position.qty:g} {p.sym} -> ${x.usd_out:.2f} · {time.time() - t0:.1f}s")
    if real:
        print(f"         https://solscan.io/tx/{x.position.signatures[-1] if x.position.signatures else ''}")
        await ex.drain()                                                    # the rent reclaim
        sol1, held1 = await _balances(ex)
        d_base = (held1.get(ex.base_mint, 0) - held0.get(ex.base_mint, 0)) / 10 ** ex.base_dec
        d_sol = (sol1 - sol0) / LAMPORTS
        left = held1.get(mint, 0) - held0.get(mint, 0)
        cost = -(d_base * (sol_usd if ex.base_sym == "SOL" else 1) + d_sol * sol_usd)
        print(f"\ncost     ${cost:.3f}  ({d_base:+.4f} {ex.base_sym}, {d_sol:+.6f} SOL after the token account's "
              f"rent came back)")
        if left > 0:
            print(f"         note: {left} units of {p.sym} still in the wallet")
            ok = False
        if ex.notes:
            print("         " + "; ".join(ex.notes[-3:]))
    else:
        print(f"         (quote; round trip would lose ${p.cost_open - x.usd_out:.3f} before network fees)")
    print("\nall good: this wallet can buy, sell and clean up." if ok else "\nsomething needs a look (above).")
    return ok


def add_parser(sub) -> None:
    t = sub.add_parser("selftest", help="a $3 round trip through the real buy/sell code (dry run unless --real)")
    t.add_argument("--real", action="store_true", help="really buy and sell (asks you to type TRADE + last 4)")
    t.add_argument("--usd", type=float, default=3.0, help="size of the test buy (default 3, the minimum ticket)")
    t.add_argument("--config", help="TOML config (default config/live.toml)")
    t.add_argument("--path", help="keystore file (default from [live] keystore)")
