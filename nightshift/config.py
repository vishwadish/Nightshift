"""Configuration: plain dataclasses, loadable from TOML (stdlib tomllib)."""
from __future__ import annotations

import copy
import json
import tomllib
from dataclasses import dataclass, field, fields, is_dataclass, asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class ScannerCfg:
    min_vol_spike: float = 3.0          # 5m volume vs trailing-hour average 5m volume
    spike_min_buy_share: float = 0.55   # a spike only counts if buyers lead
    min_buy_share: float = 0.65         # buys / (buys + sells) over 5m, for new-pair signal
    min_txns_5m: int = 20               # ignore buy-share on thin flow
    new_pair_max_age_min: float = 10.0
    breakout_lookback_min: float = 60.0
    breakout_min_history_min: float = 30.0
    breakout_min_spike: float = 1.5
    min_liquidity_usd: float = 15_000
    max_flags_per_tick: int = 4
    reflag_cooldown_min: float = 20.0   # don't re-flag a token we just looked at
    enable_new_pair: bool = True        # the "new pair + buy share" signal (sniper-dominated on live markets)
    min_age_min: float = 0.0            # ignore pairs younger than this for every signal
    vol_window_min: float = 15.0        # realised-volatility lookback for adaptive stops
    vol_horizon_min: float = 10.0       # stops are sized for this holding horizon
    require_vol: bool = False           # don't trade a token until we've measured its volatility
    max_entry_vol_pct: float = 0.0      # 0 = off; skip tokens noisier than this (any stop would sit inside the noise)
    min_entry_vol_pct: float = 0.0      # 0 = off; skip tokens too calm to beat round-trip costs (stablecoins, LSTs)
    enable_breakout: bool = True        # price over its 1h high on rising volume
    max_run_up_pct: float = 0.0         # 0 = off; ignore a spike if price already rose more than this over
    run_up_window_min: float = 5.0      # ...this window (volume leads price: buy before the move, not after)
    max_drop_pct: float = 0.0           # 0 = off; skip any signal in a token already down more than this over
    trend_window_min: float = 60.0      # ...this window (a falling knife: such tokens kept falling, see README)
    enable_dip: bool = False            # buy a sharp drop in a token that's already down on the hour
    dip_min_pct: float = 6.0            # price at least this far under its dip_window_min high
    dip_window_min: float = 10.0
    dip_trend_min: float = 60.0         # ...and no higher than it was this long ago (a flush, not a pullback in a run)
    dip_min_buy_share: float = 0.0      # 0 = off; buyers' share of 5m flow on the dipping poll


@dataclass
class RugCfg:
    min_liquidity_usd: float = 15_000
    min_lp_locked_pct: float = 80.0
    min_lp_lock_days: float = 30.0      # only enforced when lock duration is known
    max_dev_wallet_pct: float = 5.0
    max_dev_sold_pct_15m: float = 10.0
    max_top10_pct: float = 35.0
    require_mint_revoked: bool = True
    require_freeze_revoked: bool = True
    max_rugcheck_score: float = 50.0    # RugCheck score_normalised (0-100, higher = riskier)
    fail_on_danger_flags: bool = True   # any RugCheck risk with level == "danger"
    fail_on_unknown: bool = True        # unknown LP lock / dev % / authorities => filter
    fail_on_risky_extensions: bool = True  # Token-2022: changeable transfer fee, permanent delegate, hook, pausable...
    fail_if_rugged: bool = True         # RugCheck "rugged" verdict
    max_insider_pct: float = 100.0      # % of supply held by RugCheck-detected insider networks
    min_holders: int = 0
    # launch checks (Solana; Helius reads the token's first trades): % of supply held when its first 5 blocks were
    # over by wallets that bought in a block of 4+ buys (bundles), by the creator, and by the other early buyers
    # (snipers). 0 = off. On the 36 tokens traded 28-29 Oct, bundles <= 20% and creator <= 10% kept 16 tokens
    # averaging +1.3% a trade and refused 20 averaging -7.7% (in hindsight: a paper lane has to confirm it)
    max_launch_bundle_pct: float = 0.0
    max_launch_dev_pct: float = 0.0
    max_launch_sniper_pct: float = 0.0


