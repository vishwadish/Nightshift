# Pre-registered: Telegram discovery with stronger safety checks (written 30 Oct 2026)

**Experiment name:** `telegram-discovery-1`. Paper only. Real money stays paused and its profile isn't touched.

**The question.** `t.me/faycalldegen` (Degen Diary) sometimes finds early Solana runners, but copying it loses money: over its latest 24
days, buying one minute after a call averaged −6.18% a trade after costs, and five minutes after, −8.93% (+15% target, −30% stop, 45-minute
limit; 42 of 62 tokens had usable prices). So a call is treated only as a reason to look. Does a called token that then earns Nightshift's own
signal and passes stronger checks make money?

**Written before any forward results.** No threshold here was chosen from that 24-day sample or from any other result, and the channel's
posts were read only to learn their format. Nothing here changes once results come in. Any change means a new name, document and count.

**Start time:** the first poll after this document is on GitHub, saved as `started_at` in `state-tgcalls/calls.json` and printed on every
report. Posts before that only teach it which contracts were already called. They're never scored.

## What counts as a call

Read from the public page `t.me/s/faycalldegen` every 60 seconds. For each post, the quoted original inside a reply is removed first: only what
that post itself says counts. Then, in this order:

| Post | What happens |
|---|---|
| No valid Solana address, only an EVM or Robinhood Chain one | ignored: `evm_only` |
| No address and it reads as a result (`X4`, `12x`, `+340%`) | ignored: `result_only` |
| No address otherwise | ignored: `no_contract` |
| Edited, and it reads as a result, or first seen over 10 minutes after it was written | ignored: `edited_claim`; its contracts count as already called |
| It claims a result (a result figure with words like *did, hit, made, called, from*), is a recap, or lists 3 or more contracts with a result figure | ignored: `retrospective`; its contracts count as already called |
| Every address already called | ignored: `duplicate` |
| Otherwise | a **call**, one for each new address |

Text that fails base58 for 32 bytes is rejected and counted as malformed. Only the first public mention of a contract is a call. Original text, message
id, URL and UTC time are all kept, so any of these decisions can be checked. A post missed while the process was down and first seen over 10 minutes
late is still recorded as a call, marked late and left out of the latency results, and that count is reported. Whether it's late has nothing to do with how the token did.

## The lanes

Each has its own state folder, log, risk record and $100 of paper money. They read the same market prices and share nothing else. **A Telegram post
counts as confirmation in none of them.**

**Lane A, observation.** Every valid call. No trades at all. Records the price at 1, 5, 15, 30 and 60 minutes, 4 and 24 hours from the first observable
price, with the best and worst move from there. Many calls are still on a launch curve, with no pool on DexScreener: those are followed on Jupiter's price, so they aren't lost from the record.
Blind-copy results at each latency are shown for reference. They can't pass anything. A call is **scoreable** if it was seen within 10 minutes of the post and, at first look, Jupiter quoted a round trip costing at most 4%. Small pools and launch curves count: a $3 trade can be made there, most calls are there, and leaving them out would score only the survivors.

**Lane B, existing rules (`tg_b_rules`).** `config/real_profile.toml`, with only the `quick` playbook from `config/playbooks.toml` (+15% target, −30%
stop, 45-minute limit, 3% a trade). It buys only when the normal scanner flags the token (a 2× volume spike with 58% buyers and no chase, at least 60
minutes old) and it passes every safety, age, liquidity and limit rule. Plus a sell route: Jupiter must quote a round trip costing at most 4%, as real money requires.

**Lane C, flow (`tg_c_flow`).** B, plus from the pool's last 300 trades, over the last 5 minutes: at least **10 distinct buying wallets**, the largest buyer at most **30%** of buy volume,
at most **50%** of buy volume from wallets that also sold, and the 300 trades must reach back the whole 5 minutes.

**Lane D, depth and crash (`tg_d_depth`).** B, plus liquidity at least **5%** of market cap, and not down more than **30%** over 6 hours, **40%** over 12 hours, or **50%** over 24 hours.

**Lane E, combined (`tg_e_combined`).** B, C and D together.

**Exits:** the `quick` playbook's own: stop, target, time limit, and liquidity pulled by 30%.

No weighted score is used. Every added check can only refuse a trade: none can excuse a failed critical check.

## Missing information

Every one of these **refuses the trade** and is counted as missing data, never silently passed:

- Flow (C, E): no trades returned, or they don't cover the 5 minutes.
- Depth (D, E): market cap missing or zero, or liquidity over 100% of it (unreliable). Fully diluted value is never used in its place.
- Crash (D, E): no candle within 2 hours of the window's start, for a token old enough to have one. A token younger than a window has no such crash to measure: that one window doesn't apply.
- Sell route (B to E): Jupiter can't be asked, or has no route either way.

Everything is read at the moment of the decision and kept as it was then. Candles that hadn't closed by then aren't used. Nothing is re-read later.

## Costs and latency

Every lane's trades are scored from the moment the lane decided, at two delays: entry at the first price at least **60 seconds** later, and at least **300 seconds** later, within 2 minutes of that. Telegram's polling delay is already inside those times.

- **Normal cost:** Jupiter's quoted round trip for $3 at the decision (pool fees, price impact), plus $0.03 a leg of network and priority fee.
- **Bad-case cost:** twice that quote, plus the network fee, plus 2 percentage points.
- If Jupiter's quote can't be had in lane A, the paper-fill pool model stands in and that's marked. In B to E there's no trade without a quote.

**Tokens the rules can't trade are reported, and never dropped:** no market, a pool or launch curve under the $30k minimum, no route, or a quote over 4%. A trade whose pool then disappears (3 price checks in a row with no pool) is scored at **−95%**, as the paper model treats a vanished pool. A gap in this experiment's own data is reported as unscored.

## Pass or fail

Judged on each of lanes B to E separately. **Minimum sample: at least 4 weeks and at least 100 scoreable first-time calls in lane A, and at least 30 scored trades in the lane.** It keeps running if four weeks isn't enough. A lane passes only if every one of these holds, at both the 1-minute and the 5-minute delay:

1. Mean net return above zero at normal cost.
2. Mean net return above zero at bad-case cost.
3. Median trade above zero at normal cost.
4. Above zero at normal cost in both chronological halves.
5. Maximum drawdown at most 15% of the lane's $100, at normal cost.
6. No single trade over half of the total profit.
7. More than half the weeks positive at normal cost.
8. Mean net return still above zero without the largest winner.

**Passing doesn't make it profitable or change real money.** It earns a review. Until the full sample is in and every test passes, the report says so and claims nothing.

## Known limits, stated now

- A public page can be read only every so often, and a post can be edited or deleted before it's seen.
- The tests of result and recap wording are simple word rules. They'll sometimes be wrong. Every ignored post is kept with its text and reason, and the report counts them.
- Jupiter's quote is for that moment and that size, and a real fill can be worse.
- Prices are DexScreener's, or Jupiter's for a token with no pool there, read every 30 seconds, so moves between readings are missed. The trading lanes see only DexScreener's pools, as the real bot does.
- One channel over a few weeks is a small and possibly unrepresentative sample.
