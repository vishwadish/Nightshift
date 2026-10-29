"""Agent 3: SIZER. Sizes from account equity, never a fixed ticket.

Default ("risk") mode: lose at most risk_per_trade_pct of equity if the stop is hit,
then cap by max_position_pct and by pool depth so our own buy can't move the price much.
"conviction" mode reproduces the original's 24-44% of equity per trade.
"""
from __future__ import annotations

from ..amm import max_buy_for_impact
from ..config import SizerCfg
from ..models import Flag, SizeDecision


class Sizer:
    name = "sizer"

    def __init__(self, cfg: SizerCfg, stop_pct: float):
        self.cfg = cfg
        self.stop_pct = stop_pct

    def size(self, equity: float, free_cash: float, flag: Flag, stop_pct: float | None = None) -> SizeDecision:
        """stop_pct: this trade's stop distance (volatility-adaptive stops); defaults to the configured one."""
        c = self.cfg
        stop = stop_pct or self.stop_pct
        if c.mode == "risk":
            pct = c.risk_per_trade_pct / stop * 100.0
            why = f"risk {c.risk_per_trade_pct:g}% ÷ stop {stop:.3g}%"
            if pct > c.max_position_pct:
                pct, why = c.max_position_pct, f"{why} → capped {c.max_position_pct:g}%"
        elif c.mode == "fixed_pct":
            pct, why = c.fixed_pct, f"fixed {c.fixed_pct:g}% of equity"
        elif c.mode == "conviction":
            pct = c.conviction_min_pct + (c.conviction_max_pct - c.conviction_min_pct) * flag.score
            why = f"conviction {flag.score:.2f}"
        else:
            raise ValueError(f"unknown sizer mode {c.mode}")

        usd = equity * pct / 100.0
        pool_cap = max_buy_for_impact(flag.snap.liquidity_usd, c.max_pool_impact_pct)
        if usd > pool_cap:
            usd = pool_cap
            why = f"pool cap: {c.max_pool_impact_pct:g}% impact on ${flag.snap.liquidity_usd / 1000:.0f}k liquidity"
        if usd > free_cash:
            usd = free_cash
            why = "limited by free cash"
        if usd < c.min_ticket_usd:
            return SizeDecision(False, reason=f"ticket ${usd:.2f} below ${c.min_ticket_usd:g} minimum")
        return SizeDecision(True, usd=usd, pct=usd / equity * 100.0, reason=why)
