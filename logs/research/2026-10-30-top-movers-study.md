# Solana top movers: 30-day event study (30 Oct 2026)

**Exploratory, and it doesn't count toward any test.** It applies the signal fixed in `PREREGISTERED-2026-10-30-top-movers.md`, with no threshold chosen from these results: top 30, at least $50,000 of volume, at least +20% in 24h, one episode per 24 hours off the signal. Entry is the next hour's price.

Today's top 245 `solana-ecosystem` coins, 2026-09-30 to 2026-10-30, hourly: 112 episodes in 55 coins. Cost 88 credits.

## After the signal

Gross is before costs. Costs are a flat 2.66% for a $3 trade (the paper-fill model, pools over $133k), or 0.76% at $100. Excess is against the median of all 245 coins over the same hours.

| Horizon | n | Coins | Days | Mean gross | 95% (by day) | Median | Up | Mean excess | 95% (by day) | After $3 costs | After $100 costs | 1st half | 2nd half | Without best 3 | Avg best | Avg worst |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1h | 109 | 55 | 30 | -0.06% | -1.11 to +1.01 | -0.27% | 48% | -0.01% | -1.05 to +1.05 | -2.72% | -0.82% | -0.57% | +0.45% | -0.63% | +1.6% | -1.7% |
| 4h | 109 | 55 | 30 | -0.86% | -3.20 to +1.14 | -0.89% | 42% | -0.72% | -3.00 to +1.28 | -3.52% | -1.62% | -0.93% | -0.80% | -1.72% | +3.3% | -4.0% |
| 24h | 107 | 55 | 29 | -1.94% | -5.60 to +1.72 | -4.43% | 35% | -1.47% | -5.01 to +2.26 | -4.60% | -2.70% | -0.65% | -3.20% | -3.98% | +11.7% | -10.2% |

## By the size of the gain when it was detected

Descriptive only: this isn't a search for a better threshold, and none may be taken from it. Mean gross, with the number of episodes.

| 24h gain at detection | n | 1h | 4h | 24h | 24h median | 24h up |
|---|---:|---:|---:|---:|---:|---:|
| +20% to +30% | 89 | -0.22% | -0.55% | -0.52% | -4.22% | 34% |
| +30% to +50% | 18 | +2.36% | +3.63% | -1.36% | -1.97% | 44% |
| +50% to +100% | 3 | -4.50% | -9.23% | -1.84% | -11.57% | 33% |
| +100% to +∞ | 2 | -6.94% | -40.06% | -67.62% | -67.62% | 0% |

## Best and worst at 24 hours

| Coin | Detected | Gain at detection | 24h later | Best | Worst |
|---|---|---:|---:|---:|---:|
| moonbirds | 10-23 05:00 | +22% | +126.8% | +172.7% | -4.1% |
| zerebro | 10-14 10:00 | +22% | +41.0% | +45.7% | +0.0% |
| nullmask | 10-01 22:00 | +60% | +38.5% | +67.6% | -7.4% |
| orca | 10-05 20:00 | +20% | +35.3% | +37.6% | -0.4% |
| doodles | 10-20 11:00 | +30% | +30.4% | +128.5% | +0.0% |
| verse-world | 10-21 18:00 | +821% | -80.2% | +0.0% | -80.3% |
| cortex-2 | 10-16 00:00 | +135% | -55.0% | +0.0% | -55.9% |
| threshold-network-token | 10-24 21:00 | +60% | -32.4% | +0.0% | -33.5% |
| capybobo | 10-20 22:00 | +37% | -26.9% | +5.3% | -30.3% |
| pocket-network | 10-26 23:00 | +21% | -23.3% | +15.9% | -23.3% |

## What this can't tell you

- **Survivorship flatters every number.** These are the coins in the top 245 today. Anything that collapsed and fell off the list isn't here, and coins that rose into it recently are.
- It's one month of one market, and movers on the same day move together. That's why the intervals resample whole days.
- Hourly prices: no 5, 15 or 30-minute result, and an entry up to an hour later than a real one. Moves inside the hour are missed, so the best and worst figures understate the swings.
- No history of liquidity or of the safety checks, so costs are a flat estimate and no rule is applied: this is the raw signal, not what Nightshift's rules would have bought.
