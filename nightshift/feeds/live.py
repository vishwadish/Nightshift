"""Live Solana market data (paper fills only).

Discovery : GeckoTerminal  GET /api/v2/networks/solana/new_pools          (~30 req/min, public)
            GeckoTerminal  GET .../trending_pools?duration=1h, .../pools?sort=h24_volume_usd_desc
                           (established, active tokens: what the live preset actually trades)
            DexScreener    GET /token-profiles/latest/v1, /token-boosts/latest/v1   (60 req/min)
Refresh   : DexScreener    GET /tokens/v1/solana/{up to 30 mints}         (300 req/min)
            Jupiter        GET /tokens/v2/search?query={up to 100 mints}  (run.prices = "jupiter": the fast numbers)
Safety    : RugCheck.xyz   GET /v1/tokens/{mint}/report                   (public read)
            GoPlus         GET /api/v1/token_security/{chain id}?contract_addresses={address}   (EVM chains)
Launch    : Helius         getTransactionsForAddress (first trades) + getTokenLargestAccounts, when a rule set checks
                           bundles, the creator's launch buy or snipers (nightshift/feeds/launch.py)
Graduations: PumpPortal    wss://pumpportal.fun/api/data, subscribeMigration (free), with run.pumpportal

Other chains (`run --chain ethereum|base|bsc`, paper trading only): the same DexScreener and GeckoTerminal calls
for that network, GoPlus instead of RugCheck, no Jupiter.

The parsers below follow the documented response shapes and are covered by fixture tests,
but they have not been exercised against the live APIs from the build environment.
Run `python -m nightshift probe <mint>` first to see raw vs parsed fields.
"""
from __future__ import annotations

import asyncio
import json
import time
from collections import Counter
from dataclasses import replace
from datetime import datetime

from ..models import Snapshot
from .http import ApiError, RateLimitedClient

DS = "https://api.dexscreener.com"
GT = "https://api.geckoterminal.com/api/v2"
RC = "https://api.rugcheck.xyz/v1"
JUP_TOKENS = "https://api.jup.ag/tokens/v2"
# Jupiter token lists, one per discovery round: what's trending, what real (not bot) traders are buying, most traded
JUP_LISTS = ("toptrending/1h?limit=30", "toporganicscore/5m?limit=30", "toptraded/5m?limit=30")
CHAIN = "solana"
GOPLUS = "https://api.gopluslabs.io/api/v1/token_security"
PUMPPORTAL = "wss://pumpportal.fun/api/data"      # free: new tokens and graduations (trades are metered; not used)

# Never watch (and so never trade) the currencies the bot trades *from*. Discovery feeds do list them.
NOT_TRADABLE = {
    "So11111111111111111111111111111111111111112",   # wSOL
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",  # USDC
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",  # USDT
}
_NATIVE = "0x0000000000000000000000000000000000000000"   # Uniswap v4 / PancakeSwap Infinity pools quote the coin itself

# The chains the feed can watch (`run --chain`): DexScreener's chain id, GeckoTerminal's network, GoPlus's chain id
# for the safety report (Solana uses RugCheck instead) and what the bot would trade from there. EVM addresses are
# kept lower-case: GeckoTerminal sends them that way, DexScreener checksummed. Only Solana can trade for real; the
# others are paper trading, to see whether the rules fit those markets.
CHAINS = {
    "solana": {"ds": "solana", "gt": "solana", "goplus": None, "not_tradable": NOT_TRADABLE},
    "ethereum": {"ds": "ethereum", "gt": "eth", "goplus": "1", "not_tradable": {
        _NATIVE, "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",   # WETH
        "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48", "0xdac17f958d2ee523a2206206994597c13d831ec7",   # USDC, USDT
        "0x6b175474e89094c44da98b954eedeac495271d0f", "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599"}},  # DAI, WBTC
    "base": {"ds": "base", "gt": "base", "goplus": "8453", "not_tradable": {
        _NATIVE, "0x4200000000000000000000000000000000000006",   # WETH
        "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913", "0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca",   # USDC, USDbC
        "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf"}},                                              # cbBTC
    "bsc": {"ds": "bsc", "gt": "bsc", "goplus": "56", "not_tradable": {
        _NATIVE, "0xbb4cdb9cbd36b01bd1cbaebf2de08d9173bc095c",   # WBNB
        "0x55d398326f99059ff775485246999027b3197955", "0x8ac76a51cc950d9822d68b83fe1ad97b32cd580d",   # USDT, USDC
        "0xe9e7cea3dedca5984780bafc599bd69add087d56", "0x7130d2a12b9bcbfae4f2634d864a1ee1ce3ead9c",   # BUSD, BTCB
        "0x2170ed0880ac9a755fd29b2688956bd959f933f8"}},                                              # ETH
}