@dataclass
class SizerCfg:
    mode: str = "risk"                  # "risk" | "fixed_pct" | "conviction"
    risk_per_trade_pct: float = 1.0     # % of equity lost if the stop is hit
    fixed_pct: float = 10.0
    conviction_min_pct: float = 24.0    # used by the grok_clone preset
    conviction_max_pct: float = 44.0
    max_position_pct: float = 10.0
    max_pool_impact_pct: float = 1.0    # never buy so much that we move the pool more than this
    min_ticket_usd: float = 2.0


@dataclass
class ExecCfg:
    slippage_cap_pct: float = 2.0
    dex_fee_pct: float = 0.25           # per leg (Raydium / PumpSwap style constant-product pools)
    dex_fee_tiers: list = field(default_factory=list)   # paper only: [[min pool liquidity $, % per leg], ...] by
                                        # pool size, e.g. [[0, 1.1], [133000, 0.33], [1000000, 0.1]]; empty = dex_fee_pct
    network_fee_usd: float = 0.02       # per transaction: base + priority fee
    stop_pct: float = 8.0
    take_profit_r: float = 2.5          # take profit at R x stop distance
    take_profit_pct: float = 0.0        # 0 = off; else sell everything at this % gain instead (e.g. 30)
    trail_after_r: float = 1.0          # start trailing once up 1R
    trail_pct: float = 10.0
    time_stop_min: float = 60.0
    volume_fade_exit: float = 0.40      # exit if 5m volume < 40% of entry-time 5m volume
    min_hold_min: float = 5.0
    liquidity_pull_exit_pct: float = 50.0  # liquidity down >50% since entry => get out
    max_concurrent: int = 3
    cooldown_min: float = 60.0          # after exiting a token, leave it alone
    latency_ticks: int = 1              # orders decided on tick t fill at tick t+1 prices (0 = instant)
    max_chase_pct: float = 5.0          # skip the entry if price ran more than this before the fill
    vanish_grace_ticks: int = 0         # live: a pair must be missing from this many healthy polls before the
                                        # executor asks "pulled?" (which then needs 2 polls in a row). A failed
                                        # price call or a poll that lost most tokens is a gap and never counts
    # volatility-adaptive stop: stop = clamp(stop_vol_mult x sigma(horizon), min, max); stop_pct when sigma unknown
    stop_mode: str = "fixed"            # "fixed" | "vol"
    stop_vol_mult: float = 2.0
    stop_min_pct: float = 8.0
    stop_max_pct: float = 25.0
    # scale out: sell tp1_fraction at tp1_r, then move the stop to breakeven + be_buffer_pct
    tp1_r: float = 0.0                  # 0 = off
    tp1_fraction: float = 0.5
    # scale out in steps: [[gain %, share of what's still held], ...], e.g. [[50, 0.33], [95, 0.5]] sells a third at
    # +50% (the stake back, on a $10 buy) and half the rest at +95%; the rest rides the trailing stop. After the first
    # step the stop moves to breakeven + be_buffer_pct. Empty = off (use tp1_r instead, not both)
    ladder: list = field(default_factory=list)
    be_buffer_pct: float = 1.0
    trail_vol_mult: float = 0.0         # 0 = fixed trail_pct; else trail = clamp(mult x sigma, trail_pct, stop_max_pct)
    flat_time_stop_min: float = 0.0     # 0 = off; exit if held this long and still below flat_min_r
    flat_min_r: float = 0.5
    # confirmation entry: don't buy the signal poll itself. Arm it, then buy once the price has held for
    # confirm_polls polls (never more than confirm_max_dip_pct under the signal price, and not falling on
    # the buying poll). Cancel if it dips further or nothing confirms within confirm_window_polls.
    confirm_polls: int = 0              # 0 = off: buy on the signal
    confirm_max_dip_pct: float = 2.0
    confirm_window_polls: int = 6


