"""The pipeline: SCAN → CHECK → SIZE → EXEC → LOG → EQUITY, once per tick."""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
import copy
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .agents import Equity, Logger, PaperExecutor, RugChecker, Scanner, Sizer
from . import amm
from .agents.executor import ExitResult, dex_fee, next_step, stop_distance, trail_distance
from .config import Config, ScannerCfg, book_config, in_hours, playbooks
from .experiments import _session_start
from .models import Flag


@dataclass
class Book:
    """One playbook: which tokens it takes (match) and its own copy of every rule (cfg), rug check and sizer."""
    name: str
    match: dict
    cfg: Config
    rug: RugChecker
    sizer: Sizer


LAUNCH = ("launch_dev_pct", "launch_bundle_pct", "launch_sniper_pct", "bundle_held_pct", "sniper_held_pct")


def _launch(s) -> dict:
    """The launch numbers for the safety log, when they were measured."""
    vals = {k: getattr(s, k, None) for k in LAUNCH}
    out = {"launch": vals} if any(v is not None for v in vals.values()) else {}
    if getattr(s, "flow", None):
        out["flow"] = s.flow                     # who's buying (CoinGecko's last trades)
    return out


def _wants_launch(cfg) -> bool:
    """A rule set (or one of its playbooks) with a launch check on: the feed then reads each flagged token's launch."""
    from .config import playbooks
    if cfg.rug.max_launch_bundle_pct or cfg.rug.max_launch_dev_pct or cfg.rug.max_launch_sniper_pct:
        return True
    return any("rug.max_launch_" in str(x) for b in playbooks(cfg) for x in b.get("set", []))


def _mcaps(p) -> dict:
    """Market cap at the entry price and now, for the console (nothing when the feed had no market cap)."""
    if not p.supply:
        return {}
    return {"mcap0": round(p.entry_price * p.supply), "mcap": round(p.last_price * p.supply)}


def _widest(base: ScannerCfg, scs: list[ScannerCfg]) -> ScannerCfg:
    """One scanner for several playbooks flags anything any of them could want; each re-checks its own rules."""
    w = copy.deepcopy(base)
    for k in ("min_vol_spike", "spike_min_buy_share", "min_txns_5m", "min_liquidity_usd", "min_age_min", "reflag_cooldown_min"):
        setattr(w, k, min(getattr(sc, k) for sc in scs))
    w.max_run_up_pct = 0 if any(not sc.max_run_up_pct for sc in scs) else max(sc.max_run_up_pct for sc in scs)
    for k in ("enable_new_pair", "enable_breakout", "enable_dip"):
        setattr(w, k, any(getattr(sc, k) for sc in scs))
    return w


_PEGGED = ("USD", "EUR", "GBP", "JPY", "CHF", "WBTC", "WETH", "CBBTC", "JITOSOL", "MSOL", "BSOL", "STSOL", "JUPSOL", "INF",
           "PAXG", "XAUT", "WSOL")


def _looks_pegged(sym: str) -> bool:
    """Stablecoins, wrapped majors and liquid-staking tokens: they can't move enough to pay for a round trip."""
    s = sym.lstrip("$").upper()
    return any(s.startswith(p) or s.endswith(p) for p in _PEGGED[:5]) or s in _PEGGED


def _pick_ok_text(name: str, s, rc) -> str:
    """What a passed rug check found, for the picks report card (the checker's own text describes failures)."""
    days = s.lp_lock_days or 0
    return {
        "mint authority": "revoked", "freeze authority": "revoked",
        "LP lock %": f"{s.lp_locked_pct or 0:.0f}% locked", "LP lock time": "burned" if days >= 3650 else f"{days:,.0f} days",
        "dev wallet": f"{s.dev_wallet_pct or 0:.1f}% of supply (max {rc.max_dev_wallet_pct:g}%)",
        "dev selling": f"sold {s.dev_sold_pct_15m or 0:.0f}% in 15m",
        "top-10 holders": f"{s.top10_pct or 0:.0f}% (max {rc.max_top10_pct:g}%)",
        "insiders": f"{s.insider_pct or 0:.1f}% (max {rc.max_insider_pct:g}%)",
        "holders": f"{s.holders or 0:,} (min {rc.min_holders:,})",
        "rugcheck score": f"{s.rugcheck_score or 0:.0f} (max {rc.max_rugcheck_score:g})",
    }.get(name, "ok")


