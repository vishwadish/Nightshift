# Walk-forward, development period: 2497 pump.fun graduations evaluated

Graduations 2026-06-28 to 2026-09-25 (America/New_York), 30 a day sampled. The hold-out (2026-09-26 through 2026-10-26) isn't in this report.

**Accounting:**

- sampled: 2500
- evaluated: 2497
- of them, fewer than 20 candles: 1314
- never traded after graduating: 3
- signals with no exit in the first fetch: 2
- pools fetched again for them: 0
- never traded again, counted as -100%: 2

## Costs: median fills

| candidate | trades (tokens, days) | avg % a trade | median | won | P&L on $100 | halves | weeks + | worst day | max DD | avg w/o top 3 | top token | vs baseline, same token-days |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | 222 (117, 85) | -1.07 | -0.24 | 50% | -7.63 | -0.20 / -1.94 | 5 of 13 | -3.27% | 14.8% | -2.93 | - | - |
| spike3 | 201 (104, 83) | -3.00 | -2.04 | 46% | -17.04 | -1.88 / -4.11 | 4 of 13 | -2.83% | 19.5% | -4.41 | - | -2.80 pts on 199 |
| regime_breadth | 213 (109, 85) | -0.65 | -0.42 | 49% | -4.79 | -0.23 / -1.06 | 6 of 13 | -3.27% | 13.7% | -2.58 | - | +0.00 pts on 213 |
| regime_sol | 158 (86, 75) | -1.66 | -1.01 | 47% | -8.12 | -1.59 / -1.73 | 4 of 13 | -3.05% | 13.2% | -4.01 | - | -3.91 pts on 156 |
| rolling | 218 (116, 85) | -0.75 | -0.24 | 50% | -5.54 | +0.59 / -2.09 | 5 of 13 | -3.32% | 14.2% | -2.64 | - | -0.07 pts on 218 |
| night | 137 (64, 70) | -1.91 | -1.21 | 46% | -8.00 | -0.79 / -3.02 | 5 of 13 | -2.43% | 11.8% | -4.64 | - | -3.23 pts on 137 |

Pre-registered checks (those a backtest can check):

- **baseline**: fails: positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit
- **spike3**: fails: positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit
- **regime_breadth**: fails: positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit
- **regime_sol**: fails: 100+ trades in distinct tokens, positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit
- **rolling**: fails: positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit
- **night**: fails: 100+ trades in distinct tokens, positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit

Choosing each week the candidate that did best over the previous 4 weeks, then trading it that week: 120 trades, avg -3.16% a trade.

Baseline exits: {'time': 96, 'stop': 72, 'target': 34, 'trail': 19, 'never traded again': 1}.
Baseline's wild trades (looked at after the fact, not pre-registered): 136, avg -2.21% a trade.
Baseline's quick trades (looked at after the fact, not pre-registered): 86, avg +0.74% a trade.

## Costs: p75 fills

| candidate | trades (tokens, days) | avg % a trade | median | won | P&L on $100 | halves | weeks + | worst day | max DD | avg w/o top 3 | top token | vs baseline, same token-days |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| baseline | 222 (117, 85) | -2.36 | -2.23 | 45% | -15.20 | -1.04 / -3.68 | 4 of 13 | -3.32% | 21.1% | -4.20 | - | - |
| spike3 | 201 (104, 83) | -4.02 | -3.05 | 43% | -21.98 | -2.83 / -5.20 | 3 of 13 | -2.82% | 24.0% | -5.42 | - | -2.79 pts on 199 |
| regime_breadth | 213 (109, 85) | -1.95 | -2.34 | 45% | -12.35 | -1.05 / -2.84 | 5 of 13 | -3.32% | 18.5% | -3.86 | - | +0.00 pts on 213 |
| regime_sol | 158 (86, 75) | -3.11 | -3.01 | 44% | -14.20 | -2.46 / -3.75 | 4 of 13 | -3.10% | 18.3% | -5.44 | - | -3.89 pts on 156 |
| rolling | 208 (111, 85) | -2.54 | -2.60 | 44% | -15.32 | -0.24 / -4.85 | 4 of 13 | -3.37% | 22.4% | -4.51 | - | -0.88 pts on 208 |
| night | 137 (64, 70) | -3.41 | -3.03 | 41% | -13.47 | -1.62 / -5.17 | 5 of 13 | -2.32% | 16.7% | -6.12 | - | -3.19 pts on 137 |

Pre-registered checks (those a backtest can check):

- **baseline**: fails: positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit
- **spike3**: fails: positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit
- **regime_breadth**: fails: positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit
- **regime_sol**: fails: 100+ trades in distinct tokens, positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit
- **rolling**: fails: positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit
- **night**: fails: 100+ trades in distinct tokens, positive in both halves, positive in most weeks, positive without the best 3, no token over a third of the profit

Choosing each week the candidate that did best over the previous 4 weeks, then trading it that week: 123 trades, avg -4.31% a trade.

Baseline exits: {'time': 95, 'stop': 73, 'target': 34, 'trail': 19, 'never traded again': 1}.
Baseline's wild trades (looked at after the fact, not pre-registered): 136, avg -3.36% a trade.
Baseline's quick trades (looked at after the fact, not pre-registered): 86, avg -0.77% a trade.

