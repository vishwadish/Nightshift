"""Historical research, apart from the trading engine (the re-audit: a deterministic research engine that never
touches the live engine). It rebuilds an unbiased universe of pump.fun graduations from the chain, fetches their
CoinGecko candles, reconstructs each pool's liquidity, emulates the router's rules on 5-minute candles, and runs a
chronological walk-forward test with the most recent 30 days held out. tools/research/hist.py drives it.
"""
