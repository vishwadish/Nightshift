"""The router's rules on 5-minute candles, with each pool's liquidity reconstructed and measured fill costs.

Liquidity: a graduated pool's LP is burned, so nothing is withdrawn and its reserves follow x * y = k, with k set by
the reserves the graduation put in (~206.9M tokens and ~85 SOL). At price p (in its quote currency) the quote reserve
is x = sqrt(k * p), and liquidity in dollars is 2 * x * (the quote's dollar price). Fees and rare deposits make it a
little bigger than that, so this errs low (stricter on the $30k floor).

Entries: the router's spike on candles (CANDLE_RULES); exits: the wild rules (pools under $133k at the signal) or the
quick rules, on the candles after the signal, the stop assumed first inside a candle. Costs: COSTS, measured from our
real and dry-run fills (29 Oct, 292 buys and 257 sells): per side, the larger of the pool fee and the measured slip.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field

FIVE = 300
WILD = {"stop": 30, "ladder": [[50, 0.33], [95, 0.5]], "trail": 30, "trail_after": 50.1, "limit_min": 240}
QUICK = {"stop": 30, "tp": 15, "trail": 30, "limit_min": 45}
# % per side, measured: median and the 75th percentile (a bad-but-ordinary fill). Entries pay "entry"; exits by reason
COSTS = {"median": {"entry": 0.7, "stop": 0.35, "time": 0.48, "target": 1.89, "trail": 0.48},
         "p75": {"entry": 1.75, "stop": 1.06, "time": 1.38, "target": 3.02, "trail": 1.38}}


@dataclass
class Rules:
    """One candidate. Everything but `name` defaults to the real-money profile's entry rules."""
    name: str
    spike: float = 2.0
    run_up_wild: float = 3.0
    run_up_quick: float = 10.0
    min_vol_usd: float = 3000.0      # the 5-minute volume floor standing in for the bot's 40 trades in 5 minutes
    min_vol10: float = 2.0           # "too calm to beat costs": % per 10 minutes
    min_age_min: float = 60.0
    min_liq: float = 30_000.0
    wild_max_liq: float = 133_000.0
    hours: str = ""                  # entries only in these local hours ("21-7")
    breadth_min: float = 0.0         # share of the sample's live pools up over 30 minutes
    sol_trend_min: float | None = None   # SOL's 4-hour return, %, at least this
    rolling: tuple | None = None     # (trades, loss % of equity, pause minutes): portfolio only
    extra: dict = field(default_factory=dict)


def liquidity(rows, token_reserve: float, quote_reserve: float, quote_usd) -> list[float]:
    """Dollar liquidity at each candle's close. The pool opened with token_reserve tokens and quote_reserve of its quote
    currency (read from the graduation itself, not the first trade: launches often dump or spike in their first
    seconds), so k = token_reserve * quote_reserve and at price p (in the quote) the quote reserve is sqrt(k * p)."""
    k = token_reserve * quote_reserve
    out = []
    for r in rows:
        q = quote_usd(r[0]) or 1.0
        out.append(2 * math.sqrt(max(k * r[4] / q, 0.0)) * q)
    return out


def price_fn(points: list[tuple[float, float]]):
    """[(t, usd)] sorted -> f(t): the latest price at or before t (the first one before the series starts)."""
    ts = [p[0] for p in points]

    def f(t):
        if not points:
            return None
        i = bisect.bisect_right(ts, t) - 1
        return points[max(i, 0)][1]
    return f


def in_hours(spec: str, t: float) -> bool:
    from .clock import in_hours as _ih                 # New York hours, fixed (not this computer's clock)
    return _ih(spec, t)


