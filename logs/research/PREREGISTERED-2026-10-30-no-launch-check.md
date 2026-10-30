# Pre-registered: the real-money profile without its launch check (30 Oct 2026, before any of its results)

Written before this lane made a trade. Nothing here changes once results come in. A change means a new document with a
new start date, and the count starts again. `PREREGISTERED-2026-10-29.md` is untouched: its lanes and its count carry on.

## Why

The launch check refuses a coin when wallets that bought in a bundle held over 20% after its first 5 blocks, or the
creator's launch buy was over 10%. It joined the real-money profile on 29 Oct, on hindsight from coins traded on 28–29 Oct.
The next night pointed the other way:

| Sample | Coins the check refuses | Coins it keeps |
|---|---|---|
| Traded 28–29 Oct (why it was added) | −7.7% a trade (20 coins) | +1.3% a trade (16 coins) |
| `router` lane, 29 Oct 19:41 to 30 Oct 09:00 (no launch check, 10% a trade) | +8.7% a trade (11 closed trades) | +0.5% a trade (5 closed trades) |

Both samples are small, both were read after the fact, and they disagree. This lane gets the answer going forward, under the
real-money limits. Neither sample counts as evidence.

## The lane (config/compare.toml)

| lane | what it is | one change against `real_next` |
|---|---|---|
| `exp_nolaunch` | config/real_profile.toml with the launch check off | `rug.max_launch_bundle_pct=0`, `rug.max_launch_dev_pct=0` |

The two settings are one check, tested together. Everything else is `real_next`: 3% a trade, 3 positions (2 per playbook),
the same loss limits, one trade per token a day, and every other safety check, failing closed on missing data.

**The count** starts with this lane's first session, 30 Oct 09:09:49 EDT: the start of
`logs/dryrun/exp_nolaunch-20261030-090949.jsonl`. It shares one feed with the other lanes: same tokens, same polls, real Jupiter
quotes, point-in-time safety data. Every comparison with `real_next` uses only dates from that moment on.

## Which trades the check would have refused

Every lane logs a coin's launch numbers on its `pass` event, whether or not that lane uses them. For a trade in this lane,
read the `pass` event just before its entry:

- **Refused:** bundles over 20%, or the creator over 10%.
- **Kept:** both within those limits.
- **Neither:** no launch numbers logged. These are listed on their own and count toward neither group.

Tested on the 21 `router` entries of the night above: 14 refused, 7 kept, none without numbers. On the 19 entries where
`real_next` reached the check at the same flag, these numbers gave the same answer it did. It skipped the other 2 for
another reason (already traded that day).

## Promotion criteria (all must hold)

The eight criteria of `PREREGISTERED-2026-10-29.md`, with number 4 replaced:

1. At least **100 closed trades in distinct tokens**, over at least **20 distinct days**.
2. Positive after costs in **both chronological halves**.
3. Positive in a **majority of weekly windows**.
4. **The refused trades must earn their place:**
   - at least **30 closed refused trades**;
   - a positive average after costs, overall and in **both chronological halves** of those trades;
   - still positive **after removing their best 3 trades**;
   - and the whole lane makes **more than `real_next`** over the same dates.
5. **Worst day no worse than −5%** of equity.
6. **Max drawdown no worse than `real_next`'s** over the same dates.
7. Still positive **after removing the best 3 trades**.
8. **No token more than a third** of total profit.

**Why number 4 changes:** the paired check compares token-days both lanes trade. Here those are nearly the same trade in
both lanes, so it would say almost nothing. The question is about the trades only this lane makes.

## Then

**No decision before criterion 1 is met.** Results can be watched along the way, but nothing changes because of them: not the
lane, not the profile.

**If any criterion fails,** the launch check stays in the profile. The result isn't split afterwards to look for a part that
worked (only bundles, only the creator, one playbook, other limits). Any of those is a new document and a new count.

**If all of them hold,** removing the check may replace `real_next` in the profile, which restarts the real-money gate, as the
29 Oct document says. It doesn't combine with another experiment until each has passed on its own.

**Real money isn't touched by this document.** config/real_profile.toml keeps the check. Real money stays paused until the
gate in GOING_LIVE.md passes.

## What isn't evidence

- **Anything before the count starts,** including both samples above.
- **`router` against `router_launch`.** They run at 10% a trade with 10 positions, outside the real-money limits. They can be
  watched, but they don't count.
- **Anything run with `replay --exploratory`.**

## Restarts

A restart changes no rule, and trades count whichever session they fall in. Gate figures come from the trades in the logs, not
from a lane's balance on the console.

One known limit applies to every lane: a restart puts a lane's balance back to $100, while its daily and drawdown records carry
on. So after a restart, a lane that was up has less loss budget than it should, and a lane that was down has more.
