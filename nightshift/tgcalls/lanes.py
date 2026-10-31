"""Lanes B to E: the real engine and rules, with paper fills, each with its added checks. A Telegram post isn't confirmation in any of them: a called token just gets watched,
and only the normal scanner's own signal can start a trade.

The added checks sit in the rug check itself, for this lane only, without changing a line of the engine: they can only refuse, and each result is logged. The lanes share market
prices, and nothing else: each has its own engine, state, risk record and log.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..agents import Logger
from ..agents.rugcheck import RugChecker
from ..config import book_config, playbooks
from ..engine import Lane
from ..models import Verdict
from ..movers.lane import SavedPaperExecutor, assert_paper, assert_paper_lane, paper_config
from .config import TgCfg
from .facts import depth_checks, flow_checks, route_check

LANES = (("tg_b_rules", "B: existing rules", "b", ()), ("tg_c_flow", "C: + wallet flow", "c", ("flow",)),
         ("tg_d_depth", "D: + depth and crash", "d", ("depth",)), ("tg_e_combined", "E: flow, depth and crash", "e", ("flow", "depth")))


def quick_config(state_dir) -> object:
    """The real-money profile in paper mode, with only its quick playbook: the rules themselves come from config/playbooks.toml, so they can't drift."""
    cfg = paper_config(state_dir)
    entry = next(e for e in playbooks(cfg) if e["name"] == "quick")
    cfg.playbook, cfg.run.playbooks = [entry], ""
    assert_paper(cfg)
    return cfg


def exit_rules(cfg) -> dict:
    ec = book_config(cfg, cfg.playbook[0]).exec
    return {"stop_pct": ec.stop_pct, "target_pct": ec.take_profit_pct, "limit_min": ec.time_stop_min, "pull_pct": ec.liquidity_pull_exit_pct}


class GatedRugChecker(RugChecker):
    """The normal rug check, then a sell route and this lane's added checks. All of it is logged. Nothing here can turn a refusal into a pass."""

    def __init__(self, base: RugChecker, lane: str, gates: tuple, tg: TgCfg, facts, journal):
        super().__init__(base.cfg, enricher=base.enricher)
        self.lane, self.gates, self.tg, self.facts, self.journal = lane, gates, tg, facts, journal

    async def check(self, s) -> Verdict:
        v = await super().check(s)
        f = await self.facts.get(s)
        extra = route_check(f, self.tg)
        if "flow" in self.gates:
            extra += flow_checks(f, self.tg)
        if "depth" in self.gates:
            extra += depth_checks(f, self.tg)
        checks = list(v.checks) + extra
        failed = [d for _, ok, d in checks if not ok]
        out = Verdict(not failed, failed[0] if failed else v.reason, checks)
        self.journal({"e": "decision", "t": f.get("t"), "lane": self.lane, "mint": s.mint, "sym": s.sym, "passed": out.passed, "reason": out.reason, "failed": failed,
                      "missing": [d for _, ok, d in extra if not ok and d.startswith("missing")], "facts": f})
        return out


@dataclass
class GatedLane(Lane):
    """A lane whose engine gets its checks the moment run_lanes creates it."""
    gates: tuple = ()
    tg: TgCfg | None = None
    facts: object = None
    journal: object = None

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value)
        if name == "eng" and value is not None:
            value.rug = GatedRugChecker(value.rug, self.id, self.gates, self.tg, self.facts, self.journal)
            for b in value.books:
                b.rug = GatedRugChecker(b.rug, self.id, self.gates, self.tg, self.facts, self.journal)


def build_lanes(tg: TgCfg, stamp: str, facts, journal) -> list[GatedLane]:
    out = []
    for lane_id, name, suffix, gates in LANES:
        state = f"{tg.state_path}-{suffix}"
        c = quick_config(state)
        ln = GatedLane(lane_id, name, c, Logger(tg.log_path / f"{lane_id}-{stamp}.jsonl"), SavedPaperExecutor(c.exec, state, c.run.start_balance), None, gates=gates, tg=tg, facts=facts, journal=journal)
        assert_paper_lane(ln)
        out.append(ln)
    return out
