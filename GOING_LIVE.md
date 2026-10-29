# Going live with $100

Follow these steps in order, in your own **Terminal** app (not in the chat). Nobody, including Claude, ever needs your
Phantom seed phrase, a private key or the bot's wallet passphrase. If anything asks you for them, stop.

Your starting point: a Phantom wallet with **$100** and **0.1284 SOL** (about $13 at $103/SOL).
Where it ends up: the bot's own wallet holds **$100 USDC + 0.10 SOL**; Phantom keeps about **0.026 SOL** for its own
fees, so you can always move things back.

## What to expect

- **The rules** (`config/live.toml`, chosen 28 Oct): buy a volume spike of 2× or more that hasn't already run +3%,
  on a token at least 60 minutes old with $30k+ liquidity that passes the full rug check; sell everything at +15%,
  at the volatility stop, on the trailing stop, or after 45 minutes.
- **Trade size**: about **$5–10 per trade** (1% of the balance at risk per trade, at most 10% of it in one token), at
  most 3 open at once. The $25 / $60 caps are ceilings it won't reach at $100.
- **How often**: 4–7 trades in 6 hours on the recordings; some hours none.
- **Money**: on the replays these rules made +$2.86 overnight and +$0.74 in the day per $100; the old rules lost.
  That is 11 trades. It's a direction, not a proven edge: a real week can just as well lose a few dollars. The
  kill switch stops new buys at **-$12** (12%).
- **Costs**: about 2% of each trade (pool fees ~1% a side), plus ≤ 0.0003 SOL a swap. The ~0.002 SOL deposit for
  each new token's account comes back when the bot closes the account after selling.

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
| Real-money limits | $25 per trade, $60 open at once, kill switch at −12%, pause after 4 losses in a row, every swap simulated before signing, at most 0.01 SOL can leave per transaction, honeypot check before every buy, everything sold on stop |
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

**6. Funded dry run, overnight.** The same session as the real one, with your real balance and every buy simulated
as signed against your wallet, but nothing is sent. It's the first time memecoin swaps are simulated against a
funded wallet, so let it see a few trades:

```bash
.venv/bin/python -m nightshift run --trade dry-run --serve --port 8790 --hours 12
```

It asks for the passphrase. Console: **SOL wallet** in the one console, http://127.0.0.1:8787 (its own page:
http://127.0.0.1:8790). Next morning, check that its Decision log has a few BUY / SELL lines and no `guard:` or
`buy error` lines. The side-by-side test keeps going (**SOL** in the same sidebar).

**7. Go live.** At a time when you can watch the first 2–3 hours:

```bash
.venv/bin/python -m nightshift run --trade real --serve --port 8790 --hours 0
```

It shows the wallet, balances, limits and rules and asks you to type `TRADE` and the last 4 characters of the
address. It uses `config/live.toml` as it is (no `--set` needed). Console: **SOL wallet** in the one console,
http://127.0.0.1:8787 (or its own page, http://127.0.0.1:8790), with a red REAL MONEY bar.

One wallet, rules per token (`config/playbooks.toml`: small pools fast entry + sell in steps, the rest fast entry +
15%, $10 a trade), chosen by the user to go live on 29 Oct. After the first night the user raised it to 10 open at
once and up to $100 in tokens (wild up to 7, quick up to 5); `live.on_stop=keep` makes Ctrl-C quit without selling
(the console's **Sell everything** still sells):

```bash
.venv/bin/python -m nightshift run --trade real --serve --port 8790 --hours 0 \
  --set run.playbooks=config/playbooks.toml --set exec.max_concurrent=10 \
  --set live.max_exposure_usd=100 --set live.on_stop=keep
```

From 29 Oct evening the user's choice adds four things, and one command runs it all: **`tools/real.sh`** (in your own
Terminal; it asks for the passphrase and `TRADE HkT3` as before):
- pump.fun graduations from PumpPortal;
- CoinGecko's paid API when GeckoTerminal's free tier refuses (200 calls a day);
- who's buying each flagged token (200 a day, logged only);
- the launch checks: bundles ≤ 20% and the creator's launch buy ≤ 10%.

The sniper check stays on paper (`router_snipers`) until it shows it helps.

Faster market data (29 Oct, on test): add `--set run.prices=jupiter` to read the watched tokens' price, volume and
buys/sells from Jupiter (about 15 s fresh) instead of DexScreener (about 35 s). Only after the paper copy
"One wallet, Jupiter data" on **Compare** (http://127.0.0.1:8787/#compare) does at least as well as "One wallet, rules per token".

Ctrl-C once: sell everything, then write the report. Ctrl-C twice: quit now; open positions are saved and picked
up on the next start.

**8. Every day.** Read the morning hindsight report and the side-by-side results on
**Compare**, http://127.0.0.1:8787/#compare (if another rule set turns all-green there, it can replace the live rules).
Take profits out with the console's **Send** (it asks for the passphrase every time) or
`.venv/bin/python -m nightshift wallet send <your Phantom address> max --token USDC`.

## When to stop

- The kill switch stops new buys by itself at -12% in a session. If you're down **$20 overall** after the first
  week, stop: sell everything, move the money back to Phantom, and we review the logs before trying again.
- If the console's **Wallet vs books** line drifts by more than $1, or the Decision log shows repeated `buy failed`,
  `guard:` or `sell failed` lines, stop and look before restarting.

## Never

- Never paste a seed phrase or private key into a chat, website, Telegram bot or this project.
- Never save the real wallet's passphrase in a file or in `tools/dryrun.sh`; that auto-restarting runner is for the
  never-funded test wallet only. A real session is always started by you. If it stops, it stays stopped, with its
  positions saved.
- Don't raise the $25 / $60 limits (`[live]` in `config/live.toml`) or the 1% risk per trade before two weeks of
  real results.

## If something goes wrong

- Console → **Sell everything**, or Ctrl-C in the Terminal running it (or `touch state/FLATTEN`).
- Move everything back to Phantom: `.venv/bin/python -m nightshift wallet send <your Phantom address> max --token USDC`,
  then the same with `--token SOL`.


## Before real money again (29 Oct, after the audit)

Real trading paused on 29 Oct: 30 trades, −$24.10. The rules were tuned on one day (28 Oct) and lost on the next.
The gate below is written down before the results come in, so a good day can't move it.

**1. Paper.** The `real_next` lane runs `tools/real.sh`'s exact settings with real Jupiter quotes. Its settings stay frozen. It passes when all of these hold:
- at least 100 closed trades over at least 7 different days;
- positive after costs in each half (by date);
- no token more than a third of the profit;
- the worst day no worse than −5%;
- the result holds with the best 3 trades taken out.

**2. Tiny real.** `tools/real.sh` at these sizes (3% a trade, 3 slots, $20 in tokens) for at least 2 weeks and 50 trades, with the same tests.

**3. Only then** raise size, one step at a time, each step after another 50 trades that pass.

**Nothing raises exposure on its own.** No single good day raises it either. Check the record with `python -m nightshift ledger` and `python -m nightshift risk`.
