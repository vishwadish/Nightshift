"""Loss limits that outlive a restart (the 29 Oct audit: the session kill switch reset at every restart, so each one
handed out a fresh -12%).

One small JSON file per wallet (real / dry run: state/risk-<mode>-<address>.json) or per paper lane (its state folder):
  day_start   marked equity when this local day began: risk.daily_loss_pct is measured from it, and a restart the
              same day keeps it, so the day's loss budget can't be refilled by restarting
  loss_day    the day the daily loss limit tripped (loss_why: what it said): no new entries until tomorrow, even if the
              open positions recover
  high_water  the highest marked equity seen: below risk.max_drawdown_pct under it the account is locked until you
              reset it by hand (python -m nightshift risk --reset); a new day doesn't unlock it
  traded      tokens bought today: risk.one_trade_per_token_day refuses a second trade in any of them
  day_pnl     what today's fills have banked: at risk.daily_profit_stop_pct of day_start, no new entries until tomorrow.
              Closed profit only, so an open gain can't trip it and a restart can't lose it. A ceiling, never a target
Marked equity is closed equity plus what the open positions would fetch if sold now (the engine's estimate, less
risk.mark_haircut_pct), not their cost: open losses count. If the record can't be read or saved, no new entries
(it fails closed: losing the record must never hand out a fresh budget).
"""
from __future__ import annotations

import json
import time
from pathlib import Path


class AccountRisk:
    def __init__(self, path: Path, daily_loss_pct: float = 0.0, max_drawdown_pct: float = 0.0, profit_stop_pct: float = 0.0):
        self.path = Path(path)
        self.daily_loss_pct, self.max_drawdown_pct, self.profit_stop_pct = daily_loss_pct, max_drawdown_pct, profit_stop_pct
        self.state: dict = {}
        self.broken: str | None = None    # can't read or write the record: no new entries (never fail open)
        if self.path.exists():
            try:
                self.state = json.loads(self.path.read_text())
                if not isinstance(self.state, dict):
                    raise ValueError("not a JSON object")
            except (OSError, ValueError) as e:
                self.state = {}
                self.broken = f"the risk record {self.path.name} can't be read ({type(e).__name__}); fix or remove it"
        self._saved = 0.0

    @staticmethod
    def _today(t: float) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(t))

    def _roll(self, equity: float, t: float) -> None:
        if self.state.get("day") != self._today(t):
            self.state.update(day=self._today(t), day_start=round(equity, 4), traded={})
        self.state.setdefault("account_start", round(equity, 4))
        self.state.setdefault("high_water", round(equity, 4))

    def update(self, equity: float, t: float) -> str | None:
        """Record marked equity; the reason new entries must stop, or None."""
        if self.broken:
            return f"no new entries: {self.broken}"
        self._roll(equity, t)
        s = self.state
        s["last"] = round(equity, 4)
        if equity > s["high_water"]:
            s["high_water"] = round(equity, 4)
        why = s.get("locked")
        if not why and self.max_drawdown_pct and equity < s["high_water"] * (1 - self.max_drawdown_pct / 100):
            why = s["locked"] = (f"account drawdown limit: equity ${equity:.2f} is more than {self.max_drawdown_pct:g}% under "
                                 f"its high of ${s['high_water']:.2f}; locked until reset by hand "
                                 f"(python -m nightshift risk --reset)")
            self.save(force=True)
        if (not why and self.daily_loss_pct and s.get("loss_day") != s["day"]
                and equity < s["day_start"] * (1 - self.daily_loss_pct / 100)):
            s["loss_day"] = s["day"]
            s["loss_why"] = (f"daily loss limit: equity ${equity:.2f} fell more than {self.daily_loss_pct:g}% under today's "
                             f"start of ${s['day_start']:.2f}; no new entries until tomorrow")
            self.save(force=True)
        if not why and self.daily_loss_pct and s.get("loss_day") == s["day"]:
            why = s.get("loss_why") or "daily loss limit: no new entries until tomorrow"
        self._latch_ceiling()
        if not why and self.profit_stop_pct and s.get("ceiling_day") == s["day"]:
            why = (f"daily profit ceiling: closed profit today reached {self.profit_stop_pct:g}% of today's start of "
                   f"${s['day_start']:.2f}; no new entries until tomorrow")
        self.save()
        return why

    def book(self, pnl: float, t: float) -> None:
        """One fill's realized profit, for the daily profit ceiling."""
        if not self.profit_stop_pct or self.broken:
            return
        if self.state.get("pnl_day") != self._today(t):
            self.state.update(pnl_day=self._today(t), day_pnl=0.0)
        self.state["day_pnl"] = round(self.state["day_pnl"] + pnl, 4)
        self._latch_ceiling()
        self.save(force=True)

    def _latch_ceiling(self) -> None:
        """Once today reaches the ceiling it holds until tomorrow: a later loss on an open position doesn't reopen buying."""
        s = self.state
        if (self.profit_stop_pct and s.get("pnl_day") == s.get("day") and s.get("ceiling_day") != s.get("day")
                and "day_start" in s and s.get("day_pnl", 0.0) >= s["day_start"] * self.profit_stop_pct / 100):
            s["ceiling_day"] = s["day"]
            self.save(force=True)

    def traded_today(self, mint: str, t: float) -> bool:
        if self.broken:                    # we can't tell: treat every token as already traded
            return True
        return self.state.get("day") == self._today(t) and mint in self.state.get("traded", {})

    def mark_traded(self, mint: str, t: float) -> None:
        if self.state.get("day") != self._today(t):
            self.state.update(day=self._today(t), traded={})
        self.state.setdefault("traded", {})[mint] = time.strftime("%H:%M:%S", time.localtime(t))
        self.save(force=True)

    def save(self, force: bool = False) -> None:
        if not force and time.time() - self._saved < 60:
            return
        self._saved = time.time()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state, indent=1))
            tmp.replace(self.path)
        except OSError as e:
            self.broken = f"the risk record {self.path.name} can't be saved ({e.strerror or type(e).__name__})"

    def reset_lock(self, equity: float | None = None) -> None:
        """By hand only: unlock the drawdown limit, and start the high-water mark again from here."""
        self.state.pop("locked", None)
        if equity is not None:
            self.state["high_water"] = round(equity, 4)
        self.save(force=True)

    def new_life(self, balance: float, t: float) -> None:
        """A reset_on_halt lane starting its next life (paper research only): every limit measures from the fresh
        bankroll. `traded` stays: a respawn doesn't earn a second trade in today's tokens."""
        for key in ("locked", "loss_day", "loss_why"):
            self.state.pop(key, None)
        self.state.update(day=self._today(t), day_start=round(balance, 4), high_water=round(balance, 4), last=round(balance, 4))
        self.save(force=True)
