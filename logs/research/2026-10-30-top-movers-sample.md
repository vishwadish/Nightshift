> **A sample, from a one-hour paper run on 30 Oct (21:38 to 22:41 New York). It counts toward nothing:** the pre-registered count starts only after that document is on GitHub. Times are New York. With one hour of data, there are no 4-hour or 24-hour results yet, and nothing here can say whether the signal works.

# CoinGecko top movers: paper experiment

2026-10-30 22:45. 5 polls, 4 Solana episodes. Credits today: 25, 90,930 left this month.

Paper only: no real order can come from this. Rules: logs/research/PREREGISTERED-2026-10-30-top-movers.md.

Tradable episodes with a 4-hour result: **0** of the 50 needed, in 0 coins of 40, over 1 days of 20.
**Verdict: not enough data yet, so this can't say whether the signal works.**

## Solana movers

| Coin | Detected | 24h at detection / most shown | Category | Venue | Nightshift first saw | What stopped it |
|---|---|---:|---|---|---|---|
| WET | 10-30 21:38 | +35.2% / +35.2% | Solana, tradable | 1% DEX, top upbit | 10-28 20:59 at $0.05376, +48.7 h before, on the watch list | paper lane: mint authority unknown · rules at detection: no report from RugCheck, so nothing can pass (missing data, not a failed check) · real_next: LP lock time unknown |
| BIRB | 10-30 21:38 | +27.0% / +33.8% | Solana, tradable | 12% DEX, top upbit | 10-28 09:30 at $0.07646, +60.1 h before, on the watch list | paper lane: mint authority unknown · rules at detection: top 10 wallets hold 89%; insider networks hold 107%; rugcheck score 54; rugcheck: top 10 holders high ownership · real_next: top 10 wallets hold 89% |
| PUMPCADE | 10-30 21:38 | +24.5% / +25.0% | Solana, tradable | 33% DEX, top lbank | 10-28 19:17 at $0.01844, +50.4 h before | paper lane: creator bought 19% at launch · rules at detection: no report from RugCheck, so nothing can pass (missing data, not a failed check) |
| WOO | 10-30 21:54 | +20.1% / +21.0% | Solana, not executable | 3% DEX, top binance | never | no Solana pool on DexScreener |

## What it did after detection

From the entry price (the first price at least 60 seconds after detection), gross then after costs on a $3 trade. * = measured late, not averaged.

| Coin | Entry | 5m | 15m | 30m | 1h | 4h | 24h | Best | Worst | Hypothetical $3 trade | Paper lane |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| WET | $0.06737 | -0.8% / -3.4% | -2.1% / -4.7% | -4.9% / -7.4% | -4.1% / -6.7% | – | – | +0.6% | -4.9% | $-0.20 at 1h | no trade |
| BIRB | $0.08636 | +0.8% / -1.9% | +3.6% / +0.9% | +1.4% / -1.2% | +0.0% / -2.6% | – | – | +6.0% | -0.4% | $-0.08 at 1h | no trade |
| PUMPCADE | $0.01811 | +0.7% / -2.0% | +0.7% / -2.0% | -0.1% / -2.7% | +0.1% / -2.5% | – | – | +0.7% | -0.1% | $-0.08 at 1h | no trade |
| WOO | – | – | – | – | – | – | – | – | – | not measured yet | no trade |

## Four different gains

CoinGecko's number isn't what could be earned. *Shown*: the most it displayed. *At detection*: already gone when we saw it. *Remaining*: the best it reached from entry, and where it last stood. *After costs*: what a $3 trade kept.

| Coin | Shown | At detection | Remaining: best | Remaining: last | After costs | Measured to | Gone when the bot first saw it |
|---|---:|---:|---:|---:|---:|---|---:|
| WET | +35.2% | +35.2% | +0.6% | -4.1% | -6.7% | 1h | – |
| BIRB | +33.8% | +27.0% | +6.0% | +0.0% | -2.6% | 1h | – |
| PUMPCADE | +25.0% | +24.5% | +0.7% | +0.1% | -2.5% | 1h | – |
| WOO | +21.0% | +20.1% | – | – | – | – | – |

## Averages

After costs. Late marks and vanished pools are counted and left out. Excess is against the median move of the same list.

