# Going live with $100

> **Closed on 22 Dec 2026: there is no path to real money.** No lane passed the gate or any pre-registered test, and every
> lane with more than 13 trades lost. The end result is in `logs/research/CLOSING-2026-12-22.md`. Don't start anything
> below. To move the wallet's money out, follow "What is left, and where" in that file: on the new Mac the wallet commands
> in this guide need `export SSL_CERT_FILE=/etc/ssl/cert.pem` first.

> **Real money is paused (29 Oct 2026).** The first real day lost $24.10 over 30 trades, and two audits found the
> strategy unvalidated. Don't start real trading until the gate at the end of this guide passes.
>
> **When it does, there's one way in: `tools/real.sh`.** Every `run --trade real` loads
> `config/real_profile.toml` first, and the bot refuses to start if any protection is off or looser than
> `nightshift/profile.py` allows. Older commands in this guide's history (10 positions, $100 exposure, no account
> limits) can no longer run.

Follow these steps in order, in your own **Terminal** app (not in the chat). Nobody, including Claude, ever needs your
Phantom seed phrase, a private key or the bot's wallet passphrase. If anything asks you for them, stop.

The wallet now holds about **$76 USDC and 0.09 SOL**. Steps 0–5 are done.

## What to expect (the real-money profile)

- **The rules** (`config/playbooks.toml`):
  - Small pools (< $133k) get a fixed 30% stop, sell a third at +50% and half the rest at +95%, then trail.
  - Bigger pools sell everything at +15%.
  - Entries: a 2× volume spike that hasn't already run, on a token ≥ 60 minutes old with $30k+ liquidity, that passes the full rug check plus the launch checks. Any missing safety field fails the check.
- **Size:**
  - 3% of equity a trade (~$2.30);
  - 3 positions at most, 2 per playbook;
  - $20 in tokens at most;
  - one trade per token a day.
- **Limits a restart can't reset** (`state/risk-real-…json`):
  - **5% a day** from the day's starting equity: no new entries until tomorrow.
  - **15% from the account's high:** locked until you run `python -m nightshift risk --reset`.
  - **The session kill switch (12%)** counts open positions at 85% of what the pool model says they'd sell for.
- **Money:** no proven edge. The first real day lost 24%. On 30 days of history the rules lost on average, before
  the biases that flatter them. Treat it as an experiment you can afford to lose.
- **Costs:** pool fees ~1% a side, plus ≤ 0.0003 SOL a swap. A 30% stop can fill at −35% to −45% in a fast drop.

## Security check (done 28 Oct 2026)

| Check | Result |
|---|---|
| Disk encryption (FileVault) | on |
| Firewall | on, stealth mode on |
| System Integrity Protection, Gatekeeper | on |
| Automatic login | off · screen locks immediately |
| macOS updates | **26.7.2 security update (and Safari 27.2) waiting: install them first** (step 0) |
| Who can reach the bot | only this Mac (127.0.0.1); other websites in your browser can't press its buttons (per-session token, Origin and Host checks) |
| API keys (Jupiter, Helius) | in `~/.config`, readable only by you; found in none of the project's 17,716 files or logs |
| Wallet file encryption | AES-256-GCM, key from your passphrase via scrypt (N=2¹⁷); file readable only by you, never overwritten; the bot refuses to load it if its permissions are opened up |
| Passphrase in shell settings | none |
| Real-money limits (29 Oct) | `config/real_profile.toml`, enforced by `nightshift/profile.py`: 3% a trade, ≤ $3 per position, ≤ $20 open, 3 at once, 5% daily loss and 15% account drawdown limits that survive restarts, kill switch at −12% counting open positions, one trade per token a day, missing safety data fails, every swap simulated before signing, at most 0.01 SOL can leave per transaction, honeypot check before every buy |
| Telegram | read-only public pages, no login. Tokens posted there are **graded, never bought**, in a real session (`mode = "check"`) |
| Sleep | the bot keeps the Mac awake while it runs (on power). Keep it plugged in with the lid open |
| Libraries | `solders` 0.29.0 (latest). `cryptography` 48.0.1 has 3 advisories, all in certificate and PKCS#7 code the bot never calls (it uses only AES-GCM); 49+ ships no build for Intel Macs, so it stays, by decision. `setuptools` updated to 84.2.1 |
| Tests | 142 pass, including 30 security tests (keystore, signing, swap guard, sends, live executor, console) and the self-test |

## Step by step