class Engine:
    def __init__(self, cfg: Config, feed, logger: Logger, clock=None, executor=None):
        self.cfg = cfg
        self.feed = feed
        self.log = logger
        self.scanner = Scanner(cfg.scanner)
        self.rug = RugChecker(cfg.rug, enricher=getattr(feed, "enrich", None))
        self.sizer = Sizer(cfg.sizer, cfg.exec.stop_pct)
        self.exec = executor or PaperExecutor(cfg.exec)
        self.equity = Equity(cfg.run.start_balance)
        self.cooldown: dict[str, float] = {}
        self.entry_times: deque[float] = deque()
        self.halted = False
        self.episode = 1                     # which "life" a reset_on_halt lane is on (risk.reset_on_halt)
        self._died: str | None = None        # why this life just ended; step() starts the next one
        self.paused_until = 0.0
        self.t0 = 0.0
        self.clock = clock or (lambda t: datetime.fromtimestamp(t).strftime("%H:%M:%S"))
        self.filtered = 0
        self.skipped = 0
        self.filter_reasons: dict[str, int] = {}
        self.pending_entries: list = []      # (flag, size, reason, stop_pct, trail_pct) -> filled next tick
        self.pending_exits: list = []        # (position id, reason, fraction) -> filled next tick
        self.missing: dict[int, int] = {}    # position id -> healthy polls in a row its pair was missing from the feed
        self._poll_size = 0                  # tokens in the last healthy poll: a poll with under half is a feed gap
        self.armed: dict[str, dict] = {}     # mint -> signal waiting for confirmation (confirm_polls > 0)
        self.risk_off: str | None = None     # why the market-breadth filter is vetoing longs, if it is
        self.user_stop = False               # you asked for no new entries (state/STOP); reversible, unlike a halt
        self.account = None                  # AccountRisk: limits that outlive a restart (live runs, set by run_lanes)
        self.risk_block: str | None = None   # why the account limits stop new entries right now
        self.picks = None                    # Picks: addresses you pasted in the console (live sessions only)
        self.pick_state: dict[str, dict] = {}
        self.last_reason: dict[str, str] = {}   # mint -> why the last entry attempt was skipped or filtered
        self.last_snaps: dict = {}           # mint -> its snapshot from the last poll (the fast re-pricing builds on it)
        self.books: list[Book] = []          # playbooks: one wallet, the rules picked per token (run.playbooks)
        in_hours(cfg.risk.entry_hours, 0)    # a bad risk.entry_hours fails at the start, not at the first signal
        entries = playbooks(cfg)
        if entries:
            cfg.playbook = entries               # the session log records which playbooks ran
            for e in entries:
                bc = book_config(cfg, e)
                in_hours(bc.risk.entry_hours, 0)
                self.books.append(Book(e["name"], e["match"], bc, RugChecker(bc.rug, enricher=getattr(feed, "enrich", None)),
                                       Sizer(bc.sizer, bc.exec.stop_pct)))
            self.scanner = Scanner(_widest(cfg.scanner, [b.cfg.scanner for b in self.books]))
            self.exec.books = {b.name: b.cfg.exec for b in self.books}

    @property
    def immediate(self) -> bool:
        """Real fills already carry real latency, so live orders go out on the tick they're decided."""
        return self.cfg.exec.latency_ticks <= 0 or self.exec.live

    # ------------------------------------------------------------------ helpers
    def emit(self, e: str, t: float, **kw) -> dict:
        return self.log.write({"e": e, "t": round(t - self.t0, 1), "clock": self.clock(t), **kw})

    def free_cash(self) -> float:
        committed = sum(p.cost_open for p in self.exec.positions.values())
        committed += sum(size.usd for _, size, *_ in self.pending_entries)
        committed += sum(a["size"].usd for a in self.armed.values())
        return self.equity.closed - committed

    def marked_equity(self) -> float:
        """Closed equity plus what the open positions would fetch if sold now: the pool model at today's price and
        liquidity, after the pool fee and price impact. Open losses count, not just closed ones."""
        total = self.equity.closed
        for p in self.exec.positions.values():
            s = self.last_snaps.get(p.mint)
            liq = s.liquidity_usd if s is not None else p.entry_liq
            c = self.exec.cfg_for(p) if hasattr(self.exec, "cfg_for") else self.cfg.exec
            fee = (dex_fee(c, liq) if p.pool_fee_pct is None else p.pool_fee_pct) + p.sell_tax_pct
            value = amm.sell(p.qty, p.last_price, liq, fee, c.network_fee_usd).usd if p.last_price > 0 and liq > 0 else 0.0
            total += value * (1 - self.cfg.risk.mark_haircut_pct / 100) - p.cost_open
        return total

    def _risk_check(self, t: float) -> None:
        """The session kill switch, now on marked equity, and the account limits that a restart doesn't reset."""
        r = self.cfg.risk
        eq = self.marked_equity()
        floor = self.equity.start * (1 - r.kill_switch_dd_pct / 100)
        if eq < floor and not self.halted:
            self.halt(t, f"kill switch: equity ${eq:.2f} counting open positions at what they'd sell for is below "
                         f"${floor:.2f} (-{r.kill_switch_dd_pct:g}%)", dead=True)
        if self.account is None:
            return
        why = self.account.update(eq, t)
        if why and self.account.state.get("locked") and r.reset_on_halt and self.cfg.run.trade != "real":
            self.halt(t, why, dead=True)    # the drawdown lock would wait for a hand reset: these lanes die instead
        elif why and not self.risk_block:
            self.risk_block = why
            self.emit("halt", t, reason=why, account=True)
        elif not why and self.risk_block:
            self.risk_block = None
            self.emit("resume", t, reason="a new day: the daily limits start again", account=True)

    def halt(self, t: float, reason: str, dead: bool = False) -> None:
        """dead: a stop-loss death (kill switch or drawdown lock). A reset_on_halt lane turns it into a new life;
        an infrastructure halt (failed swaps, a FLATTEN file) never respawns anything."""
        if not self.halted:
            self.halted = True
            if dead and self.cfg.risk.reset_on_halt and self.cfg.run.trade != "real":
                self._died = reason          # step() ends this life and starts the next
            self.emit("halt", t, reason=reason)

    async def _episode_over(self, t: float, by_mint: dict) -> None:
        """risk.reset_on_halt: a stop ends a life, not the data (2 Nov: halted research lanes sat for days collecting
        nothing, and a bled-down bankroll bets smaller than the rules under test). Sell what's open into the dying
        life, write its record, start the next one on a fresh bankroll with no memory. The deaths count in the
        report, so a strategy can't look good by respawning. Real money never comes through here: it stays stopped
        until a person looks."""
        why = self._died
        for x in await self.exec.aclose_all(by_mint, t, f"life over: {why}"):
            self._on_exit(x)
        self._died = None                    # after the flatten: its exits re-trip the kill switch, which halt() ignores while halted
        eq = self.equity
        self.emit("episode", t, n=self.episode, reason=why, trades=eq.trades, wins=eq.wins,
                  pnl=round(eq.closed - eq.start, 2), max_dd_pct=round(eq.max_dd_pct, 2), balance=round(eq.closed, 2))
        self.episode += 1
        fresh = self.cfg.run.start_balance
        self.equity = Equity(fresh)
        self.halted = False
        self.paused_until = 0.0
        self.pending_entries, self.pending_exits = [], []
        self.armed, self.missing = {}, {}
        if self.account is not None:
            self.account.new_life(fresh, t)
        self.emit("equity", t, balance=round(fresh, 2), wins=0, losses=0, trades=0)   # what a restart carries on from

    def _skip(self, t: float, f: Flag, reason: str, cooldown_min: float = 0) -> None:
        self.skipped += 1
        self.last_reason[f.snap.mint] = reason
        self.emit("skip", t, sym=f.snap.sym, mint=f.snap.mint, reason=reason)
        if cooldown_min:
            self.cooldown[f.snap.mint] = t + cooldown_min * 60

    # ------------------------------------------------------------------ pipeline
    def start(self, t: float, first: float | None = None) -> None:
        """first: what a paper lane began with, when this session's balance carried on from an earlier one."""
        self.t0 = t
        c = self.cfg
        self.emit("start", t, name=c.run.name, balance=round(self.equity.start, 2), feed=c.run.feed,
                  mode=c.run.trade, config=c.to_dict(), wallet=getattr(self.exec, "address", None),
                  **({} if first is None else {"first": first}))

    async def step(self, t: float, snaps) -> None:
        by_mint = {s.mint: s for s in snaps}
        self.last_snaps = by_mint
        self.scanner.observe(snaps)
        # A price call that failed, or a poll that lost more than half of the last healthy poll's tokens, is a gap in
        # the feed, not a wave of rugs: those positions get no verdict this tick and the poll doesn't count toward
        # "vanished". 12 Nov: three failed DexScreener polls sold every open position in 12 lanes as "liquidity
        # pulled" (live, that is the emergency sell at up to 25% slippage).
        unfetched = getattr(self.feed, "unfetched", None) or set()
        gap_poll = self._poll_size > 0 and len(by_mint) < 0.5 * self._poll_size
        if not gap_poll:
            self._poll_size = len(by_mint)
        grace_ticks = self.cfg.exec.vanish_grace_ticks

        def feed_gap(p) -> bool:
            return gap_poll or p.mint in unfetched

        # 1. fill orders placed on the previous tick at *this* tick's prices (latency)
        for pid, reason, frac in self.pending_exits:
            p = self.exec.positions.get(pid)
            if p:
                s = by_mint.get(p.mint)
                if s is None:
                    # one missed poll on the fill tick is a feed gap, not a rug: sell at the last price, not 5% of
                    # it (and live, not as an emergency at 25% slippage). Gone past the grace polls: assume pulled
                    gap = self.missing.get(p.id, 0) < grace_ticks or feed_gap(p)
                    s = self.exec._last_known(p, by_mint, t) if gap else self.exec.vanished(p, t)
                await self._close(p, s, reason, frac)
        self.pending_exits = []
        for f, size, reason, stop, trail in self.pending_entries:
            await self._fill_entry(t, f, size, reason, by_mint.get(f.snap.mint), stop, trail)
        self.pending_entries = []

        # 2. EXEC (manage): decide exits on this tick's data
        grace = set()
        for p in self.exec.positions.values():
            if p.mint in by_mint:
                self.missing[p.id] = 0
            elif feed_gap(p):
                grace.add(p.id)                      # no data and no verdict: keep the last mark
            else:
                self.missing[p.id] = self.missing.get(p.id, 0) + 1
                if self.missing[p.id] <= grace_ticks:
                    grace.add(p.id)
        decisions = self.exec.check_exits(by_mint, t, grace)
        if not self.immediate:
            self.pending_exits = [(p.id, reason, frac) for p, reason, frac in decisions]
        else:
            for p, reason, frac in decisions:
                await self._close(p, by_mint.get(p.mint) or self.exec.vanished(p, t), reason, frac)
        for p in self.exec.positions.values():
            s = by_mint.get(p.mint)
            if s is not None and s.mcap and s.price > 0:
                p.supply = s.mcap / s.price          # also fills it in for positions kept from before market caps
            ec = self.exec.cfg_for(p) if hasattr(self.exec, "cfg_for") else self.cfg.exec
            step, tp1_r = next_step(ec, p), ec.tp1_r
            tp1 = (p.entry_price * (1 + step[0] / 100) if step else
                   p.entry_price * (1 + tp1_r * p.stop_pct / 100) if tp1_r and not p.scaled else None)
            self.emit("mark", t, id=p.id, sym=p.sym, price=p.last_price, pnl_pct=round(p.mark_pnl_pct(p.last_price), 2),
                      stop=p.stop_price, tp=p.tp_price, high=p.high, tp1=tp1,
                      tp1_label=f"sell {step[1]:.0%}" if step else None,
                      trail=p.high * (1 - p.trail_pct / 100) if p.trailing else None, **_mcaps(p))

        why = getattr(self.exec, "halted_reason", None)    # live: failed swaps, SOL reserve, exposure...
        if why:
            self.halt(t, why)
        self._risk_check(t)
        if self._died is not None:
            await self._episode_over(t, by_mint)
        self._update_breadth(t, snaps)
        await self._confirm_armed(t, by_mint)
        if self.picks is not None:
            await self._review_picks(t, by_mint)
        if not self.halted and not self.user_stop and not self.risk_block:
            exclude = {p.mint for p in self.exec.positions.values()} | set(self.armed)
            exclude |= {m for m, until in self.cooldown.items() if until > t}
            flags = self.scanner.flag(snaps, exclude)            # SCAN
            for f in flags:
                self.emit("flag", t, sym=f.snap.sym, mint=f.snap.mint, chip=f.chip, reason=f.reason,
                          kinds=f.kinds, liq=round(f.snap.liquidity_usd), age_min=round(f.snap.age_min, 1),
                          vol=round(f.vol_pct, 1) if f.vol_pct else None,
                          organic=round(f.snap.organic_score) if f.snap.organic_score is not None else None,
                          src=getattr(self.feed, "found_by", {}).get(f.snap.mint))
            for f in flags:
                await self._consider(t, f)

        self.emit("tick", t, open=len(self.exec.positions), checked=self.scanner.checked,
                  tokens=len(snaps))
        self.scanner.forget(set(by_mint) | {p.mint for p in self.exec.positions.values()},
                            now=t if self.cfg.run.feed == "live" else None)

    async def step_fast(self, t: float, prices: dict[str, float]) -> None:
        """Between polls: re-check open positions' exits on fresh prices (stop, take half, trail, target), keeping the
        last poll's liquidity and volume. A rule that fires sells now, not at the next poll."""
        if not prices or not self.exec.positions:
            return
        from dataclasses import replace
        fresh = {}
        for p in self.exec.positions.values():
            s0 = self.last_snaps.get(p.mint)
            if s0 is not None and p.mint in prices:
                fresh[p.mint] = replace(s0, t=t, price=prices[p.mint])
        if not fresh:
            return
        skip = {p.id for p in self.exec.positions.values() if p.mint not in fresh}
        for p, reason, frac in self.exec.check_exits(fresh, t, skip):
            await self._close(p, fresh[p.mint], reason, frac)
        for p in self.exec.positions.values():
            if p.mint in fresh:
                self.emit("mark", t, id=p.id, sym=p.sym, price=p.last_price, pnl_pct=round(p.mark_pnl_pct(p.last_price), 2),
                          stop=p.stop_price, tp=p.tp_price, high=p.high, fast=True,
                          trail=p.high * (1 - p.trail_pct / 100) if p.trailing else None, **_mcaps(p))

    def market_snapshot(self, snaps, top: int = 5) -> dict:
        """Market mood plus the tokens whose volume is spiking hardest right now, and why the bot isn't in them."""
        c = self.cfg
        window = c.risk.breadth_window_min or 15
        up, median, n = self.scanner.breadth(snaps, window)
        held = {p.mint for p in self.exec.positions.values()}
        hot = sorted(((s.vol_spike, s) for s in snaps if s.liquidity_usd >= c.scanner.min_liquidity_usd
                      and s.age_min >= 15 and (s.vol_spike or 0) >= 1.2), key=lambda x: -x[0])[:top]
        rows = []
        for spike, s in hot:
            run = self.scanner.change_pct(s.mint, s.t, c.scanner.run_up_window_min)
            rows.append({"sym": s.sym, "mint": s.mint, "spike": round(spike, 1), "liq": round(s.liquidity_usd),
                         "organic": round(s.organic_score) if s.organic_score is not None else None,
                         "chg": round(run, 1) if run is not None else None,
                         "note": "holding" if s.mint in held else self.last_reason.get(s.mint)})
        return {"up": round(up, 3), "median_pct": round(median, 2), "tokens": n, "window_min": window,
                "watching": len(snaps), "hot": rows}

    def _update_breadth(self, t: float, snaps) -> None:
        r = self.cfg.risk
        if not r.breadth_min_up:
            return
        up, median, n = self.scanner.breadth(snaps, r.breadth_window_min)
        was = self.risk_off
        self.risk_off = None
        if n >= r.breadth_min_tokens and up < r.breadth_min_up:
            self.risk_off = (f"market risk-off: {up:.0%} of {n} liquid tokens up over {r.breadth_window_min:g}m "
                             f"(median {median:+.1f}%, need {r.breadth_min_up:.0%})")
        if (was is None) != (self.risk_off is None):
            self.emit("regime", t, risk_on=self.risk_off is None, up=round(up, 2), median_pct=round(median, 2), tokens=n,
                      reason=self.risk_off or f"market risk-on: {up:.0%} of {n} liquid tokens up over "
                                                f"{r.breadth_window_min:g}m (median {median:+.1f}%)")

    async def _confirm_armed(self, t: float, by_mint: dict) -> None:
        """Buy armed signals whose move held; drop the ones that faded or never confirmed."""
        c = self.cfg.exec
        for mint, a in list(self.armed.items()):
            f = a["f"]
            if self.halted or self.risk_off or self.user_stop:
                del self.armed[mint]
                self._skip(t, f, f"cancelled before confirming: {self.risk_off or 'entries stopped'}")
                continue
            a["seen"] += 1
            s = by_mint.get(mint)
            if s is not None:
                move = (s.price / a["p0"] - 1) * 100
                if move < -c.confirm_max_dip_pct:
                    del self.armed[mint]
                    self._skip(t, f, f"faded {move:.1f}% before confirming (max dip {c.confirm_max_dip_pct:g}%)",
                               cooldown_min=20)
                    continue
                a["holds"] += 1
                rising, a["last"] = s.price >= a["last"], s.price
                if a["holds"] >= c.confirm_polls and rising:
                    del self.armed[mint]
                    self.emit("confirm", t, sym=s.sym, mint=s.mint, reason=f"held {a['holds']} polls · {move:+.1f}% vs signal price")
                    if not self.immediate:
                        self.pending_entries.append((f, a["size"], a["reason"], a["stop"], a["trail"]))
                    else:
                        await self._fill_entry(t, f, a["size"], a["reason"], s, a["stop"], a["trail"])
                    continue
            if a["seen"] >= c.confirm_window_polls:
                del self.armed[mint]
                self._skip(t, f, f"no confirmation within {c.confirm_window_polls} polls", cooldown_min=10)

    # ------------------------------------------------------------------ your picks
    async def _review_picks(self, t: float, by_mint: dict) -> None:
        """Grade every address you pasted on this poll; buy the "buy" ones once they pass everything."""
        from .picks import WATCH_H
        track, untrack = getattr(self.feed, "track", None), getattr(self.feed, "untrack", None)
        for mint in [m for m in self.pick_state if m not in self.picks.items]:     # removed in the console
            self.pick_state.pop(mint)
            if untrack and not any(p.mint == mint for p in self.exec.positions.values()):
                untrack([mint])
        for mint, item in list(self.picks.items.items()):
            mode = item["mode"]
            st = self.pick_state.setdefault(mint, {"key": None, "polls": 0, "retry": 0.0, "buying": False, "emitted": 0.0})
            held = any(p.mint == mint for p in self.exec.positions.values())
            if st["buying"]:
                if held:
                    self._end_pick(t, mint, mode, "bought", "bought: managed like any other position from here")
                    continue
                if mint in self.armed or any(f.snap.mint == mint for f, *_ in self.pending_entries):
                    continue
                st["buying"], st["retry"] = False, t + 120     # the fill was skipped: try again in 2 min
            if t > item["until"]:
                self._end_pick(t, mint, mode, "expired", f"watched {WATCH_H[mode]:g} h" + (" without a buy" if mode == "buy" else ""))
                continue
            if track:
                track([mint])
            st["polls"] += 1
            s = by_mint.get(mint)
            if s is None and st["polls"] == 2 and hasattr(self.feed, "resolve_pair"):
                token = await self.feed.resolve_pair(mint)      # a pasted pool address: watch its token instead
                if token and token != mint and token not in self.picks.items:
                    self.picks.rename(mint, token)
                    self.pick_state[token] = self.pick_state.pop(mint)
                    if untrack:
                        untrack([mint])
                    self.emit("pick", t, mint=token, sym=None, mode=mode, status="waiting", checks=[],
                              reason=f"that was a pool address: watching its token {token[:4]}…{token[-4:]}")
                    continue
            checks = await self._grade_pick(t, s, mode)
            fails = [d for _, state, d in checks if state == "fail"]
            waits = [d for _, state, d in checks if state == "wait"]
            status = "unsafe" if fails else "waiting" if waits else "safe"
            reason = (fails or waits or ["passes every check" + (": buying" if mode == "buy" else "")])[0]
            if status == "safe" and mode == "buy" and held:
                status, reason = "waiting", "already holding it"
            if status == "safe" and mode == "buy" and t < st["retry"]:
                status, reason = "waiting", f"last buy attempt blocked: {self.last_reason.get(mint, 'see the log')} · retrying"
            key = (status, tuple((n, state) for n, state, _ in checks))
            if key != st["key"] or t - st["emitted"] >= 300:
                st["key"], st["emitted"] = key, t
                self.emit("pick", t, mint=mint, sym=s.sym if s else None, mode=mode, status=status, reason=reason,
                          checks=[list(x) for x in checks], until=round(item["until"] - self.t0, 1))
            if status != "safe" or mode != "buy":
                continue
            f = Flag(snap=s, kinds=["pick"], reason="your pick", chip="your pick", score=0.5,
                     vol_pct=self.scanner.vol_pct(mint))
            await self._consider(t, f)
            if any(p.mint == mint for p in self.exec.positions.values()):
                self._end_pick(t, mint, mode, "bought", "bought: managed like any other position from here")
            elif mint in self.armed or any(x.snap.mint == mint for x, *_ in self.pending_entries):
                st["buying"] = True
            else:
                st["retry"] = t + 120

    async def _grade_pick(self, t: float, s, mode: str) -> list[tuple[str, str, str]]:
        """[(check, "ok" | "wait" | "fail", detail)]. wait = can still change (age, data filling in, limits)."""
        c = self.cfg
        if s is None:
            return [("pool", "wait", "no trading pool found yet (not launched, or not listed on DexScreener)")]
        liq_min = max(c.scanner.min_liquidity_usd, c.rug.min_liquidity_usd)
        out = [("pool", "ok", f"{s.sym} trading at {s.price:.4g}"),
               ("liquidity", "ok" if s.liquidity_usd >= liq_min else "wait",
                f"${s.liquidity_usd / 1000:,.0f}k" + ("" if s.liquidity_usd >= liq_min else f" (needs ${liq_min / 1000:,.0f}k)")),
               ("age", "ok" if s.age_min >= c.scanner.min_age_min else "wait",
                f"{s.age_min:,.0f} min old" + ("" if s.age_min >= c.scanner.min_age_min else
                                               f" (needs {c.scanner.min_age_min:g}: most rugs happen in the first hour)"))]
        if _looks_pegged(s.sym):
            out.append(("stablecoin", "fail", f"{s.sym} looks like a stablecoin / wrapped asset"))
        if self.rug.enricher is not None:
            s = await self.rug.enricher(s)
        for name, ok, detail in self.rug.evaluate(s).checks:
            if name == "liquidity":
                continue
            unknown = detail.endswith("unknown") or name == "safety data"
            out.append((name, "ok" if ok else "wait" if unknown or name == "holders" else "fail",
                        _pick_ok_text(name, s, c.rug) if ok else detail))
        vol = self.scanner.vol_pct(s.mint)
        sc = c.scanner
        if vol is None and not sc.require_vol:
            out.append(("volatility", "ok", f"not measured yet; not required here (stop {c.exec.stop_pct:g}%)"))
        elif vol is None:
            out.append(("volatility", "wait", f"measuring: needs ~{sc.vol_window_min / 2:.0f} min of prices"))
        elif sc.max_entry_vol_pct and vol > sc.max_entry_vol_pct:
            out.append(("volatility", "wait", f"too wild right now: {vol:.0f}% per {sc.vol_horizon_min:g}m "
                                              f"(max {sc.max_entry_vol_pct:g}%: any stop we can afford sits inside the noise)"))
        elif sc.min_entry_vol_pct and vol < sc.min_entry_vol_pct:
            out.append(("volatility", "wait", f"too calm: {vol:.1f}% per {sc.vol_horizon_min:g}m (min {sc.min_entry_vol_pct:g}%)"))
        else:
            out.append(("volatility", "ok", f"{vol:.1f}% per {sc.vol_horizon_min:g}m · stop {stop_distance(c.exec, vol):.0f}%"))
        run = self.scanner.change_pct(s.mint, s.t, sc.run_up_window_min)
        if sc.max_run_up_pct and run is not None and run > sc.max_run_up_pct:
            out.append(("no chase", "wait", f"up {run:+.1f}% in {sc.run_up_window_min:g} min: waiting for it to settle"))
        else:
            out.append(("no chase", "ok", f"{run:+.1f}% in {sc.run_up_window_min:g} min" if run is not None else "not running up"))
        if sc.max_drop_pct:
            knife = self._falling(s)
            out.append(("not falling", "wait" if knife else "ok", knife or f"not down more than {sc.max_drop_pct:g}% "
                                                                        f"over {sc.trend_window_min:g}m"))
        busy = len(self.exec.positions) + len(self.pending_entries) + len(self.armed)
        limit = ("kill switch tripped: no new entries this session" if self.halted else
                 "you stopped new entries" if self.user_stop else
                 f"cooling off after {c.risk.loss_streak} losses in a row" if t < self.paused_until else
                 self.risk_off if self.risk_off else
                 f"{c.exec.max_concurrent} positions already open" if busy >= c.exec.max_concurrent else None)
        out.append(("bot limits", "wait" if limit else "ok", limit or "room for a new position"))
        return out

    def _end_pick(self, t: float, mint: str, mode: str, status: str, reason: str) -> None:
        self.picks.remove(mint)
        self.pick_state.pop(mint, None)
        untrack = getattr(self.feed, "untrack", None)
        if untrack and not any(p.mint == mint for p in self.exec.positions.values()):
            untrack([mint])
        self.emit("pick", t, mint=mint, sym=None, mode=mode, status=status, reason=reason, checks=[])

    def _falling(self, s) -> str | None:
        """Why this token is a falling knife (down more than max_drop_pct over trend_window_min), or None."""
        sc = self.cfg.scanner
        if not sc.max_drop_pct:
            return None
        move = self.scanner.change_pct(s.mint, s.t, sc.trend_window_min)
        if move is None or move >= -sc.max_drop_pct:
            return None
        return f"falling knife: down {-move:.0f}% over {sc.trend_window_min:g}m (max {sc.max_drop_pct:g}%)"

    def _route(self, f: Flag) -> Book | None:
        """The first playbook whose match fits the token. Volatility conditions apply only once it's measured
        (vol_known routes the unmeasured ones); flow = 5-min volume / pool liquidity."""
        s, v = f.snap, f.vol_pct
        age_h, flow = s.age_min / 60, s.vol_5m / max(s.liquidity_usd, 1.0)
        for b in self.books:
            m = b.match
            if not (m.get("min_liq", 0) <= s.liquidity_usd < m.get("max_liq", float("inf"))):
                continue
            if not (m.get("min_age_h", 0) <= age_h < m.get("max_age_h", float("inf"))):
                continue
            if "vol_known" in m and (v is not None) != bool(m["vol_known"]):
                continue
            if v is not None and not (m.get("min_vol", 0) <= v < m.get("max_vol", float("inf"))):
                continue
            if not (m.get("min_flow", 0) <= flow < m.get("max_flow", float("inf"))):
                continue
            return b
        return None

    def _book_gate(self, b: Book, f: Flag) -> str | None:
        """The playbook's own scanner rules (the shared scanner flags with the widest of them)."""
        sc, s = b.cfg.scanner, f.snap
        if s.liquidity_usd < sc.min_liquidity_usd:
            return f"liquidity ${s.liquidity_usd / 1000:.0f}k < ${sc.min_liquidity_usd / 1000:.0f}k"
        if s.age_min < sc.min_age_min:
            return f"{s.age_min:.0f} min old (needs {sc.min_age_min:g})"
        if "spike" in f.kinds and (s.vol_spike or 0) < sc.min_vol_spike:
            return f"spike {s.vol_spike or 0:.1f}× < {sc.min_vol_spike:g}×"
        share = s.buy_share or 0.0                 # None with no trades in 5 minutes: a flag always has some, a pick may not
        if s.txns_5m < sc.min_txns_5m or share < sc.spike_min_buy_share:
            return f"buyers {share:.0%} of {s.txns_5m} trades (needs {sc.spike_min_buy_share:.0%} of {sc.min_txns_5m})"
        if sc.max_run_up_pct:
            run = self.scanner.change_pct(s.mint, s.t, sc.run_up_window_min)
            if run is not None and run > sc.max_run_up_pct:
                return f"already ran +{run:.1f}% in {sc.run_up_window_min:g}m (max {sc.max_run_up_pct:g}%)"
        return None

    def _book_cfg(self, name: str) -> Config:
        return next((b.cfg for b in self.books if b.name == name), self.cfg)

    async def _consider(self, t: float, f: Flag) -> None:
        s = f.snap
        if self.halted:
            return
        book = None
        if self.books:
            book = self._route(f)
            if book is None:
                return self._skip(t, f, "no playbook fits this token", cooldown_min=10)
            f.playbook = book.name
            why = self._book_gate(book, f)
            if why:
                return self._skip(t, f, f"{book.name}: {why}", cooldown_min=3)
        c = book.cfg if book else self.cfg
        if self.cfg.risk.one_trade_per_token_day and self.account is not None and self.account.traded_today(s.mint, t):
            return self._skip(t, f, "already traded today: one trade per token a day", cooldown_min=60)
        if c.risk.entry_hours and not in_hours(c.risk.entry_hours, t):
            return self._skip(t, f, f"{book.name + ': ' if book else ''}outside its trading hours ({c.risk.entry_hours} h)",
                              cooldown_min=10)
        cap = self.cfg.exec.max_concurrent                     # one wallet: the session's cap covers every playbook
        if len(self.exec.positions) + len(self.pending_entries) + len(self.armed) >= cap:
            return self._skip(t, f, f"{cap} positions already open")
        if book:
            mine = (sum(p.playbook == book.name for p in self.exec.positions.values())
                    + sum(pf.playbook == book.name for pf, *_ in self.pending_entries)
                    + sum(a["f"].playbook == book.name for a in self.armed.values()))
            if mine >= c.exec.max_concurrent:
                return self._skip(t, f, f"{book.name}: {c.exec.max_concurrent} of its positions already open")
        while self.entry_times and t - self.entry_times[0] > 3600:
            self.entry_times.popleft()
        if len(self.entry_times) >= self.cfg.risk.max_trades_per_hour:
            return self._skip(t, f, f"rate cap {self.cfg.risk.max_trades_per_hour} trades/h")
        if t < self.paused_until:
            return self._skip(t, f, f"cooling off after {self.cfg.risk.loss_streak} losses in a row")
        if c.scanner.require_vol and f.vol_pct is None:
            return self._skip(t, f, "not enough price history to measure volatility yet", cooldown_min=3)
        if c.scanner.max_entry_vol_pct and f.vol_pct and f.vol_pct > c.scanner.max_entry_vol_pct:
            return self._skip(t, f, f"too volatile: {f.vol_pct:.0f}% per {c.scanner.vol_horizon_min:g}m "
                                    f"(max {c.scanner.max_entry_vol_pct:g}%)", cooldown_min=20)
        if c.scanner.min_entry_vol_pct and f.vol_pct is not None and f.vol_pct < c.scanner.min_entry_vol_pct:
            return self._skip(t, f, f"too calm to beat costs: {f.vol_pct:.1f}% per {c.scanner.vol_horizon_min:g}m "
                                    f"(min {c.scanner.min_entry_vol_pct:g}%)", cooldown_min=60)
        if _looks_pegged(s.sym):
            return self._skip(t, f, f"{s.sym} looks like a stablecoin / wrapped asset", cooldown_min=24 * 60)
        knife = self._falling(s)
        if knife:
            return self._skip(t, f, knife, cooldown_min=20)
        if self.risk_off:
            return self._skip(t, f, self.risk_off, cooldown_min=10)

        verdict = await (book.rug if book else self.rug).check(s)      # CHECK
        if not verdict.passed:
            self.filtered += 1
            key = next((name for name, ok, _ in verdict.checks if not ok), "other")
            self.filter_reasons[key] = self.filter_reasons.get(key, 0) + 1
            self.cooldown[s.mint] = t + 60 * 60
            self.last_reason[s.mint] = verdict.reason
            self.emit("filter", t, sym=s.sym, mint=s.mint, reason=verdict.reason, check=key, **_launch(s))
            return
        self.emit("pass", t, sym=s.sym, mint=s.mint, reason=verdict.reason, **_launch(s))

        stop = stop_distance(c.exec, f.vol_pct)
        trail = trail_distance(c.exec, f.vol_pct)
        size = (book.sizer if book else self.sizer).size(self.equity.closed, self.free_cash(), f, stop)   # SIZE
        if not size.ok:
            return self._skip(t, f, size.reason, cooldown_min=10)
        self.emit("size", t, sym=s.sym, mint=s.mint, pct=round(size.pct, 1), usd=round(size.usd, 2), reason=size.reason,
                  stop_pct=round(stop, 1))

        reason = (f"{book.name}: " if book else "") + f"{f.reason} · {verdict.reason}"
        self.cooldown[s.mint] = t + 10 * 60
        if c.exec.confirm_polls > 0:
            self.armed[s.mint] = {"f": f, "size": size, "reason": reason, "stop": stop, "trail": trail,
                                  "p0": s.price, "last": s.price, "seen": 0, "holds": 0}
            self.emit("arm", t, sym=s.sym, mint=s.mint, reason=f"waiting for the move to hold {c.exec.confirm_polls} polls "
                                                  f"(cancel below -{c.exec.confirm_max_dip_pct:g}%)")
            return
        if not self.immediate:
            self.pending_entries.append((f, size, reason, stop, trail))      # EXEC fills next tick
        else:
            await self._fill_entry(t, f, size, reason, s, stop, trail)

    async def _fill_entry(self, t: float, f: Flag, size, reason: str, s, stop: float, trail: float) -> None:
        c = self._book_cfg(f.playbook)
        if s is None:
            return self._skip(t, f, "pair vanished before fill", cooldown_min=60)
        ran = (s.price / f.snap.price - 1) * 100
        if ran > c.exec.max_chase_pct:
            return self._skip(t, f, f"price ran +{ran:.1f}% before fill (chase cap {c.exec.max_chase_pct:g}%)", cooldown_min=10)
        res = await self.exec.aenter(s, size, reason, stop, trail, **({"playbook": f.playbook} if f.playbook else {}))
        if not res.ok:
            return self._skip(t, f, res.reason, cooldown_min=10)
        p = res.position
        self.entry_times.append(t)
        if self.account is not None:
            self.account.mark_traded(p.mint, t)
        self.equity.fees += res.fee_usd
        self.equity.slip_cost += max((p.entry_price - p.entry_mid) * p.qty, 0.0)
        self.emit("enter", t, id=p.id, sym=p.sym, mint=p.mint, side="long", price=p.entry_price, mid=p.entry_mid,
                  slip=round(res.slip_pct, 2), size_pct=round(p.size_pct, 1), usd=round(p.cost_usd, 2),
                  stop=p.stop_price, tp=p.tp_price, stop_pct=round(p.stop_pct, 1), trail_pct=round(p.trail_pct, 1),
                  fee=round(res.fee_usd, 4), reason=reason, liq=round(s.liquidity_usd), playbook=f.playbook or None,
                  sig=p.signatures[-1] if p.signatures else None, **_mcaps(p))

    async def _close(self, p, s, reason: str, fraction: float = 1.0) -> None:
        x = await self.exec.aclose(p, s, reason, fraction)
        if x is not None:                      # live: None = the swap failed, the rule fires again next tick
            self._on_exit(x)

    def _on_exit(self, x: ExitResult) -> None:
        p = x.position
        self.equity.realize(x.t, x.realized_now, x.fee_usd, max((x.mid - x.price) * x.qty, 0.0))   # EQUITY
        if self.account is not None:
            self.account.book(x.realized_now, x.t)
        if x.partial:
            self.emit("scale", x.t, id=p.id, sym=p.sym, mint=p.mint, price=x.price, mid=x.mid, slip=round(x.slip_pct, 2),
                      pnl_usd=round(x.pnl_usd, 2), pnl_pct=round(x.pnl_pct, 2), reason=x.reason,
                      fraction=x.fraction, stop=p.stop_price, fee=round(x.fee_usd, 4), sig=x.signature or None)
            self.emit("equity", x.t, balance=round(self.equity.closed, 2), wins=self.equity.wins,
                      losses=self.equity.losses, trades=self.equity.trades)
            return
        self.equity.count_trade(x.pnl_usd)
        self.cooldown[p.mint] = x.t + self.cfg.exec.cooldown_min * 60
        self.emit("exit", x.t, id=p.id, sym=p.sym, mint=p.mint, price=x.price, mid=x.mid, slip=round(x.slip_pct, 2),
                  pnl_usd=round(x.pnl_usd, 2), pnl_pct=round(x.pnl_pct, 2), reason=x.reason,
                  held_min=round((x.t - p.t_open) / 60, 1), fees=round(p.fees_paid, 4), entry_reason=p.entry_reason,
                  entry=p.entry_price, size_pct=round(p.size_pct, 1), scaled=p.scaled, sig=x.signature or None,
                  playbook=p.playbook or None)
        self.emit("equity", x.t, balance=round(self.equity.closed, 2), wins=self.equity.wins,
                  losses=self.equity.losses, trades=self.equity.trades)
        r = self.cfg.risk
        recent = self.equity.recent
        if r.rolling_trades and len(recent) >= r.rolling_trades and x.t >= self.paused_until:
            lost = -sum(recent[-r.rolling_trades:])
            if lost > r.rolling_loss_pct / 100 * self.equity.closed:
                self.paused_until = x.t + r.rolling_pause_min * 60
                self.emit("pause", x.t, until=round(self.paused_until - self.t0, 1),
                          reason=f"the last {r.rolling_trades} trades lost ${lost:.2f} (over "
                                 f"{r.rolling_loss_pct:g}% of equity): no entries for {r.rolling_pause_min:g}m")
        if r.loss_streak and self.equity.loss_streak >= r.loss_streak and x.t >= self.paused_until:
            self.paused_until = x.t + r.loss_streak_pause_min * 60
            self.emit("pause", x.t, until=round(self.paused_until - self.t0, 1),
                      reason=f"{self.equity.loss_streak} losses in a row: no entries for {r.loss_streak_pause_min:g}m")
        floor = self.equity.start * (1 - r.kill_switch_dd_pct / 100)
        if self.equity.closed < floor:
            self.halt(x.t, f"kill switch: equity ${self.equity.closed:.2f} below ${floor:.2f} "
                           f"(-{r.kill_switch_dd_pct:g}%), no new entries tonight", dead=True)

    async def finish(self, t: float, snaps, reason: str, flatten: bool = True) -> dict:
        by_mint = {s.mint: s for s in snaps}
        if flatten:
            for x in await self.exec.aclose_all(by_mint, t, reason):
                self._on_exit(x)
        stats = self.equity.stats()
        stats.update(filtered=self.filtered, skipped=self.skipped, checked=self.scanner.checked,
                     filter_reasons=self.filter_reasons, halted=self.halted,
                     still_open=len(self.exec.positions))
        self.emit("morning", t, stats=stats, curve=[[round(tt - self.t0), round(v, 2)] for tt, v in self.equity.curve])
        return stats


