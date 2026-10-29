"""Constant-product (x*y=k) fill model.

Most Solana memecoin pools (Raydium AMM/CPMM, PumpSwap) are constant-product, so the
price impact of a trade is set by how big it is relative to the pool's reserves.
liquidity_usd from DexScreener/GeckoTerminal counts both sides, so the quote reserve is ~half.

  buy  $x into quote reserve Q:   avg price = P0 * (1 + x/Q)        impact = x/Q
  sell value $v (at P0), base B:  avg price = P0 / (1 + v/Q)        impact = (v/Q)/(1 + v/Q)
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Fill:
    qty: float          # tokens bought or sold
    usd: float          # cash spent (buy, incl. fees) or received (sell, after fees)
    avg_price: float
    slip_pct: float     # price impact vs pool mid
    fee_usd: float      # dex fee + network fee


def quote_reserve(liquidity_usd: float) -> float:
    return max(liquidity_usd, 1.0) / 2.0


def buy(usd: float, mid: float, liquidity_usd: float, dex_fee_pct: float, network_fee_usd: float) -> Fill:
    q = quote_reserve(liquidity_usd)
    dex_fee = usd * dex_fee_pct / 100.0
    x = max(usd - dex_fee - network_fee_usd, 0.0)
    avg = mid * (1.0 + x / q)
    qty = x / avg if avg > 0 else 0.0
    return Fill(qty=qty, usd=usd, avg_price=avg, slip_pct=x / q * 100.0, fee_usd=dex_fee + network_fee_usd)


def sell(qty: float, mid: float, liquidity_usd: float, dex_fee_pct: float, network_fee_usd: float) -> Fill:
    q = quote_reserve(liquidity_usd)
    v = qty * mid
    ratio = v / q
    avg = mid / (1.0 + ratio)
    gross = qty * avg
    dex_fee = gross * dex_fee_pct / 100.0
    net = max(gross - dex_fee - network_fee_usd, 0.0)
    return Fill(qty=qty, usd=net, avg_price=avg, slip_pct=ratio / (1.0 + ratio) * 100.0,
                fee_usd=dex_fee + min(network_fee_usd, gross))


def max_buy_for_impact(liquidity_usd: float, impact_pct: float) -> float:
    """Largest buy (USD) whose price impact stays at or below impact_pct."""
    return quote_reserve(liquidity_usd) * impact_pct / 100.0
