# Nightshift: rules for coding agents

Nightshift is a Solana memecoin bot with three modes: paper, dry run (live market, real Jupiter quotes, nothing sent) and
real. The owner's goal is to compound $100 fully automated while working a day job. README.md explains the system,
GOING_LIVE.md is the authority on real money, and every rule here exists because something went wrong without it. Keep
this file short: it holds what the code and git history can't tell you.

**Status: closed on 22 Dec 2026.** No rule set made money; the end result is `logs/research/CLOSING-2026-12-22.md`. The
dry run is stopped and its login item removed. Don't start it, or anything else here, unless the owner asks. On the
owner's Apple Silicon Mac the venv's Python has no root certificates: anything that reaches the network needs
`export SSL_CERT_FILE=/etc/ssl/cert.pem` first, and RPC probes are best done with curl.

## Never

- **Never ask for, read, print or handle the seed phrase, a private key or the wallet passphrase.** Anything that prompts
  for them (`wallet new`, `tools/real.sh`) the owner runs in their own Terminal. The keystores in `~/.config/nightshift/`
  are never read into a chat, copied, or committed; `.gitignore` already refuses `wallet*.json`.
- **Real money is paused.** It runs one way only: `tools/real.sh`, which loads `config/real_profile.toml` and refuses to
  start if a protection is off or looser than `nightshift/profile.py` allows. Don't loosen either file, don't add a `--set`
  path into real mode, don't start `run --trade real` from a chat or a script. The gate in GOING_LIVE.md decides when real
  money restarts, and only a new pre-registered document can move a change toward it.
- **Never print the API keys.** `~/.config/nightshift/settings.json` holds the RPC URL with the Helius `api-key` and a
  CoinGecko key. Mask them in every output (`redact()` in `nightshift/chain/rpc.py`); keep them out of commits, logs,
  tests and outside services.
- **No `git stash` on this Mac.** Use a branch or a commit.
- **Commit, push or merge only when asked.** The owner asks each time; don't anticipate.
- **This project is independent.** No shared code, config, dependencies, credentials or repo with any other project on
  this machine. Don't install its packages into another project's environment. Run outputs stay in this folder's `logs/`.
- **Don't impersonate a browser or a widget** (Referer, User-Agent) to reach a data source that refuses plain clients. Use
  the official route or go without.
- **Research data lives in the project,** never only in a temp directory: `logs/` for tapes and caches, `logs/research/`
  for results, `tools/research/` for scripts. macOS clears `/private/tmp` at every reboot, and that once destroyed a week
  of overnight tapes and the train/test split built on them.

## Research discipline

- **A rule change is judged only by a pre-registered test:** a dated `logs/research/PREREGISTERED-*.md` written before the
  data, with the sample size and every criterion fixed in advance, applied as written. `tools/research/exit_verdict.py`
  is the model: it refuses a verdict before the sample is complete, prints PASS/FAIL per criterion, and the result is
  appended to the document as a dated addendum. An incomplete sample passes or fails nothing. Never soften a failed
  criterion, never edit criteria after the start, never judge a lane from its first days.
- **Passing means the change beats the base, not that the base makes money.** Every lane has lost in every life so far,
  and the average trade loses about the round-trip cost. Report the numbers the scripts print, verbatim, and say so
  plainly when a thing loses. The owner needs the honest answer to "is it worth running", not encouragement.
- **Changing a lane's rules mid-sample restarts its sample.** Changing `config/real_profile.toml` restarts the gate.
- **Count every life.** `risk.reset_on_halt=true` lanes die at the kill switch and respawn at $100. The console's Compare
  card shows the current life only; `tools/research/progress.py` and the `/experiments` page count all lives.
  `progress.py` lists lanes from its hardcoded `GATED` and `RESEARCH` lists, so a new lane must be added there.
- **Retiring a lane:** remove its `[[run]]` from `config/compare.toml`, add a row to the "Retired" table in that file's
  header (trades, P&L, deaths, why), record it in the pre-registration if one covers it, then `tools/dryrun.sh restart`.

## Running and reading things

- **The dry run:** `tools/dryrun.sh start|stop|restart|status`. One process runs every `[[run]]` in `config/compare.toml`
  on one feed; `restart` after a code change (positions and balances carry over). Logs: `logs/dryrun/<lane>-<stamp>.jsonl`.
- **Reading the logs:** events carry the key `"e"` with no space (`"e":"exit"`, `enter`, `episode`, `health`, `halt`).
  Absolute time is the session stamp in the file name (`YYYYMMDD-HHMMSS`) plus the event's `t` seconds. Look at the health
  events before blaming a strategy: an RPC out of credits, a feed throttle or a stream reconnect loop looks like a wave of
  losses or a silent lane.
- **Tests:** `PYTHONPATH=. .venv/bin/python -m unittest discover -s tests -p "test_*.py"`. macOS has no `timeout`, and the
  module-path form breaks the tests that do `from test_server import ...`. Sim and paper are stdlib Python 3.11; live
  needs the venv (`requirements-live.txt`).
- **The tests guard the safety rails.** `tests/test_risk.py`, `tests/test_compare.py` and `tests/test_live.py` assert the
  shipped configs. When a config change makes them fail, that is the point: update the assertion with the change and say
  why in the commit.
- **Reports and tracked files:** written reports in `logs/research/*.md` are committed; raw data, tapes, `state*/` and
  `telegram/` are not. The scheduled "check reports" asks are answered with the verdict script, `progress.py`, the dry-run
  status and the health events, in that order.

## Changing code

- **Every changed line traces to the request.** Don't refactor, reformat or "improve" what you weren't asked to touch.
  Match the file's style: compact code, and header comments that give the date and the reason behind each rule.
- **Minimum code.** No abstractions for single-use code, no configurability nobody asked for.
- **A fix on the live path comes with a regression test** that pins the behaviour for both modes. Example: a dry run must
  carry on when the RPC won't read its wallet; real mode must refuse to start.
- **Record the why.** When you stop a lane, change a limit or add a rule, write the date and the numbers behind it in the
  config header or GOING_LIVE.md, the way the existing ones do.

## Working with the owner

- They run agents unattended and have a day job. Make routine judgment calls, finish the whole task, and report plainly
  what was done, what failed and what is unverified. Stop and ask only when readings of the request differ materially, or
  before anything irreversible or outward-facing: sending money, pushing, deleting data, changing the real profile.
- Lead with the answer. Numbers the reader acts on go in a short table, not in prose.