| Group | Horizon | n | Mean | ± 95% | Median | Up | Excess | Avg best | Avg worst | Late | Vanished |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| all tradable | 5m | 3 | -2.43% | 0.95 | -2.01% | 0% | – | +0.7% | -0.3% | 0 | 0 |
| all tradable | 15m | 3 | -1.96% | 3.16 | -2.01% | 33% | – | +2.4% | -1.3% | 0 | 0 |
| all tradable | 30m | 3 | -3.80% | 3.66 | -2.71% | 0% | -1.09% | +2.4% | -1.7% | 0 | 0 |
| all tradable | 1h | 3 | -3.97% | 2.69 | -2.65% | 0% | -1.26% | +2.4% | -1.8% | 0 | 0 |
| failed a safety check | 5m | 1 | -1.88% | – | -1.88% | 0% | – | +0.8% | -0.1% | 0 | 0 |
| failed a safety check | 15m | 1 | +0.86% | – | +0.86% | 100% | – | +6.0% | -0.1% | 0 | 0 |
| failed a safety check | 30m | 1 | -1.25% | – | -1.25% | 0% | +1.51% | +6.0% | -0.1% | 0 | 0 |
| failed a safety check | 1h | 1 | -2.65% | – | -2.65% | 0% | +0.08% | +6.0% | -0.4% | 0 | 0 |
| no safety data | 5m | 2 | -2.70% | 1.37 | -2.70% | 0% | – | +0.6% | -0.4% | 0 | 0 |
| no safety data | 15m | 2 | -3.37% | 2.67 | -3.37% | 0% | – | +0.6% | -1.9% | 0 | 0 |
| no safety data | 30m | 2 | -5.07% | 4.62 | -5.07% | 0% | -2.38% | +0.6% | -2.5% | 0 | 0 |
| no safety data | 1h | 2 | -4.63% | 4.08 | -4.63% | 0% | -1.94% | +0.6% | -2.5% | 0 | 0 |

## Paper lanes

The real-money profile's rules in paper mode, on $100. A mover is added as a buy pick, and every check still has to pass.

| Lane | Closed trades | P&L | Balance | Tokens looked at | Bought |
|---|---:|---:|---:|---:|---:|
| movers_signal (Movers: profile as it is) | 0 | $+0.00 | – | 3 | 0 |
| movers_holders (Movers: holders classified) | 0 | $+0.00 | – | 3 | 0 |

## Holder concentration

*Raw*: what the live 30% rule reads. *Set aside*: pools, burn, vesting, bridges, likely exchanges. The 30% rule isn't changed anywhere but the movers_holders paper lane.

| Coin | Raw top 10 | Without set-asides | Vesting | Treasury-like | Pools | Likely exchange | Would it pass, holders classified? |
|---|---:|---:|---:|---:|---:|---:|---|
| BIRB | 89.2% | 22.9% | 71.8% | 5.5% | 0.0% | 2.6% | no: insider networks hold 107%; rugcheck score 54 |

## Outside Solana

The last pass of the whole top 1,000, at 10-30 21:38: 30 top gainers, 5 on Solana.

| Category | Top gainers | Up 20% or more |
|---|---:|---:|
| Solana, tradable | 3 | 3 |
| centralized exchanges | 7 | 7 |
| unsupported chain | 18 | 4 |
| Solana, under +20% | 2 | 0 |

