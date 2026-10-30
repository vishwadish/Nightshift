# Pre-registered: a trailing daily floor (30 Oct 2026, before its count starts)

Nothing here changes once results come in. A change means a new document with a new start date, and the count starts again.
This test changes no lane and no real-money setting.

## Why

From the external reviewer's capital plan (30 Oct): if an exceptional day reaches +5%, protect it with a trailing daily floor,
for example not letting closed profit fall below +2%, but test that prospectively before adopting it. These are the reviewer's
example numbers, fixed here as they are.

## The rule, exactly

For one lane on one New York day:

1. **Closed profit** is the sum of that day's fills, stepped sales included, as a percentage of the lane's closed balance
   before the day's first fill. Open gains and losses don't count.
2. **Armed:** closed profit reaches +5%.
3. **Fired:** after arming, the first time closed profit is +2% or less.
4. **After firing:** no new buys for the rest of the day. Positions already open keep their normal exits, so closed profit can
   still end below +2%. The floor doesn't sell anything.

## How it's tested

No lane runs the floor. It's scored from the log of `router`: the trades `router` bought after the floor would have fired that
day are the trades it would have blocked. A blocked trade's result is its whole profit, whenever it closes. The morning report
shows the score ("Daily limits", `nightshift/daylimits.py`).

This can't see what a freed slot would have bought the next day, when a blocked trade would otherwise still be open.

**Why `router` and not `real_next`:** `router` uses the same per-token rules (`config/playbooks.toml`) at 10% a trade, with 10
positions and without the real-money account limits or launch check. At the real-money 3%, with about 8 trades a day, simulated
days reach +5% about 5% of the time on the 90-day history and about 0% on `router`'s live trades
(`tools/research/daily_target.py`). `real_next` may never arm, so it can't answer this.

**The count** starts at 31 Oct 2026 00:00 New York, the first whole day after this was written.

## Criteria (all must hold)

1. At least **10 days the floor fired**, and at least **30 blocked trades closed**.
2. The blocked trades **lost money in total**, after costs.
3. They lost money in **both chronological halves** of the firing days.
4. They still lost money **after removing their 3 biggest losers**.

## Then

**If any criterion fails,** the floor isn't adopted. The +5% and +2% aren't tuned afterwards, and the result isn't split by lane,
playbook or hour to look for a part that worked. Other numbers are a new document and a new count.

**If all of them hold,** it's only a candidate: the next step is a new pre-registered paper lane that actually runs it at the
real-money size. Adding it to `config/real_profile.toml` restarts the gate, like any change to that file.

**Real money isn't touched by this document.** It stays paused until the gate in GOING_LIVE.md passes.

## What isn't evidence

- **Anything before the count starts.** That includes 29 Oct, the one day so far when it would have fired: `router` reached
  +11.6% by 07:23 and ended at −21.8%, and the 28 trades it bought after the floor would have fired lost $10.85. That day is why
  this looks worth testing. It doesn't show that the floor works.
- **The other lanes in the report.** They buy mostly the same coins as `router`, so they aren't independent evidence.
