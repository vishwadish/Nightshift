# Pre-registered: the real-money gate and four experiments (29 Oct 2026, before any of their results)

Written after the re-audit. Nothing here changes once results come in. A change means a new document with a new start
date, and the count starts again.

## The lanes (config/compare.toml)

| lane | what it is | one change against real_next |
|---|---|---|
| `real_next` | config/real_profile.toml, exactly what `run --trade real` runs | (the baseline) |
| `exp_regime` | + market-mood filter | `risk.breadth_min_up=0.45`: no new buys while under 45% of liquid tokens are up over 30 min |
| `exp_confirm` | + confirmation | `exec.confirm_polls=1`: buy only if the spike still holds one 15 s poll later |
| `exp_spike3` | + stronger signal | `scanner.min_vol_spike=3`: 5-min volume ≥ 3× the hour's average |
| `exp_rolling` | + rolling pause | `risk.rolling_trades=10`, `rolling_loss_pct=3`, `rolling_pause_min=360` |

**The rolling pause, exactly:**
- When a trade closes, the bot sums the P&L of the last 10 closed trades.
- If they lost more than 3% of the closed equity at that moment, there are no new entries for 360 minutes.
- Exits keep running.
- The window rolls: the same trades count again after the pause.
- It's separate from the existing 4-losses-in-a-row pause, which stays.

**The count:** it starts at 29 Oct 20:00 local (EDT). All lanes share one feed: same tokens, same polls, real Jupiter quotes, point-in-time safety data.

## Promotion criteria (all must hold)

For any lane, the baseline included, to count as having an edge:
1. At least **100 closed trades in distinct tokens**, over at least **20 distinct days**.
2. Positive after costs in **both chronological halves**.
3. Positive in a **majority of weekly windows**.
4. An experiment must also have **better paired expectancy than `real_next`** on the same token-days (tokens both lanes saw that day).
5. **Worst day no worse than −5%** of equity.
6. **Max drawdown no worse than `real_next`'s.**
7. Still positive **after removing the best 3 trades**.
8. **No token more than a third** of total profit.

## Then

**If an experiment passes,** it doesn't combine with another until both have passed on their own. A combination is a new pre-registered lane.

**Real money** needs `real_next` (or a lane that replaces it in the profile, which restarts the gate) to pass. Then two weeks of tiny real trading (GOING_LIVE.md), on the same tests.

**Historical tests** (walk-forward on CoinGecko history) can narrow the list of candidates. They don't replace this forward run.

## What isn't evidence

Neither of these counts toward a gate:
- **Results from before 29 Oct 20:00.** Their safety reports have no fetch time, and the rules were chosen on 28 Oct.
- **Anything run with `replay --exploratory`.**
