# Pre-registered: three exit changes on the one-wallet rules (12 Nov 2026, before any of their results)

Written before the lanes started. Nothing here changes once results come in; a change means a new document with a new
start date and a fresh count.

## Why these three

The replay of every lane entry from 28 Oct to 12 Nov on the tapes (logs/research/exit_sim-2026-11-12.md; exploratory,
so it decides nothing) suggested three one-value changes to config/playbooks.toml. Each runs as its own lane so that one
change is tested at a time, and each lane is `router_jup` with a playbook file that differs from config/playbooks.toml in
that one value.

| lane | base | the one change | playbook file | the replay's expectation |
|---|---|---|---|---|
| `jup_q15` | `router_jup` | quick stop 30% → 15% (`stop_max_pct` too) | config/playbooks-quick-stop15.toml | about +0.5 pt a quick trade; 2% of +15% winners stopped first |
| `jup_q240` | `router_jup` | quick time limit 45 → 240 min | config/playbooks-quick-240m.toml | about +0.4 pt a quick trade; positions held about 3× longer |
| `jup_w20` | `router_jup` | wild stop 30% → 20% (`stop_max_pct` too; `trail_after_r` 1.67 → 2.5 so trailing still starts at +50%) | config/playbooks-wild-stop20.toml | about +0.8 pt a wild trade; 12% of +50% runners stopped first |

Everything else is `router_jup`'s: the other values of config/playbooks.toml, Jupiter prices, 10 slots, $10 a trade, and a
new life at $100 after a 12% kill switch (`risk.reset_on_halt`, research lanes only; deaths are counted).

**The count** starts at the dry run's restart on 12 Nov 2026 (the first `start` event in each new lane's log). All four
lanes share one feed: same tokens, same polls, real Jupiter quotes, point-in-time safety data. The new lanes start at $100;
`router_jup` carries on its current life.

## The sample

At least **100 closed trades of the changed playbook** (quick for `jup_q15` and `jup_q240`, wild for `jup_w20`) in at
least **50 distinct tokens**, over at least **20 distinct days**, in both the lane and `router_jup`.

## Criteria (all must hold, judged only at the full sample)

1. **Better paired expectancy than `router_jup`** on the same token-days (tokens both lanes bought that day), after
   costs, **in both chronological halves** of the sample.
2. **Deaths:** no more kill-switch deaths than `router_jup` over the same days.
3. **Max drawdown within a life** no worse than `router_jup`'s worst over the same days.
4. The advantage **survives removing the lane's best 3 trades**.
5. **No single token** more than a third of the advantage.

Passing says the change beats the base, not that the base makes money: `router_jup` has lost in every one of its 8 lives
so far. A change that passes becomes a candidate for config/playbooks.toml, and only a new pre-registered document could
carry it toward the real-money profile, which restarts that gate (GOING_LIVE.md). Nothing here puts real money anywhere.

## What isn't evidence

- The replay that suggested these changes: it picked them from the same days the lanes ran on, and it reads about half
  a point more optimistic than what the lanes logged for the same rules.
- The lanes' first days, read early. The console's Compare card shows the current life only; `/experiments` and
  `tools/research/progress.py` count every life.
- Anything run with `replay --exploratory`.
