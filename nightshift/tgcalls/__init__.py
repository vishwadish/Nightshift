"""Telegram discovery with stronger safety checks: a separate, paper-only experiment.

A post on t.me/faycalldegen only puts a token on a watch list. Copying that channel loses money, so a post never counts as a reason to buy.
The question is whether a called token that then earns Nightshift's own signal and passes stronger checks makes money. The rules are fixed in
logs/research/PREREGISTERED-2026-10-30-telegram-discovery.md and the settings are in config/tgcalls.toml.

  python -m nightshift.tgcalls run        keep polling, with the paper lanes (tools/tgcalls.sh keeps it going)
  python -m nightshift.tgcalls report     the report, from what's been saved
  python -m nightshift.tgcalls status

  posts.py    what a post on the channel's public page really says, and whether it's a first call
  facts.py    market cap against liquidity, distinct wallets, and prior crashes, as they stood at the decision
  lanes.py    lanes B to E: the real engine and rules with paper fills, each with its added checks
  trades.py   a trade's result at each latency and cost, and the pre-registered pass-or-fail test
  monitor.py  the polling loop, and lane A
  report.py   the report

Kept apart like the movers experiment, and built on it (nightshift/movers: the paper executor, the feed, forward returns): its own process,
state-tgcalls*/ and logs/tgcalls/, nothing else imports it, and no wallet or swap code is loaded. MemeTrader isn't connected to in any way: only
some ideas from its published method are used, and its weighted score isn't one of them, because a good score must never hide a failed critical check.
"""