# ---------------------------------------------------------------------- drivers
def sim_clock(night_start: str):
    hh, mm = (int(x) for x in night_start.split(":"))
    base = hh * 3600 + mm * 60

    def clock(t: float) -> str:
        s = int(base + t) % 86400
        return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return clock


async def run_sim(cfg: Config, logger: Logger, warmup_min: float = 60.0) -> dict:
    from .feeds.sim import SimMarket
    feed = SimMarket(seed=cfg.run.seed, tick_seconds=cfg.run.tick_seconds)
    eng = Engine(cfg, feed, logger, clock=sim_clock(cfg.run.night_start))
    tick = cfg.run.tick_seconds
    t = -warmup_min * 60
    while t < 0:                      # let pairs exist and build history before the night starts
        eng.scanner.observe(feed.step_sync(t))
        t += tick
    eng.start(0.0)
    end = cfg.run.night_hours * 3600
    snaps = []
    while t < end:
        snaps = feed.step_sync(t)
        await eng.step(t, snaps)
        t += tick
        if cfg.run.speed > 0:
            await asyncio.sleep(tick / cfg.run.speed)
    hh = (int(cfg.run.night_start.split(":")[0]) + int(cfg.run.night_hours)) % 24
    return await eng.finish(t, snaps, f"night over · flat by {hh:02d}:{cfg.run.night_start.split(':')[1]}")