@dataclass
class RiskCfg:
    kill_switch_dd_pct: float = 15.0    # stop opening trades if closed equity < start * (1 - x)
    max_trades_per_hour: int = 12
    loss_streak: int = 0                # 0 = off; after N losses in a row, pause entries...
    loss_streak_pause_min: float = 60.0  # ...for this long
    # market breadth: no new longs while too few liquid tokens are up over the window (risk-off market)
    breadth_min_up: float = 0.0         # 0 = off; e.g. 0.45 = need 45% of liquid tokens up over the window
    breadth_window_min: float = 30.0
    breadth_min_tokens: int = 8         # below this many measurable tokens, breadth is unknown (no veto)
    # account-level limits that a restart can't reset (nightshift/agents/account.py), on marked equity: closed equity
    # plus what open positions would fetch now. 0 / false = off
    daily_loss_pct: float = 0.0         # no new entries for the rest of the local day below today's start - x%
    max_drawdown_pct: float = 0.0       # locked (until reset by hand) below the account's high-water mark - x%
    daily_profit_stop_pct: float = 0.0  # no new entries for the rest of the local day once today's closed profit is x%
                                        # of today's start: a ceiling on a good day, never a target
    mark_haircut_pct: float = 0.0       # open positions count at this much under the pool model's sale value, for
                                        # the kill switch and the account limits (the model can be stale or kind)
    reset_on_halt: bool = False         # paper research lanes only (2 Nov): the kill switch or drawdown lock ends a
                                        # "life" instead of parking the lane for days collecting no data: what's open
                                        # is sold, the life's totals are logged (an `episode` event), and the lane
                                        # starts again on a fresh bankroll. Deaths count in the report, so a strategy
                                        # can't look good by respawning. Refused on real money and the profile lanes
    # rolling pause, fixed before any result (29 Oct): when the last rolling_trades closed trades together lost more
    # than rolling_loss_pct of equity, no new entries for rolling_pause_min. 0 = off. Different from loss_streak
    # (N losses in a row): a few big losses mixed with small wins still trip it
    rolling_trades: int = 0
    rolling_loss_pct: float = 3.0
    rolling_pause_min: float = 360.0
    one_trade_per_token_day: bool = False   # one entry per token per local day: in the first real day, repeat trades
                                        # in the same token lost $13.04 over 8 trades with 1 winner (29 Oct audit)
    entry_hours: str = ""               # new entries only in these hours of this computer's clock, "21-7" = 21:00 to
                                        # 07:00 (exits always run). Empty = any time. Per playbook works too. On 30 days
                                        # of candles (29 Oct) the wild rules made +0.27% a trade 21-07 Eastern, -1.84%
                                        # in the day; the quick rules lost ~1% at every hour


def in_hours(spec: str, t: float) -> bool:
    """Is unix time t inside "start-end" (local hours, may wrap past midnight)? Empty spec = always."""
    import time as _time
    if not spec:
        return True
    a, _, b = str(spec).partition("-")
    start, end = int(a), int(b)
    if not (0 <= start <= 23 and 0 <= end <= 24) or start == end:
        raise ValueError(f"risk.entry_hours must look like 21-7 (local hours), not {spec!r}")
    h = _time.localtime(t).tm_hour
    return start <= h < end if start < end else (h >= start or h < end)