**0. Update macOS.** System Settings → General → Software Update → install macOS 26.7.2 and Safari 27.2, and let it
restart. *(Done 28 Oct.)* The project now lives in `~/nightshift` (Downloads keeps a shortcut), and the side-by-side
test comes back by itself after every restart. To check on it:

```bash
cd ~/nightshift && tools/dryrun.sh status
```

**1. Make the $100 USDC, in Phantom.** Open Phantom and look at what the $100 is.

- Already **USDC** (on Solana): nothing to do.
- Anything else (SOL, USDT, another token): Phantom → **Swap** → from that token → to **USDC** → about $100.
  Leave the 0.1284 SOL alone; if the $100 *is* SOL, swap all but 0.13 SOL.

Then Phantom shows roughly: USDC 100 · SOL 0.128.

**2. Create the bot's own wallet.** Don't give the bot your Phantom seed phrase or your Phantom account: a wallet of
its own means a problem on this Mac can never touch more than what you send it.

```bash
cd ~/nightshift
.venv/bin/python -m nightshift wallet new
```

Pick a passphrase of 12+ characters that you use nowhere else, and save it in your password manager. It prints the
bot's address.

**3. Back it up.** Copy `~/.config/nightshift/wallet.json` into your password manager (as an attachment) or onto an
encrypted USB stick. That file plus the passphrase *is* the wallet; without both, money in it is gone if the Mac dies.
Optional: `.venv/bin/python -m nightshift wallet export` prints its private key; import that in Phantom as a separate
account named "Bot" (Phantom → account menu → Add / Connect Wallet → Import Private Key) to watch it from your phone
and rescue funds if needed. Do this only on your own device, never on a screen share.

**4. Fund it.** First show the address and watch for deposits:

```bash
.venv/bin/python -m nightshift wallet receive --watch
```

In Phantom: **Send → SOL** → paste the bot's address (or scan its QR). Check the first and last 4 characters match
(clipboard malware swaps addresses).

1. Send **0.01 SOL**. Wait until the watcher shows it arrived.
2. Send **0.09 SOL** more (the bot now has 0.10 SOL: 0.05 is kept back as a fee reserve, the rest pays about 140
   swaps at the highest priority fee it will pay).
3. **Send → USDC** → the same address → **100**. Check it's the real USDC: its mint starts `EPjFWdd5`.
   Phantom pays the ~0.002 SOL to open the bot's USDC account, so Phantom keeps ~0.026 SOL.

Then press Ctrl-C to stop the watcher and check: `.venv/bin/python -m nightshift wallet balance` shows 0.10 SOL and
100 USDC.

**5. Self-test: a $3 round trip.** This runs the bot's real buy and sell code once, on JUP (a deep, well-known
token), so the only thing tested is the plumbing: wallet, RPC, Jupiter key, simulation guard, signing, landing,
clean-up.

```bash
.venv/bin/python -m nightshift selftest             # dry: quotes and simulates the signed swap, sends nothing
.venv/bin/python -m nightshift selftest --real      # buys $3 of JUP, sells it straight back
```

The real one asks you to type `TRADE` and the last 4 characters of the address. It prints two Solscan links and
the cost (expect a few cents). It must end with **all good**. If the sell fails, run it again: it sells what's left
first.

**6. The paper gate.** `tools/dryrun.sh` runs the `real_next` lane around the clock: the real-money profile on
real Jupiter quotes, nothing sent. Watch it on **Compare** (http://127.0.0.1:8787/#compare). It has to pass the gate
at the end of this guide before step 7.

**7. Tiny real, after the gate.** At a time when you can watch the first 2–3 hours:

```bash
tools/real.sh
```

- It shows the wallet, balances, the profile's limits and rules, and asks for `TRADE` and the last 4 characters of the address.
- If any protection is off or too loose, it lists what and refuses to start.
- Console: **SOL wallet** in the one console, http://127.0.0.1:8787 (or its own page, http://127.0.0.1:8790), with a red REAL MONEY bar.
- **Ctrl-C once quits without selling.** Open positions are saved and managed again at the next start.
- **To sell everything:** the console's **Sell everything**, or `touch state/FLATTEN`.

**8. Every day.** Run `.venv/bin/python -m nightshift ledger`, which gives every real trade across every session, and
`.venv/bin/python -m nightshift risk`, which shows the day's and the account's limits. Also check **Compare**.
Take profits out with the console's **Send** (it asks for the passphrase every time) or
`.venv/bin/python -m nightshift wallet send <your Phantom address> max --token USDC`.

## When to stop

- The bot stops new buys by itself: 5% down in a day (until tomorrow), 15% under the account's high (until you
  reset it by hand), or 12% in a session, open positions counted. If the account lock trips, stop. Sell everything,
  move the money back to Phantom, and review the ledger before anything else.