def _save_history(eng: "Engine", path: Path) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(eng.scanner.save()))
        tmp.replace(path)
    except OSError:
        pass


def _save_rugcheck(feed, tape: Path) -> None:
    """Keep the safety data fetched during a taped run next to the tape, so `replay` can rug-check offline."""
    from .replay import rug_cache_path
    path = rug_cache_path(tape)
    try:
        known = json.loads(path.read_text()) if path.exists() else {}
        for m, fetches in getattr(feed, "_rc_history", {}).items():   # point in time: every report with its time
            entry = known.get(m)
            hist = list(entry["history"]) if isinstance(entry, dict) and "history" in entry else []
            have = {h["fetched_at"] for h in hist}
            hist += [{"fetched_at": round(t, 1), **f} for t, f in fetches if round(t, 1) not in have]
            known[m] = {"history": sorted(hist, key=lambda h: h["fetched_at"])}
        path.write_text(json.dumps(known))
    except (OSError, ValueError):
        pass


@dataclass
class Lane:
    """One rule set in a live session. Several lanes share one market feed: same tokens, same prices, same polls,
    so their results compare like for like (and the price APIs are polled once, not once per rule set)."""
    id: str
    name: str
    cfg: Config
    logger: Logger
    executor: object = None
    picks: object = None
    eng: "Engine | None" = None
    done: bool = False
    stats: dict | None = None
    snaps: list | None = None           # this lane's view of the last poll (run.prices picks the source)

    @property
    def state_dir(self) -> Path:
        return Path(self.cfg.live.state_dir)


