> **A sample, from a 30-minute paper run on 30 Oct. It counts toward nothing.** To exercise the whole pipeline on real tokens, it re-read the channel's four latest calls, up to 37 hours old. So they're all marked late, which is why they aren't scored and why the polling delay below reads as a day or more: in a real run it's about a minute. No new call was posted during the run, so the lanes had nothing to decide.

# Telegram discovery: paper experiment

2026-10-31 02:51 UTC. Experiment `telegram-discovery-1`, started 10-31 02:14 UTC. Channel: t.me/faycalldegen.

Paper only: no real order can come from this. **A Telegram post is never a reason to buy, and this claims nothing until the pre-registered test (logs/research/PREREGISTERED-2026-10-30-telegram-discovery.md) has been passed on the full sample.**

## Posts

4 posts processed, with 23 contracts known, including those from before the start, which are never scored.

| Post | Count |
|---|---:|
| A first-time call | 4 (4 contracts) |
| Repeats a contract already called | 0 |
| Only a result (X4, 12x) | 0 |
| Claims a result, or a recap | 0 |
| Edited claim | 0 |
| EVM or Robinhood Chain only | 0 |
| No contract | 0 |
| Malformed addresses rejected | 0 |

## Who saw it first

Telegram's post against the Solana bot's own feeds. Our polling delay: median 119060 s, longest 132305 s.

| | Tokens |
|---|---:|
| Already known to Nightshift when posted (Telegram was later) | 1 |
| Telegram first, Nightshift saw it later | 0 |
| Only Telegram: Nightshift never saw it | 3 |

## Untradeable or missing data

Reported here, and never dropped. These can't be scored, and can't count as a win.

| | Tokens |
|---|---:|
| Tradable by the rules when first checked | 0 |
| no market anywhere | 0 |
| pool or launch curve under the $30k minimum | 4 |
| no route on Jupiter | 0 |
| a round trip over 4% | 0 |
| Jupiter couldn't be asked | 0 |
| Seen too late to score (over 10 min after the post) | 4 |
| Turned away: the watch list was full | 0 |

## Results

Net of costs, from each lane's decision, at each simulated delay. Lane A is every scoreable call copied blindly, including small pools and launch curves the rules wouldn't touch: for reference only, and it can't pass anything.

| Lane | Delay | Cost | Trades | Mean | Median | Up | Total on $3 a trade | Max drawdown | Largest winner's share | Without it | 1st half | 2nd half |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A: blind copy (reference) | 1 min | normal cost | 0 | – | – | – | – | – | – | – | – | – |
| A: blind copy (reference) | 1 min | bad-case cost | 0 | – | – | – | – | – | – | – | – | – |
| A: blind copy (reference) | 5 min | normal cost | 0 | – | – | – | – | – | – | – | – | – |
| A: blind copy (reference) | 5 min | bad-case cost | 0 | – | – | – | – | – | – | – | – | – |
| B: existing rules | 1 min | normal cost | 0 | – | – | – | – | – | – | – | – | – |
| B: existing rules | 1 min | bad-case cost | 0 | – | – | – | – | – | – | – | – | – |
| B: existing rules | 5 min | normal cost | 0 | – | – | – | – | – | – | – | – | – |
| B: existing rules | 5 min | bad-case cost | 0 | – | – | – | – | – | – | – | – | – |
| C: + wallet flow | 1 min | normal cost | 0 | – | – | – | – | – | – | – | – | – |
| C: + wallet flow | 1 min | bad-case cost | 0 | – | – | – | – | – | – | – | – | – |
| C: + wallet flow | 5 min | normal cost | 0 | – | – | – | – | – | – | – | – | – |
| C: + wallet flow | 5 min | bad-case cost | 0 | – | – | – | – | – | – | – | – | – |
| D: + depth and crash | 1 min | normal cost | 0 | – | – | – | – | – | – | – | – | – |
| D: + depth and crash | 1 min | bad-case cost | 0 | – | – | – | – | – | – | – | – | – |
| D: + depth and crash | 5 min | normal cost | 0 | – | – | – | – | – | – | – | – | – |
| D: + depth and crash | 5 min | bad-case cost | 0 | – | – | – | – | – | – | – | – | – |
| E: flow, depth and crash | 1 min | normal cost | 0 | – | – | – | – | – | – | – | – | – |
| E: flow, depth and crash | 1 min | bad-case cost | 0 | – | – | – | – | – | – | – | – | – |
| E: flow, depth and crash | 5 min | normal cost | 0 | – | – | – | – | – | – | – | – | – |
| E: flow, depth and crash | 5 min | bad-case cost | 0 | – | – | – | – | – | – | – | – | – |

## Lane A: what every call did next

From the first observable price, before costs.