# GeckoTerminal pool lists, one per discovery round (rotating): its free tier answers 429 well below
# the documented 30 req/min, so we never burst it
GT_SOURCES = ("new_pools?page=1", "trending_pools?duration=1h&page=1", "pools?page=1&sort=h24_volume_usd_desc")
# EVM chains have no Jupiter lists and hardly any DexScreener profiles or boosts, so GeckoTerminal's lists are all
# of discovery there: more of them, still one call a round
GT_SOURCES_EVM = GT_SOURCES + ("trending_pools?duration=5m&page=1", "trending_pools?duration=6h&page=1")

# Token-2022 extensions that let the issuer trap or tax a holder
_RISKY_EXT = {"permanentDelegate": "permanent delegate", "transferHook": "transfer hook",
              "pausableConfig": "pausable", "defaultAccountState": "default-frozen accounts"}


def _f(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ----------------------------------------------------------------------------- parsers
def parse_gt_new_pools(doc: dict | None, not_tradable=NOT_TRADABLE) -> list[tuple[str, float]]:
    """GeckoTerminal pool list (new / trending / top) -> [(mint, created_unix)].

    Takes the base token, or the quote token when the base is SOL/USDC (some pools list SOL as base).
    """
    out = []
    for item in (doc or {}).get("data", []) or []:
        try:
            rel = item["relationships"]
            mint = rel["base_token"]["data"]["id"].split("_", 1)[1]           # "solana_<mint>"
            if mint in not_tradable:
                mint = rel["quote_token"]["data"]["id"].split("_", 1)[1]
            if mint in not_tradable:
                continue
            created = item.get("attributes", {}).get("pool_created_at")
            ts = datetime.fromisoformat(created.replace("Z", "+00:00")).timestamp() if created else time.time()
            out.append((mint, ts))
        except (KeyError, IndexError, TypeError, ValueError):
            continue
    return out


def parse_jup_tokens(doc) -> list[tuple[str, float | None]]:
    """Jupiter token list -> [(mint, organic score 0-100 or None)]."""
    out = []
    for t in doc if isinstance(doc, list) else []:
        if isinstance(t, dict) and isinstance(t.get("id"), str) and t["id"] not in NOT_TRADABLE:
            score = t.get("organicScore")
            out.append((t["id"], float(score) if isinstance(score, (int, float)) else None))
    return out


def _addr(a: str, chain: str) -> str:
    return a if chain == "solana" else a.lower()


def parse_ds_profiles(doc, chain: str = CHAIN) -> list[str]:
    rows = doc if isinstance(doc, list) else (doc or {}).get("data", []) if isinstance(doc, dict) else []
    ds = CHAINS[chain]["ds"]
    return [_addr(r["tokenAddress"], chain) for r in rows
            if isinstance(r, dict) and r.get("chainId") == ds and r.get("tokenAddress")]


def parse_ds_pairs(doc, now: float, chain: str = CHAIN) -> dict[str, Snapshot]:
    """DexScreener pair objects -> best (most liquid) Snapshot per base-token mint."""
    pairs = doc if isinstance(doc, list) else (doc or {}).get("pairs") or [] if isinstance(doc, dict) else []
    best: dict[str, Snapshot] = {}
    ds = CHAINS[chain]["ds"]
    for p in pairs:
        try:
            if p.get("chainId") != ds:
                continue
            mint = _addr(p["baseToken"]["address"], chain)
            liq = _f((p.get("liquidity") or {}).get("usd"))
            price = _f(p.get("priceUsd"))
            if price <= 0 or liq <= 0:
                continue
            txm5 = (p.get("txns") or {}).get("m5") or {}
            vol = p.get("volume") or {}
            created = _f(p.get("pairCreatedAt"), now * 1000) / 1000.0
            snap = Snapshot(
                sym="$" + (p["baseToken"].get("symbol") or mint[:4]).upper()[:10],
                mint=mint, pair=_addr(p.get("pairAddress", ""), chain), t=now, price=price, liquidity_usd=liq,
                vol_5m=_f(vol.get("m5")), vol_1h=_f(vol.get("h1")),
                buys_5m=int(_f(txm5.get("buys"))), sells_5m=int(_f(txm5.get("sells"))),
                age_min=max((now - created) / 60.0, 0.0), fdv=_f(p.get("fdv"), None),
                mcap=_f(p.get("marketCap"), None) or _f(p.get("fdv"), None),
            )
        except (KeyError, TypeError, AttributeError):
            continue
        if mint not in best or snap.liquidity_usd > best[mint].liquidity_usd:
            best[mint] = snap
    return best


def parse_jup_stats(doc) -> dict[str, dict]:
    """Jupiter /tokens/v2/search rows -> the fast-moving Snapshot fields, per mint. Its volume counts every pool of
    a token (DexScreener's only the biggest pair, ~1.6x less) but the 5 min / 1 h ratio, the spike, comes out alike."""
    out = {}
    for r in doc if isinstance(doc, list) else []:
        try:
            price = _f(r.get("usdPrice"))
            if price <= 0:
                continue
            s5, s1 = r.get("stats5m") or {}, r.get("stats1h") or {}
            out[r["id"]] = {"price": price,
                            "vol_5m": _f(s5.get("buyVolume")) + _f(s5.get("sellVolume")),
                            "vol_1h": _f(s1.get("buyVolume")) + _f(s1.get("sellVolume")),
                            "buys_5m": int(_f(s5.get("numBuys"))), "sells_5m": int(_f(s5.get("numSells"))),
                            "mcap": _f(r.get("mcap"), None), "fdv": _f(r.get("fdv"), None),
                            "organic_score": _f(r.get("organicScore"), None)}
        except (KeyError, TypeError, AttributeError):
            continue
    return out


def parse_rugcheck(doc: dict | None, now: float | None = None) -> dict:
    """RugCheck full report -> safety fields for Snapshot. Unknown stays None."""
    now = now or time.time()
    d = doc or {}
    out: dict = {"danger_flags": []}
    token = d.get("token") or {}

    def auth(key):
        if key in token:
            return token.get(key) in (None, "")
        if key in d:
            return d.get(key) in (None, "")
        return None

    out["mint_revoked"] = auth("mintAuthority")
    out["freeze_revoked"] = auth("freezeAuthority")

    score = d.get("score_normalised", d.get("scoreNormalised"))
    out["rugcheck_score"] = _f(score, None) if score is not None else None
    out["danger_flags"] = [r.get("name", "risk") for r in d.get("risks") or [] if str(r.get("level", "")).lower() == "danger"]

    # LP locked %: top-level (summary) or best market
    lp = d.get("lpLockedPct")
    if lp is None:
        vals = [_f((m.get("lp") or {}).get("lpLockedPct"), None) for m in d.get("markets") or []]
        vals = [v for v in vals if v is not None]
        lp = max(vals) if vals else None
    out["lp_locked_pct"] = _f(lp, None) if lp is not None else None

    # LP lock duration from lockers {id: {unlockDate: unix}}
    lockers = d.get("lockers")
    if isinstance(lockers, dict) and lockers:
        unlocks = [_f(v.get("unlockDate"), 0) for v in lockers.values() if isinstance(v, dict)]
        unlocks = [u for u in unlocks if u > 0]
        out["lp_lock_days"] = max(min(unlocks) - now, 0) / 86400 if unlocks else None
    elif out["lp_locked_pct"] is not None and out["lp_locked_pct"] >= 99.5:
        out["lp_lock_days"] = 9999.0     # burned LP is permanent
    else:
        out["lp_lock_days"] = None

    # dev wallet %: creatorBalance / supply
    supply = _f(token.get("supply"), 0)
    cb = d.get("creatorBalance")
    out["dev_wallet_pct"] = (_f(cb) / supply * 100.0) if (cb is not None and supply > 0) else None

    # top-10 holders, excluding pool / LP accounts
    pool_accts = set()
    for m in d.get("markets") or []:
        for k in ("pubkey", "liquidityA", "liquidityB", "liquidityAAccount", "liquidityBAccount"):
            v = m.get(k)
            if isinstance(v, str):
                pool_accts.add(v)
            elif isinstance(v, dict) and v.get("owner"):
                pool_accts.add(v["owner"])
    holders = [h for h in d.get("topHolders") or [] if h.get("owner") not in pool_accts and h.get("address") not in pool_accts]
    out["top10_pct"] = sum(_f(h.get("pct")) for h in holders[:10]) if holders else None

    # Token-2022: a transfer fee that is non-zero, or that someone can still raise, is a honeypot lever
    risky = []
    ext = d.get("token_extensions") or {}
    tf = ext.get("transferFeeConfig")
    if isinstance(tf, dict) and (tf.get("transferFeeConfigAuthority") or any(
            _f((tf.get(k) or {}).get("transferFeeBasisPoints")) > 0 for k in ("olderTransferFee", "newerTransferFee"))):
        risky.append("changeable transfer fee")
    if _f((d.get("transferFee") or {}).get("pct")) > 0:
        risky.append(f"transfer fee {_f(d['transferFee']['pct']):g}%")
    if ext.get("nonTransferable"):
        risky.append("non-transferable")
    risky += [label for key, label in _RISKY_EXT.items() if ext.get(key)]
    out["risky_extensions"] = risky

    # insider networks: share of supply they still hold
    nets = d.get("insiderNetworks")
    if isinstance(nets, list):
        held = sum(_f(n.get("currentHolding")) for n in nets if isinstance(n, dict))
        out["insider_pct"] = held / supply * 100.0 if supply > 0 else None
    elif "insiderNetworks" in d:
        out["insider_pct"] = 0.0
    else:
        out["insider_pct"] = None

    out["holders"] = int(_f(d["totalHolders"])) if d.get("totalHolders") is not None else None
    out["rugged"] = bool(d["rugged"]) if "rugged" in d else None
    out["decimals"] = int(token["decimals"]) if token.get("decimals") is not None else None
    out["token_program"] = d.get("tokenProgram") or None
    out["na_checks"] = ["dev selling"]           # RugCheck doesn't report it (nor does any live source we use)
    return out


_BURN = {_NATIVE, "0x000000000000000000000000000000000000dead"}


def parse_goplus(doc: dict | None, addr: str, pair: str = "", now: float | None = None) -> dict:
    """GoPlus token security report (EVM) -> the same safety fields RugCheck fills on Solana, so one set of rug
    rules reads both: a mint or blacklist/pause switch the owner still holds counts as mint / freeze authority, burned
    or locker-held LP as locked LP, the creator's share as the dev wallet. Honeypots, unsellable tokens, hidden or
    reclaimable owners, changeable taxes and unpublished code are danger flags, and so is a tax over 10% or a sell
    that couldn't be simulated. Also the pool's own fee and the token's buy/sell tax, which paper fills charge.
    GoPlus has no insider-network data: that check is skipped, as it is when RugCheck has none."""
    now = now or time.time()
    d = ((doc or {}).get("result") or {}).get(addr.lower())
    if not d:
        return {"safety_error": "GoPlus has no report for this token yet"}
    one = lambda k: str(d.get(k)) == "1"
    owner = (d.get("owner_address") or "").lower()
    owned = bool(owner) and owner not in _BURN                     # nobody can call owner-only functions once renounced
    pct = lambda k: _f(d.get(k), None) * 100 if d.get(k) not in (None, "") else None
    out: dict = {"risky_extensions": [], "rugged": None, "insider_pct": None, "rugcheck_score": None,
                 "na_checks": ["dev selling", "insiders", "rugcheck score", "rugged"]}   # GoPlus has none of these
    out["buy_tax_pct"], out["sell_tax_pct"] = pct("buy_tax"), pct("sell_tax")
    out["mint_revoked"] = not ((one("is_mintable") and owned) or one("owner_change_balance"))
    out["freeze_revoked"] = not ((one("transfer_pausable") or one("is_blacklisted")) and owned)
    flags = [("is_honeypot", "honeypot"), ("cannot_sell_all", "can't sell all"), ("cannot_buy", "can't buy"),
             ("hidden_owner", "hidden owner"), ("can_take_back_ownership", "owner can take control back"),
             ("selfdestruct", "self-destruct"), ("honeypot_with_same_creator", "creator made honeypots"),
             ("trading_cooldown", "trading cooldown"), ("personal_slippage_modifiable", "per-wallet tax")]
    out["danger_flags"] = [name for k, name in flags if one(k)]
    if owned and one("slippage_modifiable"):
        out["danger_flags"].append("owner can change the tax")
    if owned and one("is_proxy"):
        out["danger_flags"].append("upgradeable contract")
    if str(d.get("is_open_source")) == "0":
        out["danger_flags"].append("contract code not published")
    taxes = [x for x in (out["buy_tax_pct"], out["sell_tax_pct"]) if x is not None]
    if out["sell_tax_pct"] is None:
        out["danger_flags"].append("sell not simulated")
    elif max(taxes) > 10:
        out["danger_flags"].append(f"tax {max(taxes):.0f}%")

    lp = d.get("lp_holders")
    if isinstance(lp, list) and lp:
        total = sum(_f(h.get("percent")) for h in lp) or 1.0
        locked = [h for h in lp if str(h.get("is_locked")) == "1" or str(h.get("address", "")).lower() in _BURN]
        out["lp_locked_pct"] = min(sum(_f(h.get("percent")) for h in locked) / total * 100, 100.0)
        ends = [_f(x.get("end_time"), 0) for h in locked for x in h.get("locked_detail") or []]
        ends = [e for e in ends if e > 0]
        if any(str(h.get("address", "")).lower() in _BURN for h in locked):
            out["lp_lock_days"] = 9999.0                           # burned LP is permanent
        else:
            out["lp_lock_days"] = max(min(ends) - now, 0) / 86400 if ends else None
    else:
        out["lp_locked_pct"], out["lp_lock_days"] = None, None

    pools = {str(x.get("pair", "")).lower() for x in d.get("dex") or []}
    holders = d.get("holders") or []
    real = [h for h in holders if str(h.get("is_locked")) != "1" and str(h.get("address", "")).lower() not in _BURN | pools]
    out["top10_pct"] = sum(_f(h.get("percent")) for h in real[:10]) * 100 if holders else None
    out["dev_wallet_pct"] = pct("creator_percent")
    out["holders"] = int(_f(d.get("holder_count"))) if d.get("holder_count") not in (None, "") else None
    fee = next((_f(x.get("pool_fee"), None) for x in d.get("dex") or [] if str(x.get("pair", "")).lower() == pair.lower()), None)
    out["pool_fee_pct"] = fee * 100 if fee is not None else None
    return out


# ----------------------------------------------------------------------------- feed
class LiveFeed:
    def __init__(self, max_watch: int = 240, discovery_every_s: float = 60.0, rugcheck_ttl_s: float = 600.0,
                 jupiter: bool = False, chain: str = CHAIN):
        if chain not in CHAINS:
            raise ValueError(f"unknown chain {chain!r}: {', '.join(CHAINS)}")
        self.chain = chain
        self.ds_chain, self.gt_net, self.goplus = CHAINS[chain]["ds"], CHAINS[chain]["gt"], CHAINS[chain]["goplus"]
        self.not_tradable = CHAINS[chain]["not_tradable"]
        self.gt_sources = GT_SOURCES if chain == "solana" else GT_SOURCES_EVM
        self.ds_pairs = RateLimitedClient(240)
        self.ds_profiles = RateLimitedClient(50)
        self.gt = RateLimitedClient(10)
        self.rc = RateLimitedClient(30, none_on=(400, 404))
        self.gp = RateLimitedClient(20)              # GoPlus without a key: flagged tokens only
        self.max_watch = max_watch
        self.discovery_every_s = discovery_every_s
        self.rugcheck_ttl_s = rugcheck_ttl_s
        self.watch: dict[str, float] = {}         # mint -> last time a discovery source listed it
        self.unfetched: set[str] = set()         # mints whose price call failed on the last poll: a gap in the data,
                                                 # not a pair that vanished (the engine gives them no verdict)
        self.pinned: set[str] = set()
        self._last_discovery = 0.0
        self._rc_cache: dict[str, tuple[float, dict]] = {}
        self._rc_history: dict[str, list[tuple[float, dict]]] = {}   # every report fetched, with its time (replays
                                                                     # may only use what was known at the moment)
        self.errors = 0
        self.errors_by: Counter = Counter()
        self._backoff: dict[str, float] = {}      # source -> don't call before (unix), after a 429
        self._strikes: Counter = Counter()
        self._gt_round = 0
        self._discovery: asyncio.Task | None = None
        self._started = False
        self.organic: dict[str, float] = {}
        self.sources = {"dexscreener"}           # run.prices of the lanes reading this feed
        self.by_source: dict[str, list[Snapshot]] = {}
        self.jup_missing = 0                      # watched tokens Jupiter didn't return on the last poll (DexScreener's used)
        self.found_by: dict[str, str] = {}        # mint -> the discovery source that listed it first
        self.launch_rpc_url: str | None = None    # set when a rule set checks launches (Helius: first trades, holders)
        self._rpc = None
        self._launch: dict[str, dict | None] = {}  # mint -> its launch (never changes), None = not a curve launch
        self.pumpportal = False                   # Solana: watch pump.fun graduations as they happen (run.pumpportal)
        self.pp = {"connected": False, "graduations": 0, "first": 0, "since": None}
        self._pp_task: asyncio.Task | None = None
        self.cg_pro = None                        # CoinGecko's paid API: only when the free one refuses (run.coingecko_per_day)
        self.cg_budget = None
        self.flow_budget = None                   # ... and who's buying each flagged token (run.coingecko_trades_per_day)
        self._flow: dict[str, tuple[float, dict]] = {}
        self._cg_checked = 0.0                    # the monthly guard: last look at this month's use
        self.jup = None                           # Jupiter token lists: needs the Jupiter API key (live installs)
        if jupiter and chain == "solana":
            try:
                from ..chain.jupiter import find_api_key
                key, _ = find_api_key()
            except ImportError:
                key = None
            if key:
                self.jup = RateLimitedClient(240, headers={"x-api-key": key})   # paid plan: 600/min per account

    def use_coingecko(self, per_day: int, trades_per_day: int = 0) -> bool:
        """The paid API (the user's key): a fallback when GeckoTerminal's free tier refuses, up to per_day calls, and
        who's buying each flagged token, up to trades_per_day."""
        from .coingecko import DailyBudget, pro_client
        self.cg_pro = pro_client() if per_day > 0 or trades_per_day > 0 else None
        if self.cg_pro is not None:
            self.cg_budget, self.flow_budget = DailyBudget(per_day), DailyBudget(trades_per_day)
        return self.cg_pro is not None

    async def _cg_guard(self) -> None:
        """Once an hour: with under 10% of the month's paid calls left, stop using them until the month turns."""
        if self.cg_pro is None or time.time() - self._cg_checked < 3600:
            return
        self._cg_checked = time.time()
        u = await self._fetch("coingecko-paid", self.cg_pro, "https://pro-api.coingecko.com/api/v3/key")
        if u and u.get("monthly_call_credit") and u.get("current_remaining_monthly_calls", 1e9) < 0.1 * u["monthly_call_credit"]:
            self.cg_budget.per_day = self.flow_budget.per_day = 0

    async def _flow_fields(self, s: Snapshot) -> dict:
        """Who's buying: the pool's last trades, read once a minute at most per token."""
        from .coingecko import PRO, parse_breadth
        now = time.time()
        hit = self._flow.get(s.mint)
        if hit and now - hit[0] < 60:
            return hit[1]
        flow = {}
        if self.cg_pro is not None and s.pair and self.flow_budget.take():
            doc = await self._fetch("coingecko-trades", self.cg_pro, f"{PRO}/networks/{self.gt_net}/pools/{s.pair}/trades")
            flow = parse_breadth(doc, s.mint, now) if doc else {}
        self._flow[s.mint] = (now, flow)
        return flow

    async def _gt(self, path: str):
        """One GeckoTerminal list: free first; the paid API if the free one refused or is parked, while today's cap lasts."""
        from .coingecko import PRO
        doc = await self._fetch("geckoterminal", self.gt, f"{GT}/networks/{self.gt_net}/{path}")
        if doc is None and self.cg_pro is not None and self.cg_budget.take():
            doc = await self._fetch("coingecko-paid", self.cg_pro, f"{PRO}/networks/{self.gt_net}/{path}")
        return doc

    def _err(self, source: str) -> None:
        self.errors += 1
        self.errors_by[source] += 1

    async def _fetch(self, source: str, client: RateLimitedClient, url: str):
        """One call with no in-line retry sleeps. A 429 parks the source (30 s doubling to 10 min) and the
        bot carries on with what it has: a rate-limited side source must never stall the price polls."""
        now = time.time()
        if self._backoff.get(source, 0) > now:
            return None
        try:
            doc = await client.get_json(url, retries=0)
        except ApiError as e:
            self._err(source)
            if e.status == 429:
                self._strikes[source] += 1
                self._backoff[source] = now + min(30 * 2 ** (self._strikes[source] - 1), 600)
            return None
        except Exception:
            self._err(source)
            return None
        self._strikes[source] = 0
        return doc

    def health(self) -> dict:
        now = time.time()
        out = {"watch": len(self.watch), "errors": dict(self.errors_by),
               "backoff_s": {k: round(v - now) for k, v in self._backoff.items() if v > now}}
        if "jupiter" in self.sources:
            out["jupiter_missing"] = self.jup_missing
        if self.pumpportal:
            out["pumpportal"] = dict(self.pp)      # graduations seen, and how many no other source had listed yet
        if self.cg_budget is not None:
            out["coingecko_paid"] = {"today": self.cg_budget.used, "per_day": self.cg_budget.per_day}
            if self.flow_budget is not None:
                out["coingecko_paid"].update(flow_today=self.flow_budget.used, flow_per_day=self.flow_budget.per_day)
        out["found_by"] = dict(Counter(self.found_by.get(m, "?") for m in self.watch))
        return out

    async def _discover(self, all_sources: bool = False) -> None:
        found: list[str] = []
        await self._cg_guard()
        srcs = self.gt_sources
        paths = srcs if all_sources else (srcs[self._gt_round % len(srcs)],)
        self._gt_round += 1
        for path in paths:
            gt = [m for m, _ in parse_gt_new_pools(await self._gt(path), self.not_tradable)]
            found += gt
            for m in gt:
                self.found_by.setdefault(m, "geckoterminal")
        for path in ("/token-profiles/latest/v1", "/token-boosts/latest/v1"):
            ds = parse_ds_profiles(await self._fetch("dexscreener-profiles", self.ds_profiles, DS + path), self.chain)
            found += ds
            for m in ds:
                self.found_by.setdefault(m, "dexscreener")
        if self.jup is not None:
            for path in JUP_LISTS if all_sources else (JUP_LISTS[self._gt_round % len(JUP_LISTS)],):
                for m, score in parse_jup_tokens(await self._fetch("jupiter-lists", self.jup, f"{JUP_TOKENS}/{path}")):
                    found.append(m)
                    self.found_by.setdefault(m, "jupiter")
                    if score is not None:
                        self.organic[m] = score
        now = time.time()
        for m in found:
            if m not in self.not_tradable:
                self.watch[m] = now               # re-listed = still active: refresh, so it isn't evicted
        if len(self.watch) > self.max_watch:   # evict what discovery stopped listing longest ago (never pinned)
            evictable = sorted((kv for kv in self.watch.items() if kv[0] not in self.pinned), key=lambda kv: kv[1])
            for m, _ in evictable[: len(self.watch) - self.max_watch]:
                del self.watch[m]

    async def step(self, t: float) -> list[Snapshot]:
        if self.pumpportal and self._pp_task is None:
            self._pp_task = asyncio.ensure_future(self._pumpportal_loop())
        if not self._started:                       # first poll: wait once for a watch list, every source
            self._started = True
            self._last_discovery = t
            await self._discover(all_sources=True)
        elif t - self._last_discovery >= self.discovery_every_s and (self._discovery is None or self._discovery.done()):
            self._last_discovery = t                # later rounds run in the background: never delay prices
            self._discovery = asyncio.ensure_future(self._discover())
        mints = list(self.watch)
        snaps: dict[str, Snapshot] = {}
        self.unfetched = set()
        for i in range(0, len(mints), 30):
            batch = mints[i:i + 30]
            try:
                doc = await self.ds_pairs.get_json(f"{DS}/tokens/v1/{self.ds_chain}/{','.join(batch)}", retries=1)
                snaps.update(parse_ds_pairs(doc, t, self.chain))
            except Exception:
                self._err("dexscreener-prices")
                self.unfetched.update(batch)        # no answer is not "gone": the engine treats these as a gap
        for m, s in snaps.items():
            s.organic_score = self.organic.get(m)
        out = [s for m, s in snaps.items() if m not in self.not_tradable]
        self.by_source = {"dexscreener": out}
        if "jupiter" in self.sources:
            self.by_source["jupiter"] = await self._jupiter_view(out)
        return out

    async def _jupiter_view(self, snaps: list[Snapshot]) -> list[Snapshot]:
        """The same tokens with Jupiter's fresher price, volume, buys/sells and market cap. Liquidity, pool and age
        stay DexScreener's. A token Jupiter doesn't return keeps DexScreener's numbers (counted in jupiter_missing)."""
        stats: dict[str, dict] = {}
        if self.jup is not None:
            for i in range(0, len(snaps), 100):
                doc = await self._fetch("jupiter-stats", self.jup,
                                        f"{JUP_TOKENS}/search?query={','.join(s.mint for s in snaps[i:i + 100])}")
                stats.update(parse_jup_stats(doc))
        self.jup_missing = sum(1 for s in snaps if s.mint not in stats)
        return [replace(s, **{k: v for k, v in stats[s.mint].items() if v is not None}) if s.mint in stats else s
                for s in snaps]

    async def fast_prices(self, mints) -> dict[str, float]:
        """Jupiter's latest price for a few tokens (open positions): one request, seconds old, not DexScreener's
        45-90 s. Empty without a Jupiter key or on any error: the slow poll still manages the position."""
        mints = list(dict.fromkeys(mints))[:50]
        if self.jup is None or not mints:
            return {}
        doc = await self._fetch("jupiter-price", self.jup, f"https://api.jup.ag/price/v3?ids={','.join(mints)}")
        out = {}
        for m, row in (doc or {}).items() if isinstance(doc, dict) else []:
            price = row.get("usdPrice") if isinstance(row, dict) else None
            if isinstance(price, (int, float)) and price > 0:
                out[m] = float(price)
        return out

    def track(self, mints) -> None:
        """Pin these mints in the watch list for good (open positions, incl. ones restored after a restart)."""
        for m in mints:
            self.pinned.add(m)
            self.watch.setdefault(m, time.time())

    def untrack(self, mints) -> None:
        """Unpin (a pick you removed): discovery may keep listing it, or it ages out like any other token."""
        for m in mints:
            self.pinned.discard(m)

    async def resolve_pair(self, addr: str) -> str | None:
        """A pasted pool address (DexScreener links carry those) -> its token's mint."""
        doc = await self._fetch("dexscreener-prices", self.ds_pairs, f"{DS}/latest/dex/pairs/{self.ds_chain}/{addr}")
        found = parse_ds_pairs(doc, time.time(), self.chain) if doc else {}
        return next((m for m in found if m not in self.not_tradable), None)

    async def enrich(self, s: Snapshot) -> Snapshot:
        """Called by the rug-check agent for flagged tokens only."""
        now = time.time()
        hit = self._rc_cache.get(s.mint)
        if hit and now - hit[0] < (self.rugcheck_ttl_s if "safety_error" not in hit[1] else 60):
            fields = hit[1]
        else:
            if self.goplus:
                fields = await self._goplus(s, now)
            elif self._backoff.get("rugcheck", 0) > now:
                fields = {"safety_error": "RugCheck rate-limited"}
            else:
                try:
                    fields = parse_rugcheck(await self.rc.get_json(f"{RC}/tokens/{s.mint}/report", retries=0), now)
                except ApiError as e:
                    self._err("rugcheck")
                    if e.status == 429:
                        self._strikes["rugcheck"] += 1
                        self._backoff["rugcheck"] = now + min(30 * 2 ** (self._strikes["rugcheck"] - 1), 600)
                    fields = {"safety_error": f"RugCheck HTTP {e.status}"}
                except Exception as e:
                    self._err("rugcheck")
                    fields = {"safety_error": f"RugCheck unreachable ({type(e).__name__})"}
            if self.launch_rpc_url and not self.goplus and "safety_error" not in fields:
                extra = await self._launch_fields(s.mint)
                na = list(fields.get("na_checks", [])) + extra.pop("na_checks", [])
                fields = {**fields, **extra, "na_checks": na}
            self._rc_cache[s.mint] = (now, fields)
            if "safety_error" not in fields:
                self._rc_history.setdefault(s.mint, []).append((now, fields))
        for k, v in fields.items():
            setattr(s, k, v)
        if self.flow_budget is not None and self.flow_budget.per_day and not s.safety_error:
            s.flow = await self._flow_fields(s) or None
        return s

    async def _launch_fields(self, mint: str) -> dict:
        """Bundles, the creator and snipers at launch, and what bundles and snipers hold now. Missing data leaves the
        fields unknown, so those checks are skipped rather than blocking the token."""
        from . import launch
        if self._rpc is None:
            from ..chain.rpc import Rpc
            self._rpc = Rpc(self.launch_rpc_url)
        try:
            if mint not in self._launch:
                self._launch[mint] = launch.parse_launch(await launch.first_trades(self._rpc, mint), mint)
            rep = self._launch[mint]
            if rep is None:                            # didn't start on a curve: nothing to measure, not missing data
                return {"na_checks": ["launch bundles", "creator's launch buy", "launch snipers"]}
            held = launch.held_now(rep, await launch.top_holders(self._rpc, mint))
        except Exception:                              # no data: the launch checks, where on, fail closed
            self._err("helius-launch")
            return {}
        return {"launch_dev_pct": rep["dev_bought_pct"], "launch_bundle_pct": rep["bundle_bought_pct"],
                "launch_sniper_pct": rep["sniper_bought_pct"], "bundle_held_pct": held["bundle_pct"],
                "sniper_held_pct": held["sniper_pct"]}

    def pumpportal_message(self, text: str, now: float | None = None) -> None:
        """One PumpPortal message: a graduation puts its token on the watch list at once."""
        try:
            d = json.loads(text)
        except ValueError:
            return
        mint = d.get("mint") if isinstance(d, dict) else None
        if not isinstance(mint, str) or mint in self.not_tradable or d.get("txType") not in (None, "migrate", "migration"):
            return
        now = now or time.time()
        self.pp["graduations"] += 1
        if mint not in self.found_by:
            self.pp["first"] += 1
        self.found_by.setdefault(mint, "pumpportal")
        self.watch[mint] = now

    async def _pumpportal_loop(self) -> None:
        from .stream import WebSocket
        delay = 5.0
        while True:
            ws = None
            try:
                ws = await WebSocket.connect(PUMPPORTAL)
                await ws.send({"method": "subscribeMigration"})
                self.pp.update(connected=True, since=time.strftime("%H:%M:%S"))
                delay = 5.0
                while True:
                    try:
                        msg = await asyncio.wait_for(ws.recv(), 60)
                    except asyncio.TimeoutError:
                        await ws.ping()
                        continue
                    if msg is None:
                        break
                    self.pumpportal_message(msg)
            except asyncio.CancelledError:
                raise
            except Exception:
                self._err("pumpportal")
            finally:
                self.pp["connected"] = False
                if ws is not None:
                    ws.close()
            await asyncio.sleep(delay)                 # one connection at a time, backing off (PumpPortal bans floods)
            delay = min(delay * 2, 300.0)

    def close(self) -> None:
        if self._pp_task is not None:
            self._pp_task.cancel()

    async def _goplus(self, s: Snapshot, now: float) -> dict:
        if self._backoff.get("goplus", 0) > now:
            return {"safety_error": "GoPlus rate-limited"}
        try:
            doc = await self.gp.get_json(f"{GOPLUS}/{self.goplus}?contract_addresses={s.mint}", retries=0)
        except ApiError as e:
            self._err("goplus")
            if e.status == 429:
                self._strikes["goplus"] += 1
                self._backoff["goplus"] = now + min(30 * 2 ** (self._strikes["goplus"] - 1), 600)
            return {"safety_error": f"GoPlus HTTP {e.status}"}
        except Exception as e:
            self._err("goplus")
            return {"safety_error": f"GoPlus unreachable ({type(e).__name__})"}
        code = (doc or {}).get("code")
        if code == 2:                                              # "partial data": its report is still being made
            return {"safety_error": "GoPlus report not finished yet (checked again in a minute)"}
        if code not in (1, None):                                  # GoPlus answers 200 with its own error codes
            self._err("goplus")
            return {"safety_error": f"GoPlus error {code}: {str((doc or {}).get('message'))[:60]}"}
        return parse_goplus(doc, s.mint, s.pair, now)

    async def probe(self, mint: str) -> dict:
        mint = _addr(mint, self.chain)
        pairs = await self.ds_pairs.get_json(f"{DS}/tokens/v1/{self.ds_chain}/{mint}")
        snap = parse_ds_pairs(pairs, time.time(), self.chain).get(mint)
        if self.goplus:
            doc = await self.gp.get_json(f"{GOPLUS}/{self.goplus}?contract_addresses={mint}")
            return {"pair_snapshot": snap.__dict__ if snap else None,
                    "goplus_parsed": parse_goplus(doc, mint, snap.pair if snap else "")}
        report = await self.rc.get_json(f"{RC}/tokens/{mint}/report")
        return {"pair_snapshot": snap.__dict__ if snap else None, "rugcheck_parsed": parse_rugcheck(report),
                "rugcheck_raw_keys": sorted((report or {}).keys())}