async def run_live(cfg: Config, logger: Logger, stop: asyncio.Event | None = None, executor=None,
                   tape: Path | None = None, picks=None) -> dict:
    """Live market data. executor=None: paper fills. Otherwise a connected LiveExecutor (dry-run or real).

    tape: also record every poll's snapshots (JSONL) for offline tuning.
    picks: the console's Picks (token addresses you pasted), graded and maybe bought every poll.
    """
    return (await run_lanes([Lane("main", cfg.run.name, cfg, logger, executor, picks)], stop, tape))[0]


def _last_balance(log: Path) -> float | None:
    """The closed balance this lane's last session ended on, from its own logs: every fill logs one, and `start` the one a
    session began with. A session that logged neither (it crashed starting up) is passed over for the one before it."""
    name = log.name.rsplit("-", 2)[0]
    for path in sorted(log.parent.glob(f"{name}-*.jsonl"), reverse=True):
        if path == log:
            continue
        last = None
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"equity"' in line or '"start"' in line:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue                   # a line cut off by a crash
                    if e.get("e") in ("equity", "start") and e.get("balance") is not None:
                        last = e["balance"]
        if last is not None:
            return last
    return None


def _pause_end(e: dict) -> float | None:
    """When a logged pause ends, on its session's clock. A pause logged before this was added only gives its length in words."""
    if e.get("until") is not None:
        return e["until"]
    words = re.search(r"no entries for ([\d.]+)m", str(e.get("reason")))
    return e.get("t", 0.0) + float(words[1]) * 60 if words else None