| Coin | 24h | Volume | Chains | Category | Why |
|---|---:|---:|---|---|---|
| BABY | +68.0% | $0.8M | robinhood | unsupported chain | on robinhood |
| IDOL | +58.8% | $57.8M | binance-smart-chain | unsupported chain | on binance-smart-chain (BNB Chain: archived 30 Oct) |
| AIN | +47.6% | $19.8M | binance-smart-chain | unsupported chain | on binance-smart-chain (BNB Chain: archived 30 Oct) |
| BEAM | +44.7% | $205.9M | avalanche, base, binance-smart-chain, ethereum | centralized exchanges | 97% of volume on centralized exchanges (top: upbit) |
| WET | +35.2% | $21.2M | solana | Solana, tradable | pool $822k |
| LSK | +33.3% | $44.6M | base, ethereum, hyperevm, hyperliquid, lisk | centralized exchanges | 100% of volume on centralized exchanges (top: binance) |
| MAGMA | +30.4% | $2.2M | sui | centralized exchanges | 100% of volume on centralized exchanges (top: bitget) |
| BIRB | +27.0% | $44.0M | solana | Solana, tradable | pool $808k |
| SIREN | +26.8% | $1.7M | binance-smart-chain | centralized exchanges | 100% of volume on centralized exchanges (top: kucoin) |
| PUMPCADE | +24.5% | $0.8M | solana | Solana, tradable | pool $551k |
| OP | +22.8% | $125.8M | optimistic-ethereum | centralized exchanges | 99% of volume on centralized exchanges (top: blofin_spot) |
| GWEI | +21.6% | $19.6M | binance-smart-chain, ethereum | unsupported chain | on binance-smart-chain, ethereum (BNB Chain, Ethereum: archived 30 Oct) |
| NIL | +21.0% | $46.0M | ethereum | centralized exchanges | 99% of volume on centralized exchanges (top: binance) |
| VEREM | +21.0% | $0.2M | binance-smart-chain | centralized exchanges | 100% of volume on centralized exchanges (top: mxc) |
| WOO | +19.3% | $6.0M | arbitrum-one, avalanche, base, binance-smart-chain, ethereum, fantom | Solana, under +20% | on Solana, under the signal's gain |
| MASK | +17.7% | $1.5M | solana | Solana, under +20% | on Solana, under the signal's gain |
| BLUR | +17.5% | $42.9M | ethereum | unsupported chain | on ethereum (Ethereum: archived 30 Oct) |
| STONKBROKER | +17.2% | $2.0M | robinhood | unsupported chain | on robinhood |
| EDEN | +17.1% | $2.8M | binance-smart-chain, ethereum | unsupported chain | on binance-smart-chain, ethereum (BNB Chain, Ethereum: archived 30 Oct) |
| RSR | +16.8% | $34.3M | arbitrum-one, base, energi, ethereum | unsupported chain | on arbitrum-one, base, energi (Base, Ethereum: archived 30 Oct) |
| SPK | +16.1% | $7.2M | ethereum | unsupported chain | on ethereum (Ethereum: archived 30 Oct) |
| JETT | +15.7% | $0.1M | binance-smart-chain | unsupported chain | on binance-smart-chain (BNB Chain: archived 30 Oct) |
| CYBER | +15.1% | $9.8M | binance-smart-chain, cyber, ethereum, optimistic-ethereum | unsupported chain | on binance-smart-chain, cyber, ethereum (BNB Chain, Ethereum: archived 30 Oct) |
| PENDLE | +14.8% | $71.4M | arbitrum-one, base, berachain, binance-smart-chain, ethereum, hyperevm | unsupported chain | on arbitrum-one, base, berachain (Base, BNB Chain, Ethereum: archived 30 Oct) |
| OSMO | +14.0% | $6.4M | cosmos, evmos, osmosis, secret | unsupported chain | on cosmos, evmos, osmosis |
| EIGEN | +13.8% | $42.6M | base, ethereum | unsupported chain | on base, ethereum (Base, Ethereum: archived 30 Oct) |
| HOT | +13.8% | $15.0M | arbitrum-one, base, energi, ethereum, harmony-shard-0, sora | unsupported chain | on arbitrum-one, base, energi (Base, Ethereum: archived 30 Oct) |
| ZRO | +13.7% | $148.9M | arbitrum-one, avalanche, base, binance-smart-chain, ethereum, optimistic-ethereum | unsupported chain | on arbitrum-one, avalanche, base (Base, BNB Chain, Ethereum: archived 30 Oct) |
| BNKR | +13.1% | $2.1M | base, robinhood | unsupported chain | on base, robinhood (Base: archived 30 Oct) |
| XPIN | +13.0% | $1.3M | binance-smart-chain | unsupported chain | on binance-smart-chain (BNB Chain: archived 30 Oct) |

## Data-quality warnings

- WET: RugCheck has no report for it, so every safety check reads unknown and it can't pass: that's missing data, not a failed check
- BIRB: RugCheck's insider figure is 107%: over 100%, so its networks overlap and the number can't be taken at face value
- PUMPCADE: RugCheck has no report for it, so every safety check reads unknown and it can't pass: that's missing data, not a failed check

