"""Where a mover trades, and whether Nightshift could trade it. Only Solana can: ETH, BASE and BNB were archived on 30 Oct."""
from __future__ import annotations

from ..calls import is_pubkey
from ..feeds.live import NOT_TRADABLE

SOLANA = "solana"
TRADABLE = "solana_tradable"                       # Solana, a real market: potentially tradable by Nightshift
NOT_EXECUTABLE = "supported_not_executable"        # Solana, but no market Nightshift could trade right now
CEX = "cex_dominated"                              # most of its volume is on centralized exchanges
UNSUPPORTED = "unsupported_chain"                  # lives on a chain Nightshift doesn't trade
UNRESOLVED = "unresolved"                          # no contract or market we can pin down
CATEGORIES = (TRADABLE, NOT_EXECUTABLE, CEX, UNSUPPORTED, UNRESOLVED)
ARCHIVED_CHAINS = {"ethereum": "Ethereum", "base": "Base", "binance-smart-chain": "BNB Chain"}


def valid_mint(addr) -> bool:
    """A real Solana address: base58 for exactly 32 bytes. Contract addresses from other chains fail this."""
    return isinstance(addr, str) and 32 <= len(addr) <= 44 and is_pubkey(addr)


def classify(platforms: dict | None, venue: dict | None, market: dict | None, min_liquidity: float, cex_share_pct: float) -> tuple[str, str]:
    """(category, why). platforms: {chain: address}. venue: parse_tickers, None = not looked up. market: the coin's Solana pool,
    {"liq", "route"}: route is Jupiter's answer, True, False, or None if it couldn't be asked."""
    platforms = platforms or {}
    mint = platforms.get(SOLANA)
    if mint:
        if not valid_mint(mint):
            return UNRESOLVED, f"its Solana address isn't valid ({str(mint)[:12]})"
        if mint in NOT_TRADABLE:
            return NOT_EXECUTABLE, "it's a currency the bot trades from"
        if not market:
            return NOT_EXECUTABLE, "no Solana pool on DexScreener"
        if market.get("liq", 0) < min_liquidity:
            return NOT_EXECUTABLE, f"pool ${market.get('liq', 0) / 1000:,.0f}k, under the ${min_liquidity / 1000:,.0f}k minimum"
        if market.get("route") is False:
            return NOT_EXECUTABLE, "Jupiter has no route"
        return TRADABLE, f"pool ${market['liq'] / 1000:,.0f}k" + ("" if market.get("route") else ", Jupiter not checked")
    share = (venue or {}).get("cex_share_pct")
    if share is not None and share >= cex_share_pct:
        return CEX, f"{share:.0f}% of volume on centralized exchanges (top: {venue.get('top_market')})"
    if platforms:
        chains = sorted(platforms)
        archived = [ARCHIVED_CHAINS[c] for c in chains if c in ARCHIVED_CHAINS]
        return UNSUPPORTED, f"on {', '.join(chains[:3])}" + (f" ({', '.join(archived)}: archived 30 Oct)" if archived else "")
    if venue:
        return UNSUPPORTED, f"its own chain, no contract listed (top market: {venue.get('top_market')})"
    return UNRESOLVED, "no contract listed and no market looked up"
