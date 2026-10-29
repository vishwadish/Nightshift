"""Send SOL or SPL tokens. Manual, from the `wallet send` command only: the trading loop never imports this.

Every send is built, simulated, shown to you, and only then signed with a fresh blockhash and sent.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from solders.compute_budget import set_compute_unit_limit, set_compute_unit_price
from solders.pubkey import Pubkey
from solders.system_program import TransferParams, transfer

from . import spl
from .rpc import LAMPORTS, Rpc
from .tx import PRIORITY_MICROLAMPORTS, b64, compile_tx

CU_LIMIT = 60_000
BASE_FEE = 5_000                      # lamports per signature
RENT_EXEMPT_MIN = 890_880             # a brand-new wallet must receive at least this much SOL
ATA_RENT = 2_039_280                  # creating the recipient's token account (paid by you)


class SendError(Exception):
    pass


@dataclass
class SendPlan:
    token: str                        # "SOL" or a mint
    symbol: str
    to: str
    raw: int
    decimals: int
    ui: float
    fee_lamports: int
    creates_account: bool = False
    warnings: list[str] = field(default_factory=list)
    instructions: list = field(default_factory=list)
    sim: str = ""

    def summary(self) -> str:
        lines = [f"  send     {self.ui:,.{min(self.decimals, 9)}f} {self.symbol}".rstrip("0").rstrip("."),
                 f"  to       {self.to}",
                 f"  fee      ~{self.fee_lamports / LAMPORTS:.6f} SOL"
                 + (f" + {ATA_RENT / LAMPORTS:.5f} SOL to open their {self.symbol} account" if self.creates_account else "")]
        lines += [f"  warning  {w}" for w in self.warnings]
        if self.sim:
            lines.append(f"  check    {self.sim}")
        return "\n".join(lines)


def validate_recipient(to: str, sender: str) -> tuple[Pubkey, list[str]]:
    try:
        dest = Pubkey.from_string(to.strip())
    except Exception:
        raise SendError(f"{to!r} is not a valid Solana address") from None
    if str(dest) == sender:
        raise SendError("that's this wallet's own address")
    if str(dest) in (spl.SOL_MINT, spl.USDC_MINT, spl.USDT_MINT, spl.SYSTEM_PROGRAM, spl.TOKEN_PROGRAM,
                     spl.TOKEN_2022_PROGRAM, spl.ATA_PROGRAM):
        raise SendError("that's a token mint / program address, not a wallet. Funds sent there are lost")
    warnings = []
    if not dest.is_on_curve():
        warnings.append("recipient is a program-derived address (not a normal wallet). "
                        "Only continue if you are sure the receiving app expects this")
    return dest, warnings


def _to_raw(amount: str, decimals: int, available: int) -> int:
    if amount.lower() == "max":
        return available
    try:
        value = float(amount)
    except ValueError:
        raise SendError(f"amount {amount!r} is not a number") from None
    if value <= 0:
        raise SendError("amount must be positive")
    return int(round(value * 10 ** decimals))


async def plan(rpc: Rpc, sender: str, to: str, amount: str, token: str = "SOL") -> SendPlan:
    dest, warnings = validate_recipient(to, sender)
    me = Pubkey.from_string(sender)
    fee = BASE_FEE + PRIORITY_MICROLAMPORTS * CU_LIMIT // 1_000_000
    budget = [set_compute_unit_limit(CU_LIMIT), set_compute_unit_price(PRIORITY_MICROLAMPORTS)]
    sol = await rpc.balance(sender)

    if token.upper() == "SOL":
        raw = _to_raw(amount, 9, max(sol - fee, 0))
        if raw + fee > sol:
            raise SendError(f"not enough SOL: have {sol / LAMPORTS:.6f}, need {(raw + fee) / LAMPORTS:.6f} incl. fee")
        if raw < RENT_EXEMPT_MIN and not await rpc.account_exists(str(dest)):
            raise SendError(f"the recipient wallet is empty; the first deposit must be at least "
                            f"{RENT_EXEMPT_MIN / LAMPORTS:.6f} SOL")
        if sol - raw - fee < 10_000_000 and amount.lower() != "max":
            warnings.append(f"leaves {(sol - raw - fee) / LAMPORTS:.6f} SOL, not enough to pay for trades")
        ixs = budget + [transfer(TransferParams(from_pubkey=me, to_pubkey=dest, lamports=raw))]
        return SendPlan("SOL", "SOL", str(dest), raw, 9, raw / LAMPORTS, fee, warnings=warnings, instructions=ixs)

    mint = spl.KNOWN[token.upper()][0] if token.upper() in spl.KNOWN else token
    symbol = token.upper() if token.upper() in spl.KNOWN else mint[:4] + "…"
    holdings = [a for a in await rpc.token_accounts(sender) if a["mint"] == mint and a["raw"] > 0]
    if not holdings:
        raise SendError(f"this wallet holds no {symbol}")
    src = max(holdings, key=lambda a: a["raw"])
    raw = _to_raw(amount, src["decimals"], src["raw"])
    if raw > src["raw"]:
        raise SendError(f"not enough {symbol}: have {src['raw'] / 10 ** src['decimals']:,} ")
    program = src["program"]
    dest_ata = spl.ata(dest, mint, program)
    creates = not await rpc.account_exists(str(dest_ata))
    if sol < fee + (ATA_RENT if creates else 0):
        raise SendError("not enough SOL to pay the network fee" + (" and open their token account" if creates else ""))
    if program == spl.TOKEN_2022_PROGRAM:
        warnings.append("Token-2022 token: if it has a transfer fee, the recipient gets slightly less")
    ixs = budget + [spl.create_ata_idempotent(me, dest, mint, program),
                    spl.transfer_checked(src["account"], mint, dest_ata, me, raw, src["decimals"], program)]
    return SendPlan(mint, symbol, str(dest), raw, src["decimals"], raw / 10 ** src["decimals"],
                    fee + (ATA_RENT if creates else 0), creates, warnings, ixs)


async def simulate(rpc: Rpc, sender: str, p: SendPlan) -> SendPlan:
    blockhash, _ = await rpc.latest_blockhash()
    v = await rpc.simulate(b64(compile_tx(Pubkey.from_string(sender), p.instructions, blockhash)))
    if v.get("err"):
        raise SendError(f"simulation failed: {v['err']} {' | '.join((v.get('logs') or [])[-3:])[:400]}")
    p.sim = f"simulated ok ({v.get('unitsConsumed', '?')} compute units)"
    return p


async def execute(rpc: Rpc, keypair, p: SendPlan) -> str:
    """Sign with a fresh blockhash, send, wait for confirmation. Returns the signature."""
    blockhash, last_valid = await rpc.latest_blockhash()
    tx = compile_tx(keypair.pubkey(), p.instructions, blockhash, keypair)
    sig = await rpc.send(b64(tx))
    await rpc.confirm(sig, last_valid)
    return sig
