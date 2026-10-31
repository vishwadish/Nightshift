#!/bin/bash
# Real money on your wallet (…HkT3). Run it in your own Terminal: it asks for the wallet passphrase and for TRADE + the
# wallet's last 4 characters, and nothing here stores either.
#
#   tools/real.sh
#
# DON'T run it until the paper lane `real_next` has passed the gate in GOING_LIVE.md ("Before real money again").
# Real trading was paused on 29 Oct after the audit: 30 trades, -$24.10.
#
# The settings are config/real_profile.toml, which every `run --trade real` loads first, whatever else is on the
# command line; the bot refuses to start if a protection there is off or looser than nightshift/profile.py allows.
# No --set passes through this script. Console: SOL wallet in the one console, http://127.0.0.1:8787.
# Ctrl-C once quits without selling (positions are kept and picked up at the next start).
# Restarting doesn't get round a loss pause: the recent trades and any pause still running come back from this mode's own
# logs (logs/live-real-*.jsonl), so leave those where they are. The balance comes from the wallet.
cd "$(dirname "$0")/.."
exec .venv/bin/python -m nightshift run --trade real --serve --port 8790 --hours 0