def _last_trades(log: Path, keep: int) -> tuple[list[float], float]:
    """This lane's closed trades, oldest first, back through the last `keep` and its last win (so a losing streak comes back in
    full), and when the last pause it logged ends, from its own logs. A session logs any pause it carried on with, so reading
    back only that far still finds a pause that's running. An `episode` event is a hard boundary: a reset_on_halt lane's new
    life starts with no memory, so nothing before its last death is read. A log it needs but can't read stops the start: never
    a clean slate. Logged profits are rounded to the cent, so a trade that made under half a cent reads as no win: a pause can
    only fire sooner."""
    name = log.name.rsplit("-", 2)[0]
    trades, until = [], 0.0
    for path in sorted(log.parent.glob(f"{name}-*.jsonl"), reverse=True):
        if path == log:
            continue
        t0, here, file_until, died = _session_start(path), [], 0.0, False
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"exit"' in line or '"pause"' in line or '"episode"' in line:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue                   # a line cut off by a crash
                    if e.get("e") == "exit" and e.get("pnl_usd") is not None:
                        here.append(e["pnl_usd"])
                    elif e.get("e") == "pause" and t0 is not None and (end := _pause_end(e)) is not None:
                        file_until = max(file_until, t0 + end)
                    elif e.get("e") == "episode":
                        here, file_until, died = [], 0.0, True
        until = max(until, file_until)
        trades = here + trades
        if died or (len(trades) >= keep and max(trades, default=0) > 0):
            break
    first = max(len(trades) - keep, 0)
    while first > 0 and max(trades[first:]) <= 0:
        first -= 1
    return trades[first:], until


