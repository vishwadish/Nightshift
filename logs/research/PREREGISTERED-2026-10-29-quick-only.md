# Pre-registered: quick-only on the held-out month (29 Oct 2026, before the hold-out was opened)

A new document. `PREREGISTERED-2026-10-29.md`, which covers the paper lanes, is unchanged. Written after the
corrected development run (`hist-report-development.md`) and before anyone looked at the hold-out. The hold-out
is used **once**.

## Why this candidate

On the development period (graduations 28 Jun – 25 Sep 2026), the real-money profile lost: −1.07% a trade at
median costs, −2.36% at p75. None of the historically testable changes worked; one-poll confirmation remains
prospective-only.

Split after the fact, the baseline's trades in pools of $133k+ (the quick playbook) averaged +0.74% a trade (86 trades),
and those in smaller pools −2.21%. Because that came from looking at the results, it isn't evidence. This test is
where it becomes evidence or is dropped.

## The candidate, exactly

`QUICK_ONLY = sim.Rules("quick_only", min_liq=133_000.0)` in `tools/research/hist.py`:

- **Liquidity at the signal:** at least **$133,000** (rebuilt from the pool's graduation reserves).
- **The entry:** the existing quick entry. A 5-minute volume spike of at least 2× the hour's average, at least $3k in the candle, not up more than 10% in it, at least 2% per 10 minutes of movement, the pool at least 60 minutes old.
- **The exits:** **+15% target, −30% stop, 45-minute limit.**
- **Size and limits:** the same 3% sizing and account limits: 3 positions at most, 2 per playbook, one trade per token a day, a 5% daily loss limit.
- **Costs:** the same, the larger of the pool fee and the measured slip at the median, and again at the 75th percentile.
- **The rest:** the same portfolio constraints. **No wild trades. No other parameter changes.**

## The data

- **Graduations:** **26 Sep through 26 Oct 2026, America/New_York**, from the same frozen universe (`logs/research/hist/graduations.jsonl`, read 29 Oct) and the same seeded sample, 30 a day.
- **Every sampled token is evaluated.** A signal with no exit in the candles gets more candles fetched, and one whose token never traded again counts as −100%.

## The checks: one shot, all must pass

| # | check | measured on |
|---|---|---|
| 1 | at least **20 trades in distinct tokens** | median costs |
| 2 | **positive average** at **both** median and p75 costs | both |
| 3 | positive in **both 15-day halves**: tokens graduating 26 Sep – 10 Oct, and 11 Oct – 26 Oct | median costs |
| 4 | positive in a **majority of hold-out weeks**: 7-day blocks by graduation date from 26 Sep, the last one 3 days | median costs |
| 5 | positive **after removing the best three trades** | median costs |
| 6 | **no token more than a third** of total profit | median costs |
| 7 | **worst day no worse than −5%** of equity | median costs |
| 8 | **maximum drawdown no worse than the development baseline's 14.8%** | median costs |

`python tools/research/hist.py holdout` applies them. It refuses to run until this document and the code are
committed and pushed, and it refuses to run a second time.

## Then

- **If it fails any check, it's rejected.** The hold-out isn't searched for the next attractive subgroup. It has been used.
- **If it passes,** it becomes a paper lane next to `real_next`, under the paper gate of `PREREGISTERED-2026-10-29.md`.
- **The real-money profile doesn't change.** Real money stays paused. Quick-only would have to pass both this hold-out and prospective paper testing first.
