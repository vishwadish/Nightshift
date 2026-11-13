"""Agent 4: EXECUTOR. Opens and closes positions, tracks slippage.

PaperExecutor fills against a constant-product model of the real pool (see amm.py),
charging DEX fee + network fee on both legs. Exits, in priority order:
liquidity pulled > stop > take-profit > scale-out (tp1) > trailing stop > volume fade >
flat time stop > time stop.

Stops can be volatility-adaptive (stop_mode = "vol"): the stop sits stop_vol_mult realised
sigmas below entry, clamped to [stop_min_pct, stop_max_pct], and the sizer sizes off that
distance, so a jumpier token gets a wider stop and a smaller ticket for the same risk.

LiveExecutor (live_executor.py) reuses every exit rule here and only replaces the fills.
"""
from __future__ import annotations

from dataclasses import dataclass

from .. import amm
from ..config import ExecCfg
from ..models import Position, SizeDecision, Snapshot

LADDER = "ladder:"                     # reason prefix of a ladder step's partial sale


def next_step(c: ExecCfg, p: Position) -> tuple[float, float] | None:
    """(gain %, share of what's held) of the position's next ladder step, if any."""
    if c.ladder and p.steps < len(c.ladder):
        gain, share = c.ladder[p.steps]
        return float(gain), float(share)
    return None


def dex_fee(c: ExecCfg, liquidity_usd: float) -> float:
    """Paper pool fee per leg, %: by pool size when dex_fee_tiers is set."""
    fee = c.dex_fee_pct
    for min_liq, pct in sorted(c.dex_fee_tiers or []):
        if liquidity_usd >= min_liq:
            fee = pct
    return fee


def stop_distance(c: ExecCfg, vol_pct: float | None) -> float:
    if c.stop_mode == "vol" and vol_pct:
        return min(max(c.stop_vol_mult * vol_pct, c.stop_min_pct), c.stop_max_pct)
    return c.stop_pct


def trail_distance(c: ExecCfg, vol_pct: float | None) -> float:
    if c.trail_vol_mult and vol_pct:
        return min(max(c.trail_vol_mult * vol_pct, c.trail_pct), c.stop_max_pct)
    return c.trail_pct


@dataclass
class EntryResult:
    ok: bool
    position: Position | None = None
    slip_pct: float = 0.0
    fee_usd: float = 0.0
    reason: str = ""


@dataclass
class ExitResult:
    position: Position
    t: float
    price: float          # average fill price
    mid: float
    usd_out: float
    pnl_usd: float        # whole trade (partials included) on a final exit; this slice's on a partial
    pnl_pct: float        # on cost
    slip_pct: float
    fee_usd: float
    reason: str
    partial: bool = False
    realized_now: float = 0.0   # cash P&L booked by this fill alone
    fraction: float = 1.0
    signature: str = ""
    qty: float = 0.0            # tokens sold by this fill