def _carried_balance(ln: Lane, account) -> float | None:
    """A paper lane carries on from the balance its last session ended on, so the balance stays in step with its daily and
    drawdown records, which carry on too. Real money and a funded dry run read their wallet. A session that sells up when it
    stops starts over, and so does a lane with no record yet (a new lane, or its state folder was cleared by hand)."""
    if (ln.cfg.run.trade == "real" or ln.cfg.live.on_stop != "keep" or getattr(ln.executor, "funded", False)
            or ln.logger.path is None or not account.path.exists()):
        return None
    last = _last_balance(ln.logger.path)
    return last if last and last > 0 else None


def _carried_memory(ln: Lane) -> tuple[list[float], float]:
    """What the pause rules remember, in every mode: the closed trades they count and when a pause they started ends. Real
    money reads its balance from the wallet, but restarting must never get it round a loss pause, and "the last 10 closed
    trades" doesn't stop at a session."""
    keep = max(ln.cfg.risk.rolling_trades, ln.cfg.risk.loss_streak)
    return _last_trades(ln.logger.path, keep) if keep and ln.logger.path is not None else ([], 0.0)


async def run_lanes(lanes: list[Lane], stop: asyncio.Event | None = None, tape: Path | None = None, feed=None,
                    watcher=None, stream=None) -> list[dict]:
    """Every lane steps on the same poll. STOP / FLATTEN files work per lane (in its state_dir); a lane that is
    flattened ends on its own while the others keep going. watcher: public Telegram channels ([telegram])."""
    from .feeds.live import LiveFeed
    cfg = lanes[0].cfg
    if len({ln.cfg.run.chain for ln in lanes}) > 1:
        raise ValueError("every lane on one feed must watch the same chain")
    solana = cfg.run.chain == "solana"
    feed = feed or LiveFeed(jupiter=True, chain=cfg.run.chain)
    sources = {ln.cfg.run.prices for ln in lanes}
    if sources - {"dexscreener", "jupiter"}:
        raise ValueError(f"run.prices must be dexscreener or jupiter, not {', '.join(sorted(sources - {'dexscreener', 'jupiter'}))}")
    if hasattr(feed, "sources"):
        feed.sources = sources
    if solana and hasattr(feed, "launch_rpc_url") and any(_wants_launch(ln.cfg) for ln in lanes):
        from .chain.rpc import rpc_url
        feed.launch_rpc_url = rpc_url(cfg.live.rpc_url)
    if solana and hasattr(feed, "pumpportal"):
        feed.pumpportal = cfg.run.pumpportal
    paid = (cfg.run.coingecko_per_day, cfg.run.coingecko_trades_per_day)
    if any(paid) and hasattr(feed, "use_coingecko") and not feed.use_coingecko(*paid):
        print("note: run.coingecko_per_day / coingecko_trades_per_day are set but there's no CoinGecko key "
              "(settings.json coingecko_api_key): GeckoTerminal's free tier only", flush=True)
    if watcher is None and solana and cfg.telegram.channels and cfg.telegram.mode != "off":   # the channels post Solana tokens
        from .feeds.telegram import TelegramWatcher
        watcher = TelegramWatcher(cfg.telegram.channels, cfg.telegram.every_s, lanes[0].state_dir / "telegram-seen.json")
    if stream is None and solana and cfg.run.chain_stream and feed_is_live(feed):
        try:
            from .chain.rpc import rpc_url
            from .feeds.stream import ChainStream
            stream = ChainStream(rpc_url(cfg.live.rpc_url))
        except ImportError:
            stream = None
    if stream is not None:
        stream.start()
    tape_fh = open(tape, "a", encoding="utf-8") if tape else None
    jtape_fh = open(tape.with_name("j" + tape.name), "a", encoding="utf-8") if tape and "jupiter" in sources else None
    t = time.time()
    for ln in lanes:
        eng = ln.eng = Engine(ln.cfg, feed, ln.logger, executor=ln.executor)
        eng.picks = ln.picks
        hist = ln.state_dir / "price-history.json"
        try:
            warm = eng.scanner.load(json.loads(hist.read_text()), t) if hist.exists() else 0
        except (OSError, ValueError):
            warm = 0
        if warm and isinstance(getattr(feed, "watch", None), dict):   # watch them again at once: after a restart the
            for m, pts in eng.scanner.history.items():               # rate-limited discovery lists can take minutes
                feed.watch.setdefault(m, pts[-1][0])
                if isinstance(getattr(feed, "found_by", None), dict):
                    feed.found_by.setdefault(m, "last session")
        if ln.executor is not None:
            eng.equity = Equity(ln.executor.start_equity)
            feed.track(p.mint for p in ln.executor.positions.values())
        from .agents.account import AccountRisk
        ex_state = getattr(ln.executor, "state_path", None)
        eng.account = AccountRisk(ex_state.with_name(ex_state.name.replace("positions-", "risk-")) if ex_state
                                  else ln.state_dir / "risk-paper.json", ln.cfg.risk.daily_loss_pct, ln.cfg.risk.max_drawdown_pct,
                                  ln.cfg.risk.daily_profit_stop_pct)
        carried = _carried_balance(ln, eng.account)
        if carried is not None:
            eng.equity = Equity(carried)
        eng.start(t, first=None if carried is None else ln.cfg.run.start_balance)
        for p in eng.exec.positions.values():
            if time.strftime("%Y-%m-%d", time.localtime(p.t_open)) == time.strftime("%Y-%m-%d", time.localtime(t)):
                eng.account.mark_traded(p.mint, p.t_open)       # bought earlier today: it counts as today's trade
            eng.emit("restore", t, id=p.id, sym=p.sym, mint=p.mint, usd=round(p.cost_open, 2), entry=p.entry_price,
                     opened=time.strftime("%H:%M:%S", time.localtime(p.t_open)), age_s=round(max(time.time() - p.t_open, 0)),
                     **_mcaps(p))
        if carried is not None:
            eng.emit("health", t, reason=f"balance carried on from the last session: ${carried:.2f}")
        eng.equity.earlier, until = _carried_memory(ln)
        if eng.equity.earlier:
            eng.emit("health", t, reason=f"the pause rules carried on with the last {len(eng.equity.earlier)} closed trades")
        if until > t:
            eng.paused_until = until
            eng.emit("pause", t, until=round(until - t, 1),
                     reason=f"carried on from the last session: no entries for {(until - t) / 60:.0f}m")
        if warm:
            eng.emit("health", t, reason=f"restored price history for {warm} tokens from the last session")
    end = t + cfg.run.night_hours * 3600 if cfg.run.night_hours > 0 else float("inf")
    snaps, n, last_poll = [], 0, None
    active = lambda: [ln for ln in lanes if not ln.done]
    while time.time() < end and not (stop and stop.is_set()) and active():
        t = time.time()
        gap = last_poll and t - last_poll > max(4 * cfg.run.tick_seconds, 120)
        for ln in active():
            if gap:
                ln.eng.emit("wake", t, reason=f"no polls for {(t - last_poll) / 60:.1f} min (computer asleep or "
                                              f"offline); re-checking every position now")
            if ln.executor is None:
                continue
            if (ln.state_dir / "FLATTEN").exists():
                ln.eng.emit("halt", t, reason="FLATTEN file found: closing everything")
                await _finish_lane(ln, ln.snaps or snaps, flatten=True)
                continue
            stop_file = (ln.state_dir / "STOP").exists()
            if stop_file != ln.eng.user_stop:
                ln.eng.user_stop = stop_file
                ln.eng.emit("halt" if stop_file else "resume", t,
                            reason="entries stopped (STOP): open positions are still managed" if stop_file
                            else "entries resumed (STOP removed)")
        last_poll = t
        if not active():
            break
        try:
            snaps = await asyncio.wait_for(feed.step(t), timeout=max(cfg.run.tick_seconds * 3, 45))
        except asyncio.TimeoutError:
            for ln in active():
                ln.eng.emit("feed", t, reason="market data poll timed out; skipped this tick")
            continue
        views = getattr(feed, "by_source", None) or {}
        for ln in active():
            ln.snaps = views.get(ln.cfg.run.prices, snaps)
            await ln.eng.step(t, ln.snaps)
            feed.track(p.mint for p in ln.eng.exec.positions.values())
        for fh, rows in ((tape_fh, snaps), (jtape_fh, views.get("jupiter", []))):   # jtape-*: the Jupiter view
            if fh:
                for s in rows:
                    fh.write(json.dumps({"t": round(t, 1), "mint": s.mint, "sym": s.sym, "p": s.price,
                                         "liq": round(s.liquidity_usd), "v5": round(s.vol_5m), "v1h": round(s.vol_1h),
                                         "b": s.buys_5m, "s": s.sells_5m, "age": round(s.age_min, 1),
                                         **({"org": round(s.organic_score, 1)} if s.organic_score is not None else {})}) + "\n")
                fh.flush()
        if watcher is not None and watcher.due(t):
            for post in await watcher.poll(t):
                _telegram_post(active(), t, post)
        n += 1
        every = cfg.live.reconcile_every_ticks
        for ln in active():
            eng = ln.eng
            if n % 4 == 1:                               # about once a minute, for the console's market card
                eng.emit("market", t, **eng.market_snapshot(ln.snaps or snaps))
            if n % every == 0:
                _save_history(eng, ln.state_dir / "price-history.json")
                if hasattr(feed, "health"):
                    eng.emit("health", t, **feed.health(), stream=stream.health() if stream is not None else None)
                if ln.executor is not None:
                    eng.emit("wallet", t, **await ln.executor.reconcile(eng.equity.closed))
        await _wait_fast(lanes, feed, stop, t + cfg.run.tick_seconds, cfg.run.fast_price_s, stream)
    if stream is not None:
        await stream.stop()
    for ln in active():
        await _finish_lane(ln, ln.snaps or snaps, flatten=ln.executor is None or ln.cfg.live.on_stop == "flatten"
                           or (ln.state_dir / "FLATTEN").exists())
    if jtape_fh:
        jtape_fh.close()
    if tape_fh:
        tape_fh.close()
        _save_rugcheck(feed, tape)
    if hasattr(feed, "close"):
        feed.close()
    return [ln.stats for ln in lanes]


