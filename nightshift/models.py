"""Data passed between agents. Everything an agent decides becomes an Event."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Snapshot:
    """What we can observe about one trading pair at time t."""
    sym: str
    mint: str
    pair: str
    t: float                      # unix seconds (sim clock or wall clock)
    price: float                  # USD
    liquidity_usd: float
    vol_5m: float
    vol_1h: float
    buys_5m: int
    sells_5m: int
    age_min: float
    # safety observables; None = unknown (live feed fills these via RugCheck)
    lp_locked_pct: float | None = None
    lp_lock_days: float | None = None
    dev_wallet_pct: float | None = None
    dev_sold_pct_15m: float | None = None
    top10_pct: float | None = None
    mint_revoked: bool | None = None
    freeze_revoked: bool | None = None
    rugcheck_score: float | None = None
    danger_flags: list[str] = field(default_factory=list)
    risky_extensions: list[str] = field(default_factory=list)   # Token-2022 extensions that can trap a holder
    insider_pct: float | None = None   # % of supply held by detected insider networks
    holders: int | None = None
    rugged: bool | None = None
    decimals: int | None = None
    token_program: str | None = None
    fdv: float | None = None
    mcap: float | None = None          # market cap, $ (DexScreener marketCap, else fdv)
    organic_score: float | None = None  # Jupiter's 0-100 score of real (not bot) trading, for tokens on its lists
    safety_error: str | None = None   # live: the safety report couldn't be fetched (never trade blind)
    pool_fee_pct: float | None = None  # EVM (GoPlus): this pool's fee per swap, %. None = the paper fee model's
    buy_tax_pct: float | None = None   # EVM (GoPlus): the token's own tax on buys / sells, %
    sell_tax_pct: float | None = None
    # the launch's first 5 blocks (Helius, nightshift/feeds/launch.py): what the creator, the wallets that bought in a
    # block of 4+ buys (bundles) and the other early buyers (snipers) held when they were over, and what the bundles and
    # snipers still hold now (top 20 holders). None = not measured (not asked for, not a curve launch, or no data)
    launch_dev_pct: float | None = None
    launch_bundle_pct: float | None = None
    launch_sniper_pct: float | None = None
    bundle_held_pct: float | None = None
    sniper_held_pct: float | None = None
    # who is buying the spike (CoinGecko's last trades, run.coingecko_trades_per_day): distinct wallets, the biggest
    # buyer's share of buy volume, and the share bought by wallets that also sold (nightshift/feeds/coingecko.py)
    flow: dict | None = None
    # safety checks the data source can't answer, so they're not counted as unknown (e.g. GoPlus has no insider
    # networks; no live source reports dev selling; a token that didn't start on a curve has no launch to measure)
    na_checks: list[str] = field(default_factory=list)

    @property
    def buy_share(self) -> float | None:
        n = self.buys_5m + self.sells_5m
        return self.buys_5m / n if n else None

    @property
    def txns_5m(self) -> int:
        return self.buys_5m + self.sells_5m

    @property
    def vol_spike(self) -> float | None:
        """5m volume vs the trailing hour's average 5m bucket (DexScreener: m5 / (h1/12))."""
        if self.vol_1h <= 0:
            return None
        return self.vol_5m / (self.vol_1h / 12.0)


@dataclass
class Flag:
    snap: Snapshot
    kinds: list[str]              # "spike" | "new_pair" | "breakout" | "dip"
    reason: str                   # e.g. "spike 4.6× · buys 72% of flow"
    chip: str                     # short metric for the dashboard chip, e.g. "vol 7.8×"
    score: float                  # 0..1, used by conviction sizing
    vol_pct: float | None = None  # realised volatility over the stop horizon, % (None = not enough history)
    playbook: str = ""            # set by the engine's router when playbooks are on


@dataclass
class Verdict:
    passed: bool
    reason: str                   # first failure, or summary of what passed
    checks: list[tuple[str, bool, str]] = field(default_factory=list)


@dataclass
class SizeDecision:
    ok: bool
    usd: float = 0.0
    pct: float = 0.0
    reason: str = ""


@dataclass
class Position:
    id: int
    sym: str
    mint: str
    t_open: float
    entry_price: float            # average fill price incl. impact
    entry_mid: float              # pool price before our buy
    qty: float
    cost_usd: float               # cash spent incl. fees
    size_pct: float
    stop_price: float
    tp_price: float
    entry_vol_5m: float
    entry_liq: float
    entry_reason: str
    high: float = 0.0
    last_price: float = 0.0
    trailing: bool = False
    entry_fee: float = 0.0
    entry_slip_pct: float = 0.0
    stop_pct: float = 0.0         # stop distance used for this trade (R)
    trail_pct: float = 0.0
    cost_open: float = 0.0        # cost basis still held (drops after a partial exit)
    realized_usd: float = 0.0     # P&L already banked by partial exits
    fees_paid: float = 0.0        # all fees so far, both legs, partials included
    scaled: bool = False          # tp1 partial exit done
    steps: int = 0                # ladder steps sold so far
    playbook: str = ""            # the playbook whose exit rules manage it ("" = the session's rules)
    supply: float = 0.0           # market cap / price (0 = unknown): the console shows market caps, never traded on
    pool_fee_pct: float | None = None   # paper, EVM: the pool's own fee and the token's sell tax, from its safety report
    sell_tax_pct: float = 0.0
    # live only
    raw_qty: int = 0              # token amount in base units, as held on chain
    decimals: int = 0
    token_program: str = ""
    signatures: list[str] = field(default_factory=list)
    liq_low_polls: int = 0        # polls in a row with liquidity under the pull threshold (one can be a bad value)

    def __post_init__(self):
        if not self.cost_open:
            self.cost_open = self.cost_usd

    def mark_pnl_pct(self, price: float) -> float:
        return (price / self.entry_price - 1.0) * 100.0
