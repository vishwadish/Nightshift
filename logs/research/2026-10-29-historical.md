# The historical test (29 Oct): the real-money profile on an unbiased universe

Code: `nightshift/research/` (universe, sim, walkforward, clock) and `tools/research/hist.py`. The full tables are in
`logs/research/hist-report-development.md` (in git). The raw data, `logs/research/hist/` (~53 MB), isn't in git.

## The data

- **The universe.** pump.fun graduations read from the chain (Helius, pump.fun's migration authority), one random 10-minute window in each 4-hour block, for 120 days:
  - 6,676 graduation transactions, 5,080 tokens;
  - dead ones included, because a token can't choose its window.
- **The sample.** 30 a day, seeded: 3,425 tokens.
- **History.** CoinGecko 5-minute pool candles from graduation, for up to about 2 weeks while a token trades, and SOL/BTC hourly.
- **Liquidity.** Rebuilt from each pool's own opening reserves (most open with 206.9M tokens and 67.4 SOL), with x·y = k, since the LP is burned. Only 14% of graduations ever reach the $30k floor.
- **Dates, frozen in code (America/New_York).** Tokens are grouped by graduation week, so none crosses a split.
  - Development: graduations 28 Jun – 25 Sep 2026 (13 weeks).
  - Hold-out: 26 Sep – 26 Oct 2026, untouched until `PREREGISTERED-2026-10-29-quick-only.md` was pushed.
- **Costs.** Pool fee or the slippage measured on our 292 buys and 257 sells, whichever is larger. Two levels: the median, and the 75th percentile.

## Accounting: development period

- 2,500 tokens sampled; 3 never traded after graduating; **2,497 evaluated**.
- That includes the 1,314 with fewer than 20 candles. A first version left them out, dropping one valid quick signal that lost about 30%.
- 2 signals had no exit in the candles. Fetching again found no later trades, so both count as **−100%**. A first version dropped them silently.

## Results: development period, as pre-registered

The baseline is the real-money profile's entry and exits. Portfolio: 3 slots, 3% a trade, one trade per token a day,
5% daily limit.

| candidate | trades (tokens) | avg % a trade, median costs | p75 costs | halves (median) | weeks positive |
|---|---|---|---|---|---|
| baseline | 222 (117) | −1.07 | −2.36 | −0.20 / −1.94 | 5 of 13 |
| 3× spike | 201 (104) | −3.00 | −4.02 | −1.88 / −4.11 | 4 of 13 |
| market-mood filter | 213 (109) | −0.65 | −1.95 | −0.23 / −1.06 | 6 of 13 |
| SOL not falling | 158 (86) | −1.66 | −3.11 | −1.59 / −1.73 | 4 of 13 |
| rolling pause | 218 (116) | −0.75 | −2.54 | +0.59 / −2.09 | 5 of 13 |
| 9 pm – 7 am only | 137 (64) | −1.91 | −3.41 | −0.79 / −3.02 | 5 of 13 |

- **None of the historically testable changes worked; one-poll confirmation remains prospective-only.** Every candidate fails "positive in both halves", "positive without the best 3" and "positive in most weeks".
- **Picking each week the candidate that did best over the previous 4 weeks loses:** −3.16% a trade.
- **The overnight edge in the earlier study doesn't hold.** That study (survivor tokens, today's liquidity) found it; on the unbiased universe, overnight is worse than all day.
- **The 3× spike is worse than 2×.**

## Looked at after the fact: not pre-registered, so a hypothesis only

The baseline's trades by playbook, at median costs:
- **wild** (pools < $133k): 136 trades, −2.21% a trade.
- **quick** ($133k+): 86 trades, +0.74% a trade.

The wild rules lose under every cost level. Quick-only is pre-registered for one test on the hold-out
(`PREREGISTERED-2026-10-29-quick-only.md`). Its result is in `hist-holdout-quick-only.md`, once it has run.

## Verdict

- **The real-money profile has no edge** on 90 days of unbiased history. Real money stays paused.
- **The real-money profile doesn't change** whatever the hold-out shows. Quick-only would need to pass the hold-out and then prospective paper testing.

**What this test can't see:**
- safety checks at the time of each trade (RugCheck history doesn't exist);
- the 15-second confirmation;
- real fills (stops can gap further than 5-minute candles show);
- tokens outside pump.fun graduations, or older than about 2 weeks.
