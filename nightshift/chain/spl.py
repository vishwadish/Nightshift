"""SPL token constants and the three instructions we build ourselves.

  create associated token account (idempotent)   ATA program, data [1]
  TransferChecked                                 token program, data [12] + u64 amount + u8 decimals
  CloseAccount (reclaims ~0.002 SOL rent)         token program, data [9]

Works for both the classic Token program and Token-2022 (pump.fun mints use Token-2022).
"""
from __future__ import annotations

import struct

from solders.instruction import AccountMeta, Instruction
from solders.pubkey import Pubkey

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
ATA_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"
SYSTEM_PROGRAM = "11111111111111111111111111111111"

SOL_MINT = "So11111111111111111111111111111111111111112"
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
KNOWN = {"SOL": (SOL_MINT, 9), "USDC": (USDC_MINT, 6), "USDT": (USDT_MINT, 6)}


def pk(x) -> Pubkey:
    return x if isinstance(x, Pubkey) else Pubkey.from_string(str(x))


def ata(owner, mint, program: str = TOKEN_PROGRAM) -> Pubkey:
    return Pubkey.find_program_address([bytes(pk(owner)), bytes(pk(program)), bytes(pk(mint))], pk(ATA_PROGRAM))[0]


def create_ata_idempotent(payer, owner, mint, program: str = TOKEN_PROGRAM) -> Instruction:
    return Instruction(pk(ATA_PROGRAM), bytes([1]), [
        AccountMeta(pk(payer), True, True),
        AccountMeta(ata(owner, mint, program), False, True),
        AccountMeta(pk(owner), False, False),
        AccountMeta(pk(mint), False, False),
        AccountMeta(pk(SYSTEM_PROGRAM), False, False),
        AccountMeta(pk(program), False, False),
    ])


def transfer_checked(source, mint, dest, owner, amount: int, decimals: int, program: str = TOKEN_PROGRAM) -> Instruction:
    return Instruction(pk(program), bytes([12]) + struct.pack("<QB", amount, decimals), [
        AccountMeta(pk(source), False, True),
        AccountMeta(pk(mint), False, False),
        AccountMeta(pk(dest), False, True),
        AccountMeta(pk(owner), True, False),
    ])


def close_account(account, dest, owner, program: str = TOKEN_PROGRAM) -> Instruction:
    return Instruction(pk(program), bytes([9]), [
        AccountMeta(pk(account), False, True),
        AccountMeta(pk(dest), False, True),
        AccountMeta(pk(owner), True, False),
    ])