class PaperExecutor:
    name = "executor"
    live = False

    def __init__(self, cfg: ExecCfg):
        self.cfg = cfg
        self.books: dict[str, ExecCfg] = {}    # playbook name -> its exit rules (one wallet, rules per token)
        self.positions: dict[int, Position] = {}
        self._next_id = 1

    def cfg_for(self, p: Position) -> ExecCfg:
        return self.books.get(p.playbook, self.cfg)

    # ---- entries -------------------------------------------------------------
    def enter(self, s: Snapshot, size: SizeDecision, reason: str,
              stop_pct: float | None = None, trail_pct: float | None = None, playbook: str = "") -> EntryResult:
        c = self.books.get(playbook, self.cfg)
        fee = (dex_fee(c, s.liquidity_usd) if s.pool_fee_pct is None else s.pool_fee_pct) + (s.buy_tax_pct or 0.0)
        fill = amm.buy(size.usd, s.price, s.liquidity_usd, fee, c.network_fee_usd)
        if fill.slip_pct > c.slippage_cap_pct:
            return EntryResult(False, reason=f"slippage {fill.slip_pct:.2f}% > cap {c.slippage_cap_pct:g}%")
        if fill.qty <= 0:
            return EntryResult(False, reason="ticket too small after fees")
        pos = self.open_position(s, size, reason, fill.avg_price, fill.qty, size.usd, fill.fee_usd, fill.slip_pct,
                                 stop_pct, trail_pct, playbook)
        return EntryResult(True, pos, fill.slip_pct, fill.fee_usd)

    def open_position(self, s: Snapshot, size: SizeDecision, reason: str, avg_price: float, qty: float,
                      cost_usd: float, fee_usd: float, slip_pct: float,
                      stop_pct: float | None = None, trail_pct: float | None = None, playbook: str = "") -> Position:
        c = self.books.get(playbook, self.cfg)
        stop_pct = stop_pct or c.stop_pct
        pos = Position(
            id=self._next_id, sym=s.sym, mint=s.mint, t_open=s.t,
            entry_price=avg_price, entry_mid=s.price, qty=qty, cost_usd=cost_usd,
            size_pct=size.pct, stop_price=avg_price * (1 - stop_pct / 100.0),
            tp_price=avg_price * (1 + (c.take_profit_pct or stop_pct * c.take_profit_r) / 100.0),
            entry_vol_5m=s.vol_5m, entry_liq=s.liquidity_usd, entry_reason=reason,
            high=s.price, last_price=s.price, entry_fee=fee_usd, entry_slip_pct=slip_pct,
            stop_pct=stop_pct, trail_pct=trail_pct or c.trail_pct, fees_paid=fee_usd, playbook=playbook,
            supply=s.mcap / s.price if s.mcap and s.price > 0 else 0.0,
            pool_fee_pct=s.pool_fee_pct, sell_tax_pct=s.sell_tax_pct or 0.0,
        )
        self._next_id += 1
        self.positions[pos.id] = pos
        return pos

    # ---- exits ---------------------------------------------------------------
    def _liquidity_pulled(self, p: Position, s: Snapshot) -> tuple[str, float] | None:
        """Liquidity under the pull threshold on two polls in a row. One poll can be a bad value or a feed hiccup;
        a real pull doesn't come back 15 seconds later."""
        c = self.cfg_for(p)
        if s.liquidity_usd < p.entry_liq * (1 - c.liquidity_pull_exit_pct / 100.0):
            p.liq_low_polls += 1
            if p.liq_low_polls >= 2:
                return f"liquidity pulled ({(1 - s.liquidity_usd / p.entry_liq):.0%} gone)", 1.0
            return None
        p.liq_low_polls = 0
        return None

    def _exit_reason(self, p: Position, s: Snapshot) -> tuple[str, float] | None:
        c = self.cfg_for(p)
        held_min = (s.t - p.t_open) / 60.0
        r = p.stop_pct or c.stop_pct
        pulled = self._liquidity_pulled(p, s)
        if pulled:
            return pulled
        if s.price <= p.stop_price:
            return ("breakeven stop hit" if p.scaled else f"stop {r:.3g}% hit"), 1.0
        if s.price >= p.tp_price:
            return (f"take-profit +{c.take_profit_pct:g}%" if c.take_profit_pct else f"take-profit {c.take_profit_r:g}R"), 1.0
        step = next_step(c, p)
        if step and s.price >= p.entry_price * (1 + step[0] / 100.0):
            return f"{LADDER} {step[1]:.0%} at +{step[0]:g}%", step[1]
        if c.tp1_r > 0 and not p.scaled and s.price >= p.entry_price * (1 + c.tp1_r * r / 100.0):
            return f"scale out {c.tp1_fraction:.0%} at {c.tp1_r:g}R", c.tp1_fraction
        if p.trailing and s.price <= p.high * (1 - p.trail_pct / 100.0):
            return "trailing stop hit", 1.0
        if held_min >= c.min_hold_min and p.entry_vol_5m > 0 and s.vol_5m < p.entry_vol_5m * c.volume_fade_exit:
            return f"volume faded {(1 - s.vol_5m / p.entry_vol_5m):.0%}", 1.0
        if c.flat_time_stop_min and held_min >= c.flat_time_stop_min and not p.scaled \
                and p.mark_pnl_pct(s.price) < c.flat_min_r * r:
            return f"no follow-through in {c.flat_time_stop_min:g}m", 1.0
        if held_min >= c.time_stop_min:
            return f"time stop {c.time_stop_min:g}m", 1.0
        return None

    @staticmethod
    def vanished(p: Position, t: float) -> Snapshot:
        """Pair dropped out of the feed: assume liquidity was pulled."""
        return Snapshot(p.sym, p.mint, "", t, p.last_price * 0.05, p.entry_liq * 0.02, 0, 0, 0, 0, 0)

    def check_exits(self, snaps: dict[str, Snapshot], t: float,
                    skip: set[int] = frozenset()) -> list[tuple[Position, str, float]]:
        """Update marks and return (position, reason, fraction to sell) for each position to close."""
        out: list[tuple[Position, str, float]] = []
        for p in list(self.positions.values()):
            if p.id in skip:               # no fresh data this tick: no decision, and keep the last mark
                continue
            c = self.cfg_for(p)
            s = snaps.get(p.mint)
            if s is None:
                # gone from healthy polls past the grace: the only question is "pulled?", asked twice. The made-up
                # 5% price must not move the marks or trip the stop (12 Nov: it did, and the exit booked 5% of 5%)
                decision = self._liquidity_pulled(p, self.vanished(p, t))
            else:
                p.last_price = s.price
                p.high = max(p.high, s.price)
                r = p.stop_pct or c.stop_pct
                if not p.trailing and p.high >= p.entry_price * (1 + r * c.trail_after_r / 100.0):
                    p.trailing = True
                decision = self._exit_reason(p, s)
            if decision:
                out.append((p, *decision))
        return out

    def manage(self, snaps: dict[str, Snapshot], t: float) -> tuple[list[ExitResult], list[Position]]:
        """Zero-latency variant: decide and fill exits on the same snapshot."""
        exits = [self.close(p, snaps.get(p.mint) or self.vanished(p, t), reason, frac)
                 for p, reason, frac in self.check_exits(snaps, t)]
        return exits, list(self.positions.values())

    def close(self, p: Position, s: Snapshot, reason: str, fraction: float = 1.0) -> ExitResult:
        c = self.cfg_for(p)
        fee = (dex_fee(c, s.liquidity_usd) if p.pool_fee_pct is None else p.pool_fee_pct) + p.sell_tax_pct
        fill = amm.sell(p.qty * fraction if fraction < 1 else p.qty, s.price, s.liquidity_usd, fee, c.network_fee_usd)
        return self.book_exit(p, s, reason, fraction, fill.qty, fill.usd, fill.avg_price, fill.slip_pct, fill.fee_usd)

    def book_exit(self, p: Position, s: Snapshot, reason: str, fraction: float, qty_sold: float, usd_out: float,
                  avg_price: float, slip_pct: float, fee_usd: float, signature: str = "") -> ExitResult:
        """Account for a sell of qty_sold tokens that returned usd_out (after fees)."""
        partial = fraction < 1 and qty_sold < p.qty
        share = qty_sold / p.qty if p.qty > 0 else 1.0
        cost_part = p.cost_open * (share if partial else 1.0)
        realized = usd_out - cost_part
        p.fees_paid += fee_usd
        if signature:
            p.signatures.append(signature)
        if partial:
            p.qty -= qty_sold
            p.cost_open -= cost_part
            p.realized_usd += realized
            p.scaled = True
            if reason.startswith(LADDER):
                p.steps += 1
            p.stop_price = max(p.stop_price, p.entry_price * (1 + self.cfg_for(p).be_buffer_pct / 100.0))
            return ExitResult(p, s.t, avg_price, s.price, usd_out, realized, realized / cost_part * 100.0,
                              slip_pct, fee_usd, reason, partial=True, realized_now=realized,
                              fraction=fraction, signature=signature, qty=qty_sold)
        del self.positions[p.id]
        total = p.realized_usd + realized
        return ExitResult(p, s.t, avg_price, s.price, usd_out, total, total / p.cost_usd * 100.0,
                          slip_pct, fee_usd, reason, realized_now=realized, signature=signature, qty=qty_sold)

    def close_all(self, snaps: dict[str, Snapshot], t: float, reason: str) -> list[ExitResult]:
        out = []
        for p in list(self.positions.values()):
            out.append(self.close(p, self._last_known(p, snaps, t), reason))
        return out

    @staticmethod
    def _last_known(p: Position, snaps: dict[str, Snapshot], t: float) -> Snapshot:
        return snaps.get(p.mint) or Snapshot(p.sym, p.mint, "last-known", t, p.last_price, p.entry_liq, 0, 0, 0, 0, 0)

    # ---- async interface used by the engine (live fills are network calls) ---
    async def aenter(self, s, size, reason, stop_pct=None, trail_pct=None, playbook="") -> EntryResult:
        return self.enter(s, size, reason, stop_pct, trail_pct, playbook)

    async def aclose(self, p, s, reason, fraction=1.0) -> ExitResult | None:
        return self.close(p, s, reason, fraction)

    async def aclose_all(self, snaps, t, reason) -> list[ExitResult]:
        return self.close_all(snaps, t, reason)
