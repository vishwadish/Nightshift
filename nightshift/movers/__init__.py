"""CoinGecko top movers: a separate, paper-only experiment.

A coin on CoinGecko's top gainers has already risen. This asks whether it still has a move left that Nightshift could trade,
after fees, slippage and delay, and why Nightshift did or didn't trade it. The rules are fixed in
logs/research/PREREGISTERED-2026-10-30-top-movers.md and the settings are in config/movers.toml.

  python -m nightshift.movers poll     one poll of the lists, then stop
  python -m nightshift.movers run      keep polling, with the paper lanes (tools/movers.sh keeps it going)
  python -m nightshift.movers report   the report, from what's been saved
  python -m nightshift.movers status

  coingecko.py  the paid API, through this experiment's own budget, cache and retries
  classify.py   where a mover trades, and whether Nightshift could trade it
  forward.py    what the move left after detection: returns, best and worst, after costs
  holders.py    who the largest holders really are
  trail.py      what the existing bot saw and decided, from its tapes and logs (read only)
  lane.py       the paper lanes: the real engine and rules, paper fills, no wallet
  monitor.py    the polling loop
  report.py     the report

Kept apart on purpose: nothing else in Nightshift imports this package, it runs as its own process, and it writes only under
state-movers*/ and logs/movers/. It reads the Solana bot's tapes and logs and never writes to them. There is no way to place a real
trade from here: lane.assert_paper refuses anything but paper, the lanes' executor only fills on paper, and no wallet code is
loaded (tests/test_movers.py checks all of it).
"""
