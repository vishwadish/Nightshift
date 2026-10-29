"""Agent 2: RUG CHECK. Filters suspicious tokens. Nothing executes before a pass.

Checks run in order and the first failure becomes the logged reason, e.g.
"LP locked 2h only", "dev wallet 31%", "dev sold 40% in 15m".
"""
from __future__ import annotations

from ..config import RugCfg
from ..models import Snapshot, Verdict


def _fmt_days(days: float) -> str:
    if days >= 3650:
        return "burned"
    if days < 1:
        return f"{days * 24:.0f}h"
    return f"{days:.0f}d"


class RugChecker:
    name = "rugcheck"

    def __init__(self, cfg: RugCfg, enricher=None):
        self.cfg = cfg
        self.enricher = enricher   # async callable(snapshot) -> snapshot with safety fields (live feed)
        self.filtered = 0
        self.passed = 0

    async def check(self, s: Snapshot) -> Verdict:
        if self.enricher is not None:
            s = await self.enricher(s)
        v = self.evaluate(s)
        if v.passed:
            self.passed += 1
        else:
            self.filtered += 1
        return v

    def evaluate(self, s: Snapshot) -> Verdict:
        c = self.cfg
        checks: list[tuple[str, bool, str]] = []
        if s.safety_error:
            return Verdict(False, f"safety data unavailable: {s.safety_error}",
                           [("safety data", False, s.safety_error)])

        def unknown(name: str) -> bool:
            if name in s.na_checks:                       # the data source can't answer it: not a missing value
                return False
            checks.append((name, not c.fail_on_unknown, f"{name} unknown"))
            return c.fail_on_unknown

        # liquidity
        checks.append(("liquidity", s.liquidity_usd >= c.min_liquidity_usd, f"liquidity ${s.liquidity_usd / 1000:.1f}k"))

        # authorities
        if c.require_mint_revoked:
            if s.mint_revoked is None:
                unknown("mint authority")
            else:
                checks.append(("mint authority", s.mint_revoked, "mint authority still enabled"))
        if c.require_freeze_revoked:
            if s.freeze_revoked is None:
                unknown("freeze authority")
            else:
                checks.append(("freeze authority", s.freeze_revoked, "freeze authority still enabled"))

        # LP lock
        if s.lp_locked_pct is None:
            unknown("LP lock")
        else:
            checks.append(("LP lock %", s.lp_locked_pct >= c.min_lp_locked_pct,
                           "LP not locked" if s.lp_locked_pct < 0.5 else f"LP only {s.lp_locked_pct:.0f}% locked"))
            if s.lp_lock_days is not None:
                checks.append(("LP lock time", s.lp_lock_days >= c.min_lp_lock_days,
                               f"LP locked {_fmt_days(s.lp_lock_days)} only"))
            elif c.min_lp_lock_days:
                unknown("LP lock time")

        # dev wallet + dev selling
        if s.dev_wallet_pct is None:
            unknown("dev wallet")
        else:
            checks.append(("dev wallet", s.dev_wallet_pct <= c.max_dev_wallet_pct, f"dev wallet {s.dev_wallet_pct:.0f}%"))
        if s.dev_sold_pct_15m is not None:
            checks.append(("dev selling", s.dev_sold_pct_15m <= c.max_dev_sold_pct_15m,
                           f"dev sold {s.dev_sold_pct_15m:.0f}% in 15m"))
        else:
            unknown("dev selling")

        # concentration
        if s.top10_pct is not None:
            checks.append(("top-10 holders", s.top10_pct <= c.max_top10_pct, f"top 10 wallets hold {s.top10_pct:.0f}%"))
        else:
            unknown("top-10 holders")

        # Token-2022 traps, insiders, holder count, RugCheck verdict (live feed only)
        if c.fail_if_rugged and s.rugged:
            checks.append(("rugged", False, "rugcheck: rugged"))
        elif c.fail_if_rugged and s.rugged is None:
            unknown("rugged")
        if c.fail_on_risky_extensions and s.risky_extensions:
            checks.append(("token extension", False, f"token-2022 {s.risky_extensions[0]}"))
        if s.insider_pct is not None:
            checks.append(("insiders", s.insider_pct <= c.max_insider_pct, f"insider networks hold {s.insider_pct:.0f}%"))
        elif c.max_insider_pct < 100:
            unknown("insiders")
        if c.min_holders and s.holders is not None:
            checks.append(("holders", s.holders >= c.min_holders, f"only {s.holders} holders"))
        elif c.min_holders:
            unknown("holders")

        # launch: what bundles, the creator and snipers held after the first 5 blocks (only when asked for)
        for name, limit, val, text in (("launch bundles", c.max_launch_bundle_pct, s.launch_bundle_pct, "bundled wallets held {:.0f}% at launch"),
                                        ("creator's launch buy", c.max_launch_dev_pct, s.launch_dev_pct, "creator bought {:.0f}% at launch"),
                                        ("launch snipers", c.max_launch_sniper_pct, s.launch_sniper_pct, "snipers held {:.0f}% at launch")):
            if limit and val is not None:
                checks.append((name, val <= limit, text.format(val)))
            elif limit:
                unknown(name)

        # RugCheck.xyz score + danger flags (live feed only)
        if s.rugcheck_score is not None:
            checks.append(("rugcheck score", s.rugcheck_score <= c.max_rugcheck_score, f"rugcheck score {s.rugcheck_score:.0f}"))
        elif c.max_rugcheck_score < 100:
            unknown("rugcheck score")
        if c.fail_on_danger_flags and s.danger_flags:
            checks.append(("rugcheck danger flag", False, f"rugcheck: {s.danger_flags[0].lower()}"))

        failed = [detail for _, ok, detail in checks if not ok]
        if failed:
            return Verdict(False, failed[0], checks)

        summary = []
        if s.lp_locked_pct is not None:
            if s.lp_lock_days is not None and s.lp_lock_days >= 3650:
                summary.append(f"LP {s.lp_locked_pct:.0f}% burned")
            else:
                lock = f" {_fmt_days(s.lp_lock_days)}" if s.lp_lock_days is not None else ""
                summary.append(f"LP {s.lp_locked_pct:.0f}% locked{lock}")
        if s.dev_wallet_pct is not None:
            summary.append(f"dev wallet {s.dev_wallet_pct:.0f}%")
        if (c.max_launch_bundle_pct or c.max_launch_dev_pct or c.max_launch_sniper_pct) and s.launch_bundle_pct is not None:
            summary.append(f"launch: bundles {s.launch_bundle_pct:.0f}%, creator {s.launch_dev_pct:.0f}%")
        return Verdict(True, " · ".join(summary) or "all checks passed", checks)
