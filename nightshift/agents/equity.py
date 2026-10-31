"""Agent 6: EQUITY. Balance + curve, updated on every close."""
from __future__ import annotations

import math


class Equity:
    name = "equity"

    def __init__(self, start: float):
        self.start = start
        self.closed = start          # realised equity (what the header "balance" shows)
        self.wins = 0
        self.losses = 0
        self.fees = 0.0
        self.slip_cost = 0.0
        self.gross_win = 0.0
        self.gross_loss = 0.0
        self.peak = start
        self.max_dd_pct = 0.0
        self.curve: list[tuple[float, float]] = []
        self.pnls: list[float] = []
        self.earlier: list[float] = []   # the last trades before a restart: the pause rules read them, this session's stats don't

    @property
    def trades(self) -> int:
        return self.wins + self.losses

    def on_close(self, t: float, pnl: float, fees: float, slip_cost: float) -> None:
        """A whole trade closed in one fill."""
        self.realize(t, pnl, fees, slip_cost)
        self.count_trade(pnl)

    def realize(self, t: float, pnl: float, fees: float, slip_cost: float) -> None:
        """Book cash from any fill that closes some or all of a position."""
        self.closed += pnl
        self.fees += fees
        self.slip_cost += slip_cost
        self.peak = max(self.peak, self.closed)
        dd = (1 - self.closed / self.peak) * 100 if self.peak > 0 else 0.0
        self.max_dd_pct = max(self.max_dd_pct, dd)
        self.curve.append((t, self.closed))

    def count_trade(self, pnl: float) -> None:
        """Once per round trip, with the trade's total P&L (partials included)."""
        self.pnls.append(pnl)
        if pnl > 0:
            self.wins += 1
            self.gross_win += pnl
        else:
            self.losses += 1
            self.gross_loss += -pnl

    @property
    def recent(self) -> list[float]:
        """Closed trades, oldest first, as far back as the pause rules look."""
        return self.earlier + self.pnls

    @property
    def loss_streak(self) -> int:
        n = 0
        for x in reversed(self.recent):
            if x > 0:
                break
            n += 1
        return n

    def stats(self) -> dict:
        n = self.trades
        pf = self.gross_win / self.gross_loss if self.gross_loss > 0 else (math.inf if self.gross_win > 0 else 0.0)
        return {
            "start": round(self.start, 2),
            "end": round(self.closed, 2),
            "return_pct": round((self.closed / self.start - 1) * 100, 2),
            "trades": n,
            "wins": self.wins,
            "losses": self.losses,
            "win_rate": round(self.wins / n * 100, 1) if n else 0.0,
            "expectancy_usd": round(sum(self.pnls) / n, 4) if n else 0.0,
            "profit_factor": round(pf, 2) if math.isfinite(pf) else None,
            "max_drawdown_pct": round(self.max_dd_pct, 2),
            "fees_usd": round(self.fees, 2),
            "slippage_usd": round(self.slip_cost, 2),
        }