def feed_is_live(feed) -> bool:
    from .feeds.live import LiveFeed
    return isinstance(feed, LiveFeed)


async def _wait_fast(lanes: list[Lane], feed, stop, until: float, every: float, stream=None) -> None:
    """Wait for the next poll. Meanwhile re-price open positions every `every` seconds, and at once (at most once a
    second) whenever the chain stream sees one of them trade."""
    last = 0.0
    while True:
        left = until - time.time()
        if left <= 0 or (stop and stop.is_set()):
            return
        held = sorted({p.mint for ln in lanes if not ln.done for p in ln.eng.exec.positions.values()})
        if stream is not None:
            stream.want(held)
        nap = min(left, every) if every > 0 else left
        woke = stream.changed if stream is not None and held else (stop or asyncio.Event())
        try:
            await asyncio.wait_for(woke.wait(), timeout=nap)
        except asyncio.TimeoutError:
            pass
        if stop and stop.is_set():
            return
        if stream is not None:
            stream.changed.clear()
            gap = last + 1.0 - time.time()
            if gap > 0:                                  # a busy token: at most one re-price a second
                await asyncio.sleep(min(gap, max(until - time.time(), 0)))
        if every <= 0 or not held or not hasattr(feed, "fast_prices") or time.time() >= until:
            continue
        last = time.time()
        try:
            prices = await asyncio.wait_for(feed.fast_prices(held), timeout=max(every, 5))
        except Exception:
            continue
        for ln in lanes:
            if not ln.done:
                await ln.eng.step_fast(time.time(), prices)


def _fresh(when: str | None, t: float, max_age_min: float) -> bool:
    """Was the post (ISO time from its page) made at most max_age_min before t? Unknown time: no."""
    try:
        return t - datetime.fromisoformat(when).timestamp() <= max_age_min * 60
    except (TypeError, ValueError):
        return False


def _telegram_post(lanes: list[Lane], t: float, post: dict) -> None:
    """Log a new channel post in every lane, and hand its tokens to each lane's picks."""
    for ln in lanes:
        ln.eng.emit("tg", t, channel=post["channel"], post=post["post"], url=post["url"], when=post["time"],
                    text=post["text"][:2000], cas=post["cas"][:10],
                    reason=f"@{post['channel']}: " + (post["text"].splitlines() or [""])[0][:200])
        tc = ln.cfg.telegram
        mode = tc.mode
        if mode == "buy" and tc.buy_from and post["channel"].lower() not in {c.lstrip("@").lower() for c in tc.buy_from}:
            mode = "check"
        if mode == "buy" and not _fresh(post.get("time"), t, tc.buy_max_age_min):
            mode = "check"
        if ln.picks is None or mode not in ("check", "buy"):
            continue
        for mint in post["cas"][:5]:
            if mint not in ln.picks.items and len(ln.picks.items) < 20:
                ln.picks.add(mint, mode)


async def _finish_lane(ln: Lane, snaps, flatten: bool) -> None:
    eng = ln.eng
    ln.stats = await eng.finish(time.time(), snaps, "session over · flat" if flatten else "session over · positions kept",
                                flatten=flatten)
    _save_history(eng, ln.state_dir / "price-history.json")
    if ln.executor is not None:
        ln.executor.save_state()
        eng.emit("wallet", time.time(), **await ln.executor.reconcile(eng.equity.closed))
        if (ln.state_dir / "FLATTEN").exists():        # one-shot: don't flatten the next session on start
            (ln.state_dir / "FLATTEN").replace(ln.state_dir / "FLATTEN.done")
    ln.done = True