## What this can't tell you

- Detection can be up to 15 minutes late, on top of however old CoinGecko's own figure is.
- These are model costs, not real fills. Jupiter's quote at detection is logged as a check on them.
- Forward prices are DexScreener's, 45 to 90 seconds old, polled every 60 seconds, so short spikes between polls are missed.
- A coin's first sighting only goes back as far as the bot's tapes. Coins off the top of the market-cap list never appear.
- Holder kinds come from RugCheck's labels and each owner's on-chain program. A treasury held in an ordinary wallet looks like an ordinary wallet.

## The list right now

| Coin | Rank by market cap | 24h | 1h | Volume | Solana address |
|---|---:|---:|---:|---:|---|
| BIRB | 745 | +24.3% | -0.1% | $53.9M | yes |
| PUMPCADE | 904 | +20.8% | +1.2% | $0.8M | yes |
| AVA | 764 | +17.6% | +0.2% | $14.5M | yes |
| WOO | 814 | +16.0% | +0.7% | $6.1M | yes |
| MASK | 927 | +12.1% | -1.4% | $1.5M | yes |
| WCT | 923 | +9.1% | +0.3% | $6.7M | yes |
| DEP | 657 | +9.1% | +0.5% | $0.5M | yes |
| PYTH | 103 | +9.0% | +0.4% | $44.6M | yes |
| HOME | 772 | +8.4% | -0.9% | $3.2M | yes |
| SANC | 804 | +8.4% | +0.1% | $0.2M | yes |
| LINK | 15 | +8.0% | -0.2% | $509.8M | yes |
| PNUT | 521 | +7.9% | -0.3% | $6.7M | yes |
| AUDIO | 832 | +7.9% | +1.5% | $5.1M | yes |
| NPC | 233 | +7.5% | -0.1% | $3.2M | yes |
| AAVE | 49 | +7.5% | +0.3% | $291.7M | yes |
| POPCAT | 531 | +6.9% | -1.5% | $8.5M | yes |
| HOLO | 454 | +6.9% | +0.0% | $1.8M | yes |
| RHEA | 834 | +6.8% | +0.6% | $0.7M | yes |
| BONK | 146 | +6.7% | +0.6% | $30.7M | yes |
| TNSR | 808 | +6.6% | -0.3% | $3.0M | yes |
| AIXBT | 932 | +6.0% | -0.5% | $2.8M | yes |
| $INF8 | 459 | +5.6% | -0.7% | $0.2M | yes |
| FARTCOIN | 236 | +5.6% | -0.5% | $24.7M | yes |
| GALA | 299 | +5.6% | -0.9% | $11.3M | yes |
| WIF | 186 | +5.5% | -0.6% | $42.3M | yes |
| PENGU | 113 | +5.3% | -1.3% | $103.1M | yes |
| IO | 412 | +5.3% | -0.6% | $8.0M | yes |
| VIRTUAL | 119 | +5.3% | -0.3% | $41.1M | yes |
| RENDER | 81 | +5.2% | -1.0% | $40.9M | yes |
| 2Z | 218 | +5.2% | -0.7% | $4.1M | yes |

## Hindsight: from the bot's own first flag

**This can't judge any rule.** These coins are here because they went on to be movers, so of course many look like misses. It's the tapes from the first time a lane flagged each one, gross then after costs on $3.

| Coin | First flag | Entry | 5m | 15m | 30m | 1h | 4h | 24h | Best | Worst | What stopped it |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| WET | 10-29 04:17 (main, spike 9.5×) | $0.05283 | +0.0% / -2.7% | -0.0% / -2.7% | +0.2% / -2.5% | -0.8% / -3.4% | -0.8% / -3.4% | – | +2.3% | -1.8% | not enough price history to measure volatility yet |
| BIRB | 10-30 00:00 (real_next, spike 2.3×) | $0.07245 | +0.3% / -2.3% | +2.7% / +0.0% | +2.7% / +0.0% | +3.0% / +0.3% | +3.7% / +0.9% | – | +44.0% | -0.3% | top 10 wallets hold 89% |
