#!/bin/bash
# Real money: the rules on your wallet (…HkT3). Run it in your own Terminal: it asks for the wallet passphrase and for
# TRADE + the wallet's last 4 characters, and nothing here stores either.
#
#   tools/real.sh                      # more --set items pass through
#
# DON'T run it until the paper lane `real_next` (the same settings, in config/compare.toml) has passed the gate in
# GOING_LIVE.md ("Before real money again"). Real trading was paused on 29 Oct after the audit: 30 trades, -$24.10.
#
# Settings after the 29 Oct audit (small, and limits a restart can't reset):
#   3 positions at most, 2 per playbook · 3% of equity a trade (~$2.30 on $76) · $20 in tokens at most (~25%)
#   daily loss limit 5% · account drawdown limit 15% from its high (locked until `python -m nightshift risk --reset`)
#   one trade per token a day · every missing safety field fails · the kill switch counts open positions
#   launch checks: bundles <= 20%, creator's launch buy <= 10% · PumpPortal graduations · CoinGecko fallback 200 + 200
# Console: SOL wallet in the one console, http://127.0.0.1:8787 (or its own page, http://127.0.0.1:8790).
# Ctrl-C once quits without selling (positions are kept and picked up at the next start).
cd "$(dirname "$0")/.."
exec .venv/bin/python -m nightshift run --trade real --serve --port 8790 --hours 0 \
    --set run.playbooks=config/playbooks.toml --set exec.max_concurrent=3 \
    --set 'run.playbook_override=["exec.max_concurrent=2","sizer.fixed_pct=3","sizer.max_position_pct=3"]' \
    --set live.max_exposure_usd=20 --set live.max_position_usd=5 --set sizer.min_ticket_usd=2 \
    --set risk.daily_loss_pct=5 --set risk.max_drawdown_pct=15 --set risk.one_trade_per_token_day=true \
    --set live.on_stop=keep --set run.pumpportal=true --set run.coingecko_per_day=200 --set run.coingecko_trades_per_day=200 \
    --set rug.max_launch_bundle_pct=20 --set rug.max_launch_dev_pct=10 "$@"