| After | n | Mean | Median | Up | Avg best | Avg worst | Late |
|---|---:|---:|---:|---:|---:|---:|---:|
| 1m | 4 | +0.0% | +0.0% | 0% | +0.0% | +0.0% | 0 |
| 5m | 4 | +0.0% | +0.0% | 0% | +0.0% | +0.0% | 0 |
| 15m | 4 | +2.5% | +0.0% | 25% | +4.0% | +0.0% | 0 |

## Weekly

Net at normal cost, $ on $3 a trade, at the 1-minute delay.

| Lane | no trades yet |
|---|---:|
| B: existing rules | – |
| C: + wallet flow | – |
| D: + depth and crash | – |
| E: flow, depth and crash | – |

## Why each lane refused

| Lane | Tokens flagged | Decisions | Passed | Refused | Refused on missing data | Most common reasons |
|---|---:|---:|---:|---:|---:|---|
| B: existing rules | 0 | 0 | 0 | 0 | 0 | – |
| C: + wallet flow | 0 | 0 | 0 | 0 | 0 | – |
| D: + depth and crash | 0 | 0 | 0 | 0 | 0 | – |
| E: flow, depth and crash | 0 | 0 | 0 | 0 | 0 | – |

## What each added check did

Lane B's trades that the other lanes refused, and how those trades did: a negative figure means the check saved money. At the 1-minute delay, normal cost.

| Lane | B's trades it refused | Their mean | B's trades it kept | Their mean |
|---|---:|---:|---:|---:|
| C: + wallet flow | 0 | – | 0 | – |
| D: + depth and crash | 0 | – | 0 | – |
| E: flow, depth and crash | 0 | – | 0 | – |

## The pre-registered test

- **B: existing rules: not passed.** 4 of 4 not met, including: At least 28 days (0.0 days); At least 100 scoreable first-time calls (0); 1-minute delay: at least 30 scored trades (0).
- **C: + wallet flow: not passed.** 4 of 4 not met, including: At least 28 days (0.0 days); At least 100 scoreable first-time calls (0); 1-minute delay: at least 30 scored trades (0).
- **D: + depth and crash: not passed.** 4 of 4 not met, including: At least 28 days (0.0 days); At least 100 scoreable first-time calls (0); 1-minute delay: at least 30 scored trades (0).
- **E: flow, depth and crash: not passed.** 4 of 4 not met, including: At least 28 days (0.0 days); At least 100 scoreable first-time calls (0); 1-minute delay: at least 30 scored trades (0).

Nothing above says this makes money. That can only be claimed for a lane that has passed everything here on the full sample.

## Each call

| Post | Called (UTC) | Contract | First price | 1-min entry | Liquidity | Market cap | Liq / cap | Distinct buyers | Largest buyer | Churn | 6h | 12h | 24h | Nightshift's rules said | Lanes that bought | Blind copy, 1 min |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---:|
| [9265](https://t.me/faycalldegen/9265) | 10-30 23:45 | `7hA2np5J82TY5FoJ4dKMoaPceQDd1QutYU1iwQKememe` | $9.13447e-06 | – | $2,438 | – | – | – | – | – | – | – | – | liquidity $2.4k | none | thin_pool |
| [9264](https://t.me/faycalldegen/9264) | 10-30 06:08 | `C4Uj6tm6BR1YveN1mtkE54zuN8QJomXYb5c2jFjuHYPE` | $3.91139e-06 | – | $3,491 | $3,903 | – | – | – | – | – | – | – | liquidity $3.5k | none | thin_pool |
| [9262](https://t.me/faycalldegen/9262) | 10-29 17:10 | `8Lgivur5fsuYUvG7bJkryjfuvQwCkLDTcFcWJ9A9pump` | $2.90853e-06 | – | $2,908 | $2,798 | – | – | – | – | – | – | – | liquidity $2.9k | none | thin_pool |
| [9261](https://t.me/faycalldegen/9261) | 10-29 13:30 | `Em9pfyKaCv5Fw5hJYULiyMoknCUgU3ChJ2GNX2Vibeta` | $2.964e-06 | – | $5,359 | $2,964 | – | 0 | – | – | – | – | +0.6% | liquidity $5.4k | none | thin_pool |

## API use

| Source | Calls | Failures |
|---|---:|---:|
| dexscreener | 64 | 0 |
| geckoterminal | 2 | 0 |
| jupiter | 63 | 0 |
| telegram | 33 | 0 |

Paid CoinGecko credits today: 0 of 30 allowed, and only when the free tier refused.

## Data-quality warnings

- Post 9265: RugCheck has no report for it, so every safety check reads unknown and it can't pass: that's missing data, not a failed check
- Post 9264: RugCheck has no report for it, so every safety check reads unknown and it can't pass: that's missing data, not a failed check
- Post 9262: RugCheck has no report for it, so every safety check reads unknown and it can't pass: that's missing data, not a failed check
- Post 9261: RugCheck has no report for it, so every safety check reads unknown and it can't pass: that's missing data, not a failed check