def signals(rows, liq, created: float, rules: Rules, sol_ret=None, breadth=None) -> list[dict]:
    """Every candle where the router would buy (before slots and per-token limits, which the portfolio applies)."""
    out = []
    for i in range(13, len(rows)):
        ts, o, h, lo, c, v = rows[i][:6]
        if ts - created < rules.min_age_min * 60 or c <= 0 or o <= 0 or v < rules.min_vol_usd or liq[i] < rules.min_liq:
            continue
        prev = [r[5] for r in rows[i - 12:i] if ts - r[0] <= 3600]
        if len(prev) < 6:
            continue
        avg = sum(prev) / 12                           # minutes with no trades count as zero volume
        if avg <= 0 or v < rules.spike * avg:
            continue
        wild = liq[i] < rules.wild_max_liq
        if (c / o - 1) * 100 > (rules.run_up_wild if wild else rules.run_up_quick):
            continue
        rets = [abs(rows[k][4] / rows[k - 1][4] - 1) for k in range(i - 2, i + 1) if rows[k - 1][4] > 0]
        vol10 = math.sqrt(sum(x * x for x in rets) / len(rets)) * math.sqrt(2) * 100 if rets else 0.0
        if vol10 < rules.min_vol10:
            continue
        if rules.hours and not in_hours(rules.hours, ts):
            continue
        if rules.sol_trend_min is not None and sol_ret is not None and (sol_ret(ts) or 0.0) < rules.sol_trend_min:
            continue
        if rules.breadth_min and breadth is not None:
            b = breadth(ts)
            if b is not None and b < rules.breadth_min:
                continue
        out.append({"i": i, "t": ts, "book": "wild" if wild else "quick", "liq": liq[i], "spike": v / avg})
    return out


def keep(sig: dict, rules: Rules, sol_ret=None, breadth=None) -> bool:
    """A base signal (found with the profile's entry rules) that this candidate's extra filters also take. Every
    candidate is the profile plus one filter, so signals and their exits are found once and filtered per candidate."""
    if sig["spike"] < rules.spike:
        return False
    if rules.hours and not in_hours(rules.hours, sig["t"]):
        return False
    if rules.sol_trend_min is not None and sol_ret is not None and (sol_ret(sig["t"]) or 0.0) < rules.sol_trend_min:
        return False
    if rules.breadth_min and breadth is not None:
        b = breadth(sig["t"])
        if b is not None and b < rules.breadth_min:
            return False
    return True


def limit_min(book: str) -> float:
    return (WILD if book == "wild" else QUICK)["limit_min"]


def exit_of(rows, i: int, book: str, liq: float, cost: dict) -> tuple[float, str, float] | None:
    """The trade bought at rows[i]'s close: (net % on cost, why it ended, exit time). None if the data ends first: the
    caller fetches more if the data was cut short, and counts a token that never traded again as a total loss."""
    rules = WILD if book == "wild" else QUICK
    fee = 1.1 if liq < 133_000 else 0.33
    side = lambda key: max(fee, cost[key]) / 100
    entry_mid = rows[i][4]
    entry = entry_mid * (1 + side("entry"))
    qty, cash = 1.0 / entry, 0.0                       # per $1 spent
    stop = entry * (1 - rules["stop"] / 100)
    high, trailing, steps = entry_mid, False, 0
    ladder, tp = rules.get("ladder") or [], rules.get("tp")
    t0 = rows[i][0]
    for j in range(i + 1, len(rows)):
        ts, o, h, lo, c = rows[j][:5]
        if (ts - t0) / 60 >= rules["limit_min"]:
            return (cash + qty * o * (1 - side("time")) - 1) * 100, "time", ts
        if lo <= stop:
            return (cash + qty * min(o, stop) * (1 - side("stop")) - 1) * 100, "stop", ts
        if trailing and lo <= high * (1 - rules["trail"] / 100):
            return (cash + qty * min(o, high * (1 - rules["trail"] / 100)) * (1 - side("trail")) - 1) * 100, "trail", ts
        if tp and h >= entry * (1 + tp / 100):
            return (cash + qty * max(o, entry * (1 + tp / 100)) * (1 - side("target")) - 1) * 100, "target", ts
        while steps < len(ladder) and h >= entry * (1 + ladder[steps][0] / 100):
            q = qty * ladder[steps][1]
            cash += q * entry * (1 + ladder[steps][0] / 100) * (1 - side("target"))
            qty -= q
            steps += 1
            stop = max(stop, entry * 1.02)
        high = max(high, h)
        if rules.get("trail_after") and high >= entry * (1 + rules["trail_after"] / 100):
            trailing = True
    return None
