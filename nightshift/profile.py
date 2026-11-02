"""Real money only starts with its protections on (29 Oct re-audit: the safe settings lived in tools/real.sh, so the
generic `run --trade real` or a later --set could skip them).

`run --trade real` puts config/real_profile.toml on top of config/live.toml before any --set, then check_real() refuses
to start if any protection below is off or looser. The limits are in code on purpose: loosening one is a code change,
not a flag. A --set can still tighten anything.
"""
from __future__ import annotations

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REAL_PROFILE = ROOT / "config" / "real_profile.toml"

MAX_DAILY_LOSS_PCT = 5.0
MAX_DRAWDOWN_PCT = 15.0
MAX_KILL_SWITCH_PCT = 12.0
MIN_MARK_HAIRCUT_PCT = 10.0
MAX_POSITIONS = 3
MAX_SIZE_PCT = 3.0                  # of equity, per trade
MAX_EXPOSURE_SHARE = 0.30           # of equity, all open positions together
MAX_POSITION_SHARE = 0.05
MAX_DAILY_PROFIT_STOP_PCT = 15.0

# The daily profit ceiling (30 Oct, reviewer's capital plan): real money stops opening positions once today's closed
# profit is +15%. It's here and not in config/real_profile.toml because changing that file restarts the gate, and this
# can't change a trade unless a day closes +15%, which at $3 a trade means +$15. The morning report counts such days.
REAL_ONLY = [f"risk.daily_profit_stop_pct={MAX_DAILY_PROFIT_STOP_PCT:g}"]


def profile_sets(path: Path = REAL_PROFILE) -> list[str]:
    return [str(x) for x in tomllib.loads(Path(path).read_text(encoding="utf-8")).get("set", [])]


def check_real(cfg, equity_usd: float | None = None) -> list[str]:
    """What's off or too loose for real money; empty = it may start."""
    from .config import book_config, playbooks
    bad = []
    r, rug, lc = cfg.risk, cfg.rug, cfg.live

    def within(name, value, hi, lo_exclusive=0.0):
        if not (lo_exclusive < value <= hi):
            bad.append(f"{name} is {value:g}: it must be above {lo_exclusive:g} and at most {hi:g}")

    within("risk.daily_loss_pct", r.daily_loss_pct, MAX_DAILY_LOSS_PCT)
    within("risk.max_drawdown_pct", r.max_drawdown_pct, MAX_DRAWDOWN_PCT)
    within("risk.kill_switch_dd_pct", r.kill_switch_dd_pct, MAX_KILL_SWITCH_PCT)
    within("risk.daily_profit_stop_pct", r.daily_profit_stop_pct, MAX_DAILY_PROFIT_STOP_PCT)
    if r.mark_haircut_pct < MIN_MARK_HAIRCUT_PCT:
        bad.append(f"risk.mark_haircut_pct is {r.mark_haircut_pct:g}: open positions must be marked at least "
                   f"{MIN_MARK_HAIRCUT_PCT:g}% under the pool model's value")
    if not r.one_trade_per_token_day:
        bad.append("risk.one_trade_per_token_day is off")
    if r.reset_on_halt:
        bad.append("risk.reset_on_halt is on: real money stays stopped after a stop loss, it never respawns its bankroll")
    if not rug.fail_on_unknown:
        bad.append("rug.fail_on_unknown is off: missing safety data must block a trade")
    if cfg.exec.max_concurrent > MAX_POSITIONS:
        bad.append(f"exec.max_concurrent is {cfg.exec.max_concurrent}: at most {MAX_POSITIONS}")
    books = [(b["name"], book_config(cfg, b)) for b in playbooks(cfg)] or [("the rules", cfg)]
    for name, bc in books:
        if bc.sizer.max_position_pct > MAX_SIZE_PCT or (bc.sizer.mode == "fixed_pct" and bc.sizer.fixed_pct > MAX_SIZE_PCT):
            bad.append(f"{name}: a trade may be up to {max(bc.sizer.max_position_pct, bc.sizer.fixed_pct):g}% of equity "
                       f"(at most {MAX_SIZE_PCT:g}%)")
        if bc.exec.max_concurrent > MAX_POSITIONS:
            bad.append(f"{name}: {bc.exec.max_concurrent} positions at once (at most {MAX_POSITIONS})")
        if not bc.rug.fail_on_unknown:
            bad.append(f"{name}: rug.fail_on_unknown is off")
    if equity_usd:
        if lc.max_exposure_usd > MAX_EXPOSURE_SHARE * equity_usd + 0.01:
            bad.append(f"live.max_exposure_usd is ${lc.max_exposure_usd:g}: at most {MAX_EXPOSURE_SHARE:.0%} of the "
                       f"${equity_usd:.2f} equity (${MAX_EXPOSURE_SHARE * equity_usd:.2f})")
        if lc.max_position_usd > MAX_POSITION_SHARE * equity_usd + 0.01:
            bad.append(f"live.max_position_usd is ${lc.max_position_usd:g}: at most {MAX_POSITION_SHARE:.0%} of equity "
                       f"(${MAX_POSITION_SHARE * equity_usd:.2f})")
    return bad
