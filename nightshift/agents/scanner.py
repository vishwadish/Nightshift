"""Agent 1: SCANNER. Reads new pairs and volume spikes. Flags only, never trades."""
from __future__ import annotations

import math
from collections import defaultdict, deque

from ..config import ScannerCfg
from ..models import Flag, Snapshot


class Scanner:
    name = "scanner"

    def __init__(self, cfg: ScannerCfg):
        self.cfg = cfg
        self.history: dict[str, deque[tuple[float, float]]] = defaultdict(deque)  # mint -> (t, price)
        self.last_flagged: dict[str, float] = {}
        self.checked = 0

    def _horizon_s(self) -> float:
        c = self.cfg
        return max(c.breakout_lookback_min, c.dip_trend_min + 5 if c.enable_dip else 0,
                   c.trend_window_min + 5 if c.max_drop_pct else 0) * 60

    def observe(self, snaps: list[Snapshot]) -> None:
        horizon = self._horizon_s()
        for s in snaps:
            h = self.history[s.mint]
            h.append((s.t, s.price))
            while h and s.t - h[0][0] > horizon:
                h.popleft()

    def breadth(self, snaps: list[Snapshot], window_min: float) -> tuple[float, float, int]:
        """Market mood: (share of liquid tokens up over the window, their median % move, how many measured)."""
        moves = []
        for s in snaps:
            if s.liquidity_usd < self.cfg.min_liquidity_usd:
                continue
            h = self.history.get(s.mint)
            if not h or s.t - h[0][0] < window_min * 60 * 0.9:
                continue
            start = next((p for t, p in h if t >= s.t - window_min * 60), None)
            if start:
                moves.append((s.price / start - 1) * 100)
        if not moves:
            return 0.0, 0.0, 0
        moves.sort()
        return sum(m > 0 for m in moves) / len(moves), moves[len(moves) // 2], len(moves)

    def save(self) -> dict:
        return {m: [[round(t, 1), p] for t, p in h] for m, h in self.history.items() if h}

    def load(self, data: dict, now: float) -> int:
        """Restore price history saved by a previous session (live restarts start warm). Returns mints loaded."""
        horizon = self._horizon_s()
        n = 0
        for mint, pts in (data or {}).items():
            pts = [(float(t), float(p)) for t, p in pts if now - float(t) <= horizon and float(p) > 0]
            if pts:
                self.history[mint] = deque(pts)
                n += 1
        return n

    def forget(self, alive: set[str], now: float | None = None, keep_s: float = 300.0) -> None:
        """Drop history for pairs that left the feed. With `now`, only once they've been gone keep_s
        (live: one failed API batch shouldn't throw away the volatility we've measured)."""
        for mint in list(self.history):
            if mint in alive:
                continue
            h = self.history[mint]
            if now is None or not h or now - h[-1][0] > keep_s:
                del self.history[mint]

    def _breakout(self, s: Snapshot) -> bool:
        h = self.history.get(s.mint)
        if not h or len(h) < 4:
            return False
        if s.t - h[0][0] < self.cfg.breakout_min_history_min * 60:
            return False
        lookback = self.cfg.breakout_lookback_min * 60
        prior = [p for t, p in list(h)[:-2] if s.t - t <= lookback]  # exclude the last two samples (the move itself)
        return bool(prior) and s.price > max(prior)

    def change_pct(self, mint: str, now: float, minutes: float) -> float | None:
        """Price change from the latest sample at least `minutes` old to the newest one, in %."""
        h = self.history.get(mint)
        if not h:
            return None
        past = None
        for t, p in h:
            if now - t < minutes * 60:
                break
            past = p
        return (h[-1][1] / past - 1) * 100 if past else None

    def _dip(self, s: Snapshot) -> float | None:
        """Drop from the recent high (%) when it's a flush in a token that's down on the hour, else None."""
        c = self.cfg
        h = self.history.get(s.mint)
        if not h or len(h) < 4 or s.t - h[0][0] < c.dip_window_min * 60:
            return None
        recent = [p for t, p in list(h)[:-1] if s.t - t <= c.dip_window_min * 60]
        if not recent:
            return None
        drop = (1 - s.price / max(recent)) * 100
        trend = self.change_pct(s.mint, s.t, c.dip_trend_min)
        if drop < c.dip_min_pct or trend is None or trend > 0:
            return None
        if c.dip_min_buy_share and (s.txns_5m < c.min_txns_5m or s.buy_share < c.dip_min_buy_share):
            return None
        return drop

    def vol_pct(self, mint: str) -> float | None:
        """Realised volatility over the stop horizon, in %.

        Sum of squared log returns per second over the lookback (works with uneven live polling),
        scaled to vol_horizon_min. None until the window is at least half full.
        """
        c = self.cfg
        h = self.history.get(mint)
        if not h or len(h) < 9:
            return None
        cutoff = h[-1][0] - c.vol_window_min * 60
        pts = [(t, p) for t, p in h if t >= cutoff and p > 0]
        if len(pts) < 9 or pts[-1][0] - pts[0][0] < c.vol_window_min * 30:
            return None
        ss = sum(math.log(b / a) ** 2 for (_, a), (_, b) in zip(pts, pts[1:]))
        var_per_s = ss / (pts[-1][0] - pts[0][0])
        return (math.exp(math.sqrt(var_per_s * c.vol_horizon_min * 60)) - 1) * 100

    def flag(self, snaps: list[Snapshot], exclude: set[str]) -> list[Flag]:
        c = self.cfg
        flags: list[Flag] = []
        for s in snaps:
            if s.mint in exclude or s.liquidity_usd < c.min_liquidity_usd or s.age_min < c.min_age_min:
                continue
            last = self.last_flagged.get(s.mint)
            if last is not None and s.t - last < c.reflag_cooldown_min * 60:
                continue
            bs = s.buy_share if s.txns_5m >= c.min_txns_5m else None
            spike = s.vol_spike if s.age_min >= 15 else None
            kinds, parts, score = [], [], 0.0
            chip = ""

            run_up = self.change_pct(s.mint, s.t, c.run_up_window_min) if c.max_run_up_pct else None
            if spike is not None and spike >= c.min_vol_spike and (bs or 0) >= c.spike_min_buy_share \
                    and not (run_up is not None and run_up > c.max_run_up_pct):
                kinds.append("spike")
                parts.append(f"spike {spike:.1f}×")
                chip = f"spike {spike:.1f}×"
                score += min(spike / (c.min_vol_spike * 3), 1.0) * 0.5
            if c.enable_new_pair and s.age_min <= c.new_pair_max_age_min and bs is not None and bs >= c.min_buy_share:
                kinds.append("new_pair")
                parts.append(f"new pair {max(s.age_min, 1):.0f}m old · buys {bs:.0%} of flow")
                chip = chip or f"buys {bs:.0%}"
                score += min((bs - 0.5) / 0.4, 1.0) * 0.5
            if c.enable_breakout and (spike or 0) >= c.breakout_min_spike and self._breakout(s):
                kinds.append("breakout")
                parts.append("breakout over 1h high")
                chip = chip or f"vol {spike:.1f}×"
                score += 0.3
            drop = self._dip(s) if c.enable_dip else None
            if drop is not None:
                kinds.append("dip")
                parts.append(f"flush {drop:.0f}% under the {c.dip_window_min:g}m high, down on the hour")
                chip = chip or f"dip −{drop:.0f}%"
                score += 0.3

            if kinds:
                self.last_flagged[s.mint] = s.t
                flags.append(Flag(snap=s, kinds=kinds, reason=" · ".join(parts), chip=chip, score=min(score, 1.0),
                                  vol_pct=self.vol_pct(s.mint)))

        self.checked += len(flags)
        flags.sort(key=lambda f: f.score, reverse=True)
        return flags[: c.max_flags_per_tick]
