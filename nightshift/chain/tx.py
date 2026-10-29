"""Transaction helpers shared by sends and by the live executor (which only closes its own empty accounts)."""
from __future__ import annotations

import base64

from solders.compute_budget import set_compute_unit_limit, set_compute_unit_price
from solders.hash import Hash
from solders.message import MessageV0
from solders.pubkey import Pubkey
from solders.signature import Signature
from solders.transaction import VersionedTransaction

from . import spl
from .rpc import Rpc

PRIORITY_MICROLAMPORTS = 100_000      # per compute unit; x 60k CU = 0.000006 SOL


def compile_tx(payer: Pubkey, instructions: list, blockhash: str, keypair=None) -> VersionedTransaction:
    msg = MessageV0.try_compile(payer, instructions, [], Hash.from_string(blockhash))
    if keypair is None:
        return VersionedTransaction.populate(msg, [Signature.default()])
    return VersionedTransaction(msg, [keypair])


def b64(tx: VersionedTransaction) -> str:
    return base64.b64encode(bytes(tx)).decode()


async def close_empty_account(rpc: Rpc, keypair, account: str, program: str) -> str:
    """Close a zero-balance token account and get its rent back (used after a position is fully sold).

    The rent always goes back to the same wallet: destination and owner are both `keypair`.
    """
    me = keypair.pubkey()
    ixs = [set_compute_unit_limit(20_000), set_compute_unit_price(PRIORITY_MICROLAMPORTS),
           spl.close_account(account, me, me, program)]
    blockhash, last_valid = await rpc.latest_blockhash()
    sig = await rpc.send(b64(compile_tx(me, ixs, blockhash, keypair)))
    await rpc.confirm(sig, last_valid)
    return sig
