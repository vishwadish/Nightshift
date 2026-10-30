# The hold-out, opened once: quick-only

Opened 2026-10-29 21:04:50 EDT at commit 259996570d7b, as pre-registered in logs/research/PREREGISTERED-2026-10-29-quick-only.md. Graduations 2026-09-26 through 2026-10-26 (America/New_York).

**Accounting:**

- sampled: 925
- evaluated: 924
- of them, fewer than 20 candles: 587
- no opening reserve (liquidity can't be rebuilt): 1
- signals with no exit in the first fetch: 0
- pools fetched again for them: 0
- never traded again, counted as -100%: 0

## Verdict: REJECTED

| check | result | value |
|---|---|---|
| at least 20 trades in distinct tokens | pass | 21 tokens |
| positive average at median and at p75 costs | FAIL | -2.79% / -4.45% a trade |
| positive in both 15-day halves | FAIL | -3.86% / -2.11% a trade (14 / 22 trades) |
| positive in a majority of hold-out weeks | FAIL | 1 of 5 weeks |
| positive after removing the best three | FAIL | -4.21% |
| no token over a third of the profit | FAIL | None |
| worst day no worse than -5% | pass | -1.81% |
| max drawdown no worse than the development baseline | pass | 4.12% against 14.8% |

Median costs: 36 trades, avg -2.79% a trade, median 1.1%, won 58%, P&L $-2.99 on $100, exits {'time': 27, 'target': 5, 'stop': 4}.
p75 costs: 36 trades, avg -4.45% a trade, P&L $-4.72 on $100.

Per the pre-registration: failing any check rejects it, and the hold-out isn't searched for another subgroup. It has now been used and can't test anything else.