- If the console's **Wallet vs books** line drifts by more than $1, or the Decision log shows repeated `buy failed`,
  `guard:` or `sell failed` lines, stop and look before restarting.

## Never

- Never paste a seed phrase or private key into a chat, website, Telegram bot or this project.
- Never save the real wallet's passphrase in a file or in `tools/dryrun.sh`; that auto-restarting runner is for the
  never-funded test wallet only. A real session is always started by you. If it stops, it stays stopped, with its
  positions saved.
- Don't loosen `config/real_profile.toml`'s limits; `nightshift/profile.py` refuses most of them anyway. Size only
  goes up by the gate's step 3.

## If something goes wrong

- Console → **Sell everything** (or `touch state/FLATTEN`). Ctrl-C alone quits without selling.
- Move everything back to Phantom: `.venv/bin/python -m nightshift wallet send <your Phantom address> max --token USDC`,
  then the same with `--token SOL`.


## Before real money again (29 Oct, after the audits)

Real trading paused on 29 Oct: 30 trades, −$24.10. The rules were tuned on one day (28 Oct) and lost on the next.
The gate is fixed in advance in `logs/research/PREREGISTERED-2026-10-29.md`, so a good day can't move it.

**1. Paper.** The `real_next` lane is exactly `config/real_profile.toml`, with real quotes and point-in-time safety
data. Its count starts 29 Oct 20:00. It passes when all of these hold:
- at least 100 closed trades in distinct tokens, over at least 20 days;
- positive after costs in both halves (by date);
- positive in most weeks;
- worst day no worse than −5%;
- still positive without its best 3 trades;
- no token more than a third of the profit.

The four experiments (`exp_regime`, `exp_confirm`, `exp_spike3`, `exp_rolling`) each change one rule. One replaces the
profile only if it passes on its own and beats `real_next` on the same token-days. That restarts the gate.

`exp_nolaunch` turns the launch check off. It's judged on the trades the check would have refused, with its own criteria
in `logs/research/PREREGISTERED-2026-10-30-no-launch-check.md`. If it passes and replaces the profile, that restarts the gate too.

**A restart no longer resets a paper balance (30 Oct).** A paper lane carries on from the closed balance in its own last log, so
the balance stays in step with its daily and drawdown records. This ends the known limit described in the no-launch document,
which stays as written. Balances already reset aren't restored. Gate figures come from the trades in the logs, so they don't
change, and no rule changes. Real money still reads its wallet.

**A restart no longer clears what the pause rules remember (30 Oct).** Every mode carries on with its recent closed trades, its
losing streak in full, and any pause still running, which ends when it would have ended anyway. That's paper lanes, funded dry
runs and real money alike, so restarting can't get real money round the 4-losses pause or a rolling pause. Real money still reads
its balance from the wallet. All of it is read from that mode's own logs (real money's are `logs/live-real-*.jsonl`), so those
have to stay in place: a log it needs but can't read stops the start. No threshold changes and neither does
`config/real_profile.toml`, so the gate's count carries on, and `exp_rolling`'s last 10 trades are now the last 10, as its rule is
written. Restarts hadn't cost a pre-registered lane a pause when this was written: at 20:41 on 30 Oct, `exp_rolling`'s last 10
trades had lost $1.34 against a limit of $2.95. They had cost older lanes some. Replaying their trades with today's rule values
and no restarts, `main`, `fast_steps`, `fast_tp15`, `router` and `router_jup` missed about 11 pauses between them, with about 30
buys inside those pauses. A replay can't say what they'd have bought instead, and those results stay as they are.

**The 5% daily limit now holds until tomorrow (7 Nov).** It used to be worked out again from marked equity at every check,
so it lifted as soon as the open positions recovered, and the bot then logged "a new day" on the same day. Now the risk record
saves the day it tripped, and it holds until midnight, through a restart too, as this page and the README have always
described it. No threshold changes and neither does `config/real_profile.toml`, so the gate's count carries on. Between the
start of the count and the fix it lifted early on one day in each of three lanes (`tools/research/early_resumes.py`):
`exp_nolaunch` bought 3 coins that way on 2 Nov (−$0.37), `exp_regime` 2 on 4 Nov (−$1.02), and `real_next` none. Those
trades stay in the logs as they are. The historical simulator (`nightshift/research/walkforward.py`) checks the limit on
closed equity without the hold; it's left as it is, so the historical results don't change.