@dataclass
class LiveCfg:
    """Real order routing (Jupiter Swap API v2). Only read when trading with --trade dry-run|real."""
    base: str = "USDC"                  # what the bot trades from and back into: "USDC" or "SOL"
    keystore: str = "~/.config/nightshift/wallet.json"
    rpc_url: str = "https://api.mainnet-beta.solana.com"   # NIGHTSHIFT_RPC_URL or ~/.config/nightshift/settings.json override
    rpc_rpm: int = 0                    # 0 = auto: 100/min public endpoint, 300/min private (Helius Free: 600/min)
    jupiter_url: str = "https://api.jup.ag/swap/v2"
    jupiter_rpm: int = 0                # 0 = auto (28/min keyless, 55/min with a Free key); set for paid plans
    sol_reserve: float = 0.05           # never trade below this much SOL (fees + token account rent)
    max_position_usd: float = 25.0      # hard cap per position, whatever the sizer says
    max_exposure_usd: float = 60.0      # hard cap on all open positions together
    buy_slippage_bps: int = 300
    sell_slippage_bps: int = 500
    emergency_slippage_bps: int = 2500  # liquidity pulled / pair vanished: get out
    exit_retries: int = 3               # each retry widens slippage toward emergency_slippage_bps
    priority_fee_cap_lamports: int = 300_000
    simulate_before_sign: bool = True   # simulate every swap and check our balances only move as expected
    max_sol_per_tx: float = 0.01        # guard: SOL a single swap may spend (fees + rent)
    sellability_check: bool = True      # quote the exit before buying (honeypot guard)
    max_roundtrip_loss_pct: float = 4.0
    reclaim_rent: bool = True           # close emptied token accounts (~0.002 SOL back each)
    max_failures: int = 3               # consecutive failed swaps => stop opening trades
    reconcile_every_ticks: int = 20
    state_dir: str = "state"
    on_stop: str = "flatten"            # "flatten" | "keep" open positions when the session ends


@dataclass
class RunCfg:
    name: str = "nightshift"
    start_balance: float = 44.82
    feed: str = "sim"                   # "sim" | "live"
    seed: int = 7
    night_start: str = "23:00"
    night_hours: float = 8.0
    tick_seconds: float = 30.0          # sim-time per tick (live: poll interval)
    speed: float = 0.0                  # sim only: 0 = as fast as possible, N = N x real time
    log_dir: str = "logs"
    trade: str = "paper"                # "paper" | "dry-run" (real quotes, nothing sent) | "real"
    keep_awake: bool = True             # live runs on macOS: stop the Mac sleeping (caffeinate) while the bot runs
    fast_price_s: float = 3.0           # live: between polls, re-price open positions from Jupiter this often so
                                        # stops and targets fire within seconds (DexScreener's price for a pair is
                                        # often 45-90 s old). 0 = off
    chain_stream: bool = True           # live: follow the held tokens' transactions as they land (Helius WebSocket) and
                                        # re-price at once, not at the next 3 s re-price
    prices: str = "dexscreener"         # live: where the watched tokens' price, volume and buy/sell counts come from
                                        # each poll. "jupiter": Jupiter's token stats (15 s fresh against DexScreener's
                                        # 35 s; 30 s earlier on 126 of 131 moves, 29 Oct), with liquidity and pool age
                                        # still from DexScreener so the dollar thresholds mean the same
    pumpportal: bool = False            # live, Solana: also watch every pump.fun graduation the moment it happens
                                        # (PumpPortal's free websocket), not only once a discovery list shows it
    coingecko_per_day: int = 0          # live: when GeckoTerminal's free tier refuses a discovery call, ask CoinGecko's
                                        # paid API (your key) instead, up to this many calls a day. 0 = never
    coingecko_trades_per_day: int = 0   # live: for each flagged token, read who is buying it (distinct wallets, the
                                        # biggest buyer's share) from CoinGecko's last trades, up to this many a day.
                                        # Logged with every safety decision; no rule uses it yet. 0 = off
    chain: str = "solana"               # live: which chain's market to watch: solana, ethereum, base or bsc. Only
                                        # Solana can trade for real; the others are paper trading (GoPlus for safety)
    playbook_override: list = field(default_factory=list)   # SECTION.KEY=VALUE items applied to every playbook after
                                        # its own `set`: one place to cap size and slots for all of them (real money)
    playbooks: str = ""                 # a TOML file of [[playbook]] entries: one wallet, the rules picked per token
                                        # (see config/playbooks.toml). Empty = one set of rules for every token


@dataclass
class TelegramCfg:
    channels: list = field(default_factory=list)   # public channel handles, e.g. ["inside_calls"] (t.me/s/<handle>)
    mode: str = "check"                 # each token posted -> Your picks: "check" (graded, never bought), "buy", "off"
    buy_from: list = field(default_factory=list)   # with mode "buy": only these channels' tokens are bought (the
                                        # rest are checks). Empty = every channel
    every_s: float = 120.0              # read each channel this often
    buy_max_age_min: float = 10.0       # with mode "buy": a post older than this is only checked (a restart re-reads
                                        # the latest posts; a call's edge is gone within minutes)


