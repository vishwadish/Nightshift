# Pre-registered: CoinGecko top movers (written 30 Oct 2026, before the first poll)

**The question.** A coin showing on CoinGecko's top gainers has already risen. Does it still have a move left that Nightshift
could trade, after fees, slippage and delay? Paper only. Nothing here changes real money, which stays paused.

**Written before any of it ran.** One look at the list on 30 Oct (13 of the top 30 were up 20% or more) was used to check the
endpoint works. No forward returns had been measured when these rules were fixed. Nothing here changes once results come in. A
different threshold, horizon or cost model is a new document and a new count.

## The signal

- **Universe:** CoinGecko's `solana-ecosystem` category, top 250 by market cap, polled every 15 minutes. The full top 1,000 every
  6 hours, to count what's outside Solana.
- **A mover:** in the top 30 of that list by 24h change, with at least $50,000 of 24h volume and at least **+20%** in 24h. Those
  are the filters of CoinGecko's own gainers endpoint, which this plan can't call, plus the 20%.
- **One episode per run:** a coin opens a new episode only after at least 24 hours off the signal.
- **Detection** is the poll that first sees it. **Entry** is the first price at least 60 seconds later.
- **Costs:** $3 a trade, charged through the paper-fill pool model on both legs (`nightshift/amm.py`, `exec.dex_fee_tiers`,
  `exec.network_fee_usd`), at the pool's liquidity at entry and at exit.

## What's measured

Net return, maximum gain and maximum drop from entry at 5 minutes, 15 minutes, 30 minutes, 1 hour, 4 hours and 24 hours. **1 hour
and 4 hours are the primary horizons:** the others are reported and can't pass or fail anything. A mark measured late (the process
was down) doesn't count. Excess return is measured against the median move of the same list over the same window.

## Two paper lanes

Both use `config/real_profile.toml` as it stands, in paper mode, on $100 of paper money, with its stops, exits and limits.
A mover is added as a "buy" pick, so every check still has to pass, including the 30% top-10 limit, and the no-chase rule can make
it wait. Neither lane can place a real trade.

- `movers_signal`: the profile as it is.
- `movers_holders`: one change, in this lane only. Top-10 concentration leaves out liquidity pools, burn addresses, vesting
  contracts, bridges and likely exchange wallets, and RugCheck's danger flags that only restate raw concentration are dropped. The
  30% limit is unchanged. Treasury-like and program-controlled wallets, insiders and ordinary holders still count. So does every
  other check, including RugCheck's score and insider networks.

## What would count as usable

Judged only on episodes after the count starts: **the first poll after this document is on GitHub**.

**A. Is the signal predictive?** All of these, on coins Nightshift could trade (`solana_tradable`), at the 1-hour or the 4-hour
horizon, the same one for all:

1. At least 50 episodes in at least 40 different coins, over at least 20 days.
2. Mean net return above zero, and the 95% interval (resampled by day) above zero.
3. Mean excess return over the list's median above zero.
4. Positive in both halves of the period, and without the 3 best episodes.
5. No coin over a third of the total profit.

**B. Could the rules trade it?** `movers_signal` meets the existing gate in `logs/research/PREREGISTERED-2026-10-29.md`: 100 closed
trades in different tokens over 20 days or more, and its other tests, against `real_next`.

**C. Is the holder change better?** At least 30 closed trades that `movers_holders` made and `movers_signal` didn't. They made money
in total, in both halves, and without their 3 best.

**If A fails,** top-mover monitoring has no usable predictive value and it's archived. **If A passes and B doesn't,** it stays a watch
list at most. **Passing changes nothing by itself:** any step toward real money needs its own review and restarts the gate.

## Known limits, stated now

- Detection can be up to 15 minutes late, and the list is mostly coins with a market cap in the top few thousand. Brand-new
  memecoins usually aren't on it.
- A token whose pool disappears has no exit price. Those episodes are counted and listed apart, not averaged in.
- It can't test what a real order would have filled at. Jupiter's quote for the round trip is logged at detection as a check on
  the cost model.