**Two drawdown locks were reset by hand (7 Nov, 11:43).** `exp_confirm` locked at 04:20 on 4 Nov ($87.17 against a high of
$102.61) and `exp_nolaunch` at 10:35 the same day ($87.71 against $103.58), and both had been parked since. Their
pre-registrations don't say what the lock means for a paper experiment, and a parked lane collects nothing, so at the user's
request both were unlocked with the same `reset_lock` that `risk --reset` uses, while the bot was stopped. Their high-water
marks start again from their balances ($87.73 and $87.59). The locks stay in their logs, and the review should count them:
real money would have stopped there until someone looked.

**`real_next` failed the gate (12 Nov).** Its worst day, −5.8% on 4 Nov, is past the −5% that criterion 5 of
`logs/research/PREREGISTERED-2026-10-29.md` allows, and a worst day can only get worse, so the verdict doesn't wait for the
full sample: 90 trades in 32 tokens over 12 days, −$13.08, both halves negative, and all of the loss is its twelve 30% stops.
It has also been locked since 10 Nov 11:56 by its own 15% account lock (equity $86.21 against a high of $101.54), which on
real money is the "stop, sell everything, review" condition above. It keeps running, frozen and locked, only as the
reference the five experiments are paired against; real money stays paused and nothing in this file loosens. The
experiments run on to their own samples. The same day eight research lanes were retired to spend the quotes on fewer
lanes, and three one-change exit lanes started (`logs/research/PREREGISTERED-2026-11-12-exits.md`); none of them is a
path to real money without a new pre-registered document.

**The gate lanes were stopped (24 Nov).** The Helius key ran out of its month's credits on 17 Nov at 02:08 ("max usage
reached", HTTP 429, still refused a week later), and the launch check fails closed on missing data, so the two experiments
that weren't locked, `exp_confirm` and `exp_spike3`, bought nothing for a week. The other four were parked by their own 15%
account locks: `real_next` since 10 Nov, `exp_rolling` 13 Nov, `exp_regime` 14 Nov, `exp_nolaunch` 14 Nov. Over 26 days
every one of the six was negative, −$9.94 to −$23.46 on $100. The CoinGecko top-movers experiment reached its sample and
failed test A of its document: after costs −3.1% at 1 hour and −4.2% at 4 hours, the whole 95% interval below zero, so it is
archived. The Telegram-discovery experiment could not reach its sample: 13 scoreable calls in 25 days, all in pools under
the $30k floor, no trades. At the user's call everything stopped except `router_jup` and `jup_w20`, which run to the exit
test's sample (2 Dec). No gate lane runs now, so there is no path to real money until a new pre-registered document starts
one. Real money stays paused and nothing in this file loosens.

**2. Tiny real.** `tools/real.sh`, at the profile's sizes, for at least 2 weeks and 50 trades, with the same tests.

**3. Only then** raise size, one step at a time, each step after another 50 trades that pass. A size change is an
edit to `nightshift/profile.py`'s limits and the profile, written down first.

**Nothing raises exposure on its own,** and no single good day raises it either.

### The capital plan (30 Oct, from the external reviewer)

A daily return is never a target. Trading to reach a minimum pushes you to keep trading when there's nothing good to buy.

- **The paper bankroll stays at $100** while evidence builds, and real money stays paused until the gate passes. The
  profile's lanes already bet at most $3 a trade whatever their balance, so nothing compounds.
- **Bets don't grow to chase a number.** Size only changes through step 3 above.
- **+15% in a day is a ceiling.** Real money stops opening positions once the day's closed profit reaches +15%, and what's
  open keeps its normal exits. It holds until tomorrow, even if a later loss takes the day back under +15%. It's enforced
  in `nightshift/profile.py`, not the profile file, because changing that file restarts the gate. So `real_next` doesn't
  have it, and the two differ only on a day that reaches +15% ($15 at $3 a trade). The morning report counts those days:
  if `real_next` has one, look at it before going live.
- **No "sure shot" exception.** Nothing in our data qualifies, and any trade after the ceiling can give the profit back.
- **A +5% / +2% daily floor is being tested, not used:** `logs/research/PREREGISTERED-2026-10-30-day-floor.md`.
- **Once a strategy is proven, skim.** Part of the profits moves to a separate reserve instead of compounding everything.
  The share gets written down before real money grows.