@dataclass
class Config:
    run: RunCfg = field(default_factory=RunCfg)
    scanner: ScannerCfg = field(default_factory=ScannerCfg)
    rug: RugCfg = field(default_factory=RugCfg)
    sizer: SizerCfg = field(default_factory=SizerCfg)
    exec: ExecCfg = field(default_factory=ExecCfg)
    risk: RiskCfg = field(default_factory=RiskCfg)
    live: LiveCfg = field(default_factory=LiveCfg)
    telegram: TelegramCfg = field(default_factory=TelegramCfg)
    playbook: list = field(default_factory=list)   # [[playbook]] entries, inline or loaded from run.playbooks

    def to_dict(self) -> dict:
        return asdict(self)


def _apply(obj, data: dict, path: str = "") -> None:
    known = {f.name: f for f in fields(obj)}
    for key, value in data.items():
        if key not in known:
            raise ValueError(f"unknown config key: {path}{key}")
        current = getattr(obj, key)
        if is_dataclass(current):
            if not isinstance(value, dict):
                raise ValueError(f"{path}{key} must be a table")
            _apply(current, value, f"{path}{key}.")
        else:
            # coerce ints written as floats etc. to the declared default's type
            typ = type(current)
            if typ is bool and not isinstance(value, bool):
                raise ValueError(f"{path}{key} must be true/false")
            setattr(obj, key, typ(value) if typ in (int, float) else value)


def load_config(path: str | Path | None = None, overrides: dict | None = None) -> Config:
    cfg = Config()
    if path:
        with open(path, "rb") as fh:
            _apply(cfg, tomllib.load(fh))
    if overrides:
        _apply(cfg, overrides)
    return cfg


def parse_set(items: list[str]) -> dict:
    """['exec.tp1_r=1.5', 'scanner.enable_new_pair=false'] -> nested override dict."""
    out: dict = {}
    for item in items:
        key, _, raw = item.partition("=")
        section, _, name = key.strip().partition(".")
        if not name:
            raise SystemExit(f"--set expects section.key=value, got {item!r}")
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        out.setdefault(section, {})[name] = value
    return out


MATCH_KEYS = {"min_liq", "max_liq", "min_age_h", "max_age_h", "min_vol", "max_vol", "vol_known", "min_flow", "max_flow"}


def playbooks(cfg: Config) -> list[dict]:
    """The [[playbook]] entries: inline, else from the run.playbooks file. Checked: unique names, known match keys."""
    entries = cfg.playbook
    if not entries and cfg.run.playbooks:
        path = Path(cfg.run.playbooks)
        path = path if path.is_absolute() else ROOT / path
        entries = tomllib.loads(path.read_text(encoding="utf-8")).get("playbook", [])
    names = [str(e.get("name", "")) for e in entries]
    if cfg.run.playbooks and not entries:
        raise ValueError(f"{cfg.run.playbooks}: no [[playbook]] entries")
    if len(set(names)) != len(names) or not all(names):
        raise ValueError("every playbook needs a unique name")
    for e in entries:
        bad = set(e.get("match", {})) - MATCH_KEYS
        if bad:
            raise ValueError(f"playbook {e['name']}: unknown match keys {sorted(bad)} (known: {sorted(MATCH_KEYS)})")
    return [{"name": str(e["name"]), "match": dict(e.get("match", {})), "set": list(e.get("set", []))} for e in entries]


def book_config(cfg: Config, entry: dict) -> Config:
    """The session's config with one playbook's `set` overrides on top."""
    out = copy.deepcopy(cfg)
    out.playbook, out.run.playbooks = [], ""
    _apply(out, parse_set(entry["set"]))
    if cfg.run.playbook_override:
        _apply(out, parse_set([str(x) for x in cfg.run.playbook_override]))
    return out
