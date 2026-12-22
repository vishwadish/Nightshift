# Nightshift

> **Closed on 22 Dec 2026.** Eight weeks of testing found no rule set that makes money: 24 dry-run lanes closed 10,239
> paper trades for −$2,166.59, and the one real-money day lost $24.10 over 30 trades. The dry run is stopped and real
> money stays paused. The end result is in [`logs/research/CLOSING-2026-12-22.md`](logs/research/CLOSING-2026-12-22.md).

Our version of the "Grok Bot Terminal" from the X post: six single-job agents on one screen, and every decision written to a log you read in the morning.

```
SCANNER → RUG CHECK → SIZER → EXECUTOR → LOGGER → EQUITY → (you, in the morning)
flags     filters     sizes    opens +     writes     balance +
only      before any  from     closes,     a reason   curve on
          trade       equity   tracks slip for each   every close
```

Three ways to run it, from safest to real:

| `--trade` | market data | fills | money at risk |
|---|---|---|---|
| `paper` (default) | simulator or live Solana | constant-product pool model | none |
| `dry-run` | live Solana | **real Jupiter quotes** for every entry and exit (and a full simulation of the signed swap if the wallet is funded); nothing is sent | none |
| `real` | live Solana | signed swaps through Jupiter Swap API v2 | yes |

Sim and paper modes are pure Python 3.11+ standard library. Live trading needs two packages in a project-local venv.

See `REVERSE_ENGINEERING.md` for what the original does and why its $44.82 → $11,643 claim doesn't hold up.

## Quick start (paper)

```bash
python -m nightshift run                          # one simulated night in ~1 s → logs/*.jsonl + report + CSV
python -m nightshift run --serve --speed 120      # watch it live at http://127.0.0.1:8789 (8 h in 4 min)
python -m nightshift run --config config/grok_clone.toml --seed 1050   # same market, the original's rules
python -m nightshift run --feed live --serve      # real market data, paper fills
python -m nightshift serve logs/<file>.jsonl      # replay any finished night in the dashboard
python -m nightshift report logs/<file>.jsonl     # morning report (.md) + trades.csv
python -m nightshift montecarlo --nights 200      # compare presets over 200 simulated nights
python -m nightshift probe <token mint>           # check the API parsing on one real token
```

## Live trading

### 1. Install (once)

```bash
python3 -m venv .venv
.venv/bin/pip install --only-binary=:all: -r requirements-live.txt     # solders + cryptography, nothing else
```

Everything below uses `.venv/bin/python`, so nothing is installed into your system or Anaconda Python.

### 2. The bot's wallet

```bash
.venv/bin/python -m nightshift wallet new          # recommended: a fresh wallet just for the bot
.venv/bin/python -m nightshift wallet import       # or: one account's private key from Phantom/Solflare/Backpack
.venv/bin/python -m nightshift wallet address
.venv/bin/python -m nightshift wallet balance
.venv/bin/python -m nightshift wallet receive --watch                    # address + pay link, prints deposits
.venv/bin/python -m nightshift wallet send <address> 5 --token USDC      # or SOL, USDT, any mint; "max" works
.venv/bin/python -m nightshift wallet export       # private key, to open the wallet in Phantom yourself
```

The key is encrypted on this machine (scrypt + AES-256-GCM, file `~/.config/nightshift/wallet.json`, mode 600).
Only the public address is stored in clear. Seed phrases are refused on purpose: never give a bot the recovery phrase of your main wallet.
Back up the wallet file **and** the passphrase; you need both.

Fund it with **0.05–0.1 SOL** for fees and the **USDC** you are prepared to lose. The bot trades from USDC and back into USDC.

`send` builds the transfer, simulates it, shows you exactly what will happen, makes you type the first 4 characters of the recipient (clipboard malware swaps addresses), and only then asks for the passphrase.

Before the first real session, test the plumbing once with a known-liquid token:

```bash
.venv/bin/python -m nightshift selftest            # quotes + simulates a $3 JUP buy against your wallet; sends nothing
.venv/bin/python -m nightshift selftest --real     # buys $3 of JUP and sells it straight back (a few cents), after TRADE <last 4>
```

It runs the same executor and guards as a session, waits for the tokens to show, sells, closes the token account and prints the cost. `GOING_LIVE.md` has the whole go-live checklist.

### 3. Connections (optional but recommended)

```bash
export JUPITER_API_KEY=...          # developers.jup.ag/portal. Keyless works but is limited to 30 req/min
# or, the Jupiter-CLI way (the bot reads ~/.config/jup/settings.json when the env var isn't set):
#   npm i -g @jup-ag/cli && jup config set --api-key ...
# Only put the API key in the Jupiter CLI. `jup keys add` stores wallet keys unencrypted.
# private Solana RPC (the public one rate-limits). Either of:
export NIGHTSHIFT_RPC_URL=https://mainnet.helius-rpc.com/?api-key=...
#   or put {"rpc_url": "..."} in ~/.config/nightshift/settings.json (chmod 600): outside the project, never in config/*.toml
```

### 4. Dry run, then real

**Going live with real money: follow [GOING_LIVE.md](GOING_LIVE.md)** (security check, when to switch on, the bot's own wallet funded from Phantom, step by step).

```bash
.venv/bin/python -m nightshift run --trade dry-run --serve      # real quotes, nothing sent
tools/real.sh                                                   # real money (paused: see GOING_LIVE.md's gate first)
```

**Real money always runs `config/real_profile.toml`.** `run --trade real` loads it on top of `config/live.toml` before any `--set`, and refuses to start if a protection is off or looser than `nightshift/profile.py` allows. A `--set` can only tighten it.
- **Ctrl-C** quits without selling. Open positions stay saved and are managed again at the next start.
- **To sell everything:** the console's **Sell everything** (or `touch state/FLATTEN`).

A dry run defaults to `config/live.toml` as it is.

**Keep the machine awake.** On macOS the bot holds the Mac awake (`caffeinate`) while it runs live, but only while it's plugged in with the lid open: a closed MacBook lid still sleeps it, and a sleeping bot can't manage its positions. For real money an always-on machine is better. After any gap in polling, the log records a `wake` event and every position is re-checked immediately.

`--tape market.jsonl` records every poll's market snapshot alongside a run, for tuning later. Price history is saved to `state/` so a restart doesn't have to re-measure each token's volatility from scratch.

While it runs, `touch state/STOP` stops new entries (exits keep working) and `touch state/FLATTEN` sells everything and ends the session. Delete the file afterwards.

### The console

**One console.** `tools/dryrun.sh start` also runs `python -m nightshift shell` on http://127.0.0.1:8787: one page with a sidebar of every bot, **SOL wallet** (the real-money session on :8790, red REAL tag), **SOL**, **ETH**, **BASE**, **BNB** (the paper runs) and **Compare** (the experiments page), each with its live status and P&L, and under the open market its rule sets. Each bot keeps its own process and port, so a crash or restart in one never touches the others and the real wallet stays apart; the page shows each bot's own console in a frame. The consoles allow being framed by that page only, and their buttons still talk to their own server with its token. A bot that started before this existed shows its numbers and an "open in its own tab" link until its next restart. `#eth`, `#sol/router` and so on link straight to a market or a rule set.

Add `--serve` to any run (or `serve <log>` to replay one) and open http://127.0.0.1:8789 (or the `--port` you gave). With `--compare` (below) a **rule-set bar** under the header switches between the rule sets running side by side, each with its live P&L; the address keeps your choice (`/?run=hold`). Every header, number and term has an **i** button that explains it, every token name opens a details card (address, DexScreener / RugCheck / Solscan / Birdeye links, Check it / Buy if safe, and everything the bot logged about it), and the agents, the funnel rows and the reasons filter the decision log, which also has a search box. Nothing is cut off with "…". On a desktop it fills one screen: the decision log and the trade list (or the equity chart, while there are few trades) take the spare height and scroll inside, so no column ends early. On a phone it becomes one column, open positions first.

- **Live state:** mode banner (paper / dry run / **real money**), a plain-English line on what the bot is doing (positions, how close the nearest is to its stop, what it is waiting for, slots and buys left this hour), six key numbers (equity incl. open, session P&L, trades, per trade after costs, fees paid and fill slippage, loss budget left), the six agents' latest actions, open positions with stop, take-half, trailing and target levels, an equity curve, closed trades, the full decision log, and where the signals went: flagged → skipped → blocked → bought, with the top reasons not to buy and why trades closed.
- **Market right now:** the share of liquid tokens up over the breadth window, and the tokens whose volume is spiking hardest, with the bot's last reason for not being in them (updated about once a minute).
- **Experiments** (`/experiments`): the three `tools/dryrun.sh` runs side by side, from their logs: P&L, every trade's result, progress toward 30 trades, a running total per run, the switch checks agreed in advance, a side-by-side table and the latest trades.
- **Wallet:** balances from the wallet checks, a receive QR code (generated locally and decoded with OpenCV in testing), and **Send**: preview with an on-chain simulation, then the first 4 characters of the recipient and your passphrase on every send. Five wrong passphrases lock sending until restart.
- **Controls:** stop or resume new entries (open positions are still managed), or sell everything and end the session (type SELL to confirm).
- **Your picks:** paste a token address (or a DexScreener / pump.fun link) you found yourself. **Check it** grades it for 30 minutes on every rule the bot uses: pool and liquidity, age, all the rug checks, volatility, the no-chase rule, and the bot's own limits. Each line shows ✓, … (can still change, e.g. age or data filling in) or ✗. **Buy if safe** also watches it for up to 24 h, including before launch (until a pool appears), and buys once every line passes, through the normal entry: size caps, stop, exits, and in live sessions the sell-route (honeypot) test, price-impact cap and swap simulation. One buy per pick; in a real-money session you type BUY first. Picks survive a restart (`state/picks.json`). A pasted pool address is resolved to its token.
- **Health and risk:** poll cadence, API sources with errors and back-off, sleep/offline gaps, market breadth, and how much loss budget is left before the kill switch.

It only listens on 127.0.0.1. Every request needs a Host of 127.0.0.1/localhost (blocks DNS rebinding). Controls, picks and sends also need the per-session token in the page and a matching Origin, so other websites in your browser can't press the buttons. The page can't be framed, loads nothing from outside, and shows token names as text only. The original terminal view is at `/classic`.

### Safety design

- **Hard caps that beat the sizer:** $25 per position, $60 total exposure (`[live]` in `config/live.toml`). Raise them only after the logs justify it.
- **Before every buy:** SOL reserve for fees · Jupiter price impact ≤ 3% · quote not more than 4% above the signal price · a sell quote for the same tokens exists and the round trip loses ≤ 4% (honeypot guard) · the swap is **simulated on chain** and may only spend the USDC for this trade and ≤ 0.01 SOL; if it would touch any other token in the wallet it is refused.
- **Before every sell:** the same simulation guard. Exits retry with slippage widening from 5% toward 25%; "liquidity pulled" and vanished pairs start at 25%. A pair counts as vanished only after 3 missed polls in a row, so one failed API call never dumps a position, and an exit that comes due on a missed poll is sold as a normal sale at the last price.
- **Signing:** the bot signs only its own slot, and refuses any transaction whose fee payer isn't the bot wallet.
- **It only sells what it bought.** If you hold the same token yourself, your tokens are never touched.
- **No withdrawals from the trading loop.** The strategy and executor code have no path that sends funds out. Only you can, with `wallet send` or the console's Send, and both need your passphrase and a typed confirmation.
- **Crash-safe:** open positions are written to `state/` after every fill and checked against the wallet on start.
- **Circuit breakers:**
  - Kill switch at −12% on the session, counting open positions at what they'd sell for.
  - Pause 60 min after 4 losses in a row.
  - Stop entering after 3 failed swaps.
  - Max 6 trades/hour.
- **Account limits a restart can't reset** (29 Oct; `nightshift/agents/account.py`, `state/risk-<mode>-<wallet>.json`):
  - `risk.daily_loss_pct`: no new entries for the rest of the day, measured from the day's starting equity, which a restart keeps.
  - `risk.max_drawdown_pct`: locked until `python -m nightshift risk --reset`, measured from the account's high.
  - `risk.one_trade_per_token_day`.
- **Every missing safety field fails the check.** Fields a source can't answer are listed per source and don't count as missing:
  - GoPlus: insiders, RugCheck score, rugged;
  - all sources: dev selling, which no live source reports.
- **One ledger:** `python -m nightshift ledger` lists every real trade across every session.

### What real money is set to (29 Oct, after the audit)

**Paused.** The first real day: 30 trades, −$24.10 ($99.95 → $76.02), 9 won.
- The eight 30% stops lost $23.67. Every other trade together lost $0.43.
- Repeat trades in the same token lost $13.04, with 1 win in 8.
- Both playbooks lost.
- The rules were picked on 28 Oct and lost on the next new day.

`config/real_profile.toml` holds the next settings (`tools/real.sh` runs it, and so does any `run --trade real`), smaller and with the account limits:
- **The rules:** the router in `config/playbooks.toml`. Small pools (< $133k) get a fixed 30% stop, sell a third at +50%, half the rest at +95%, then trail. Bigger pools take +15%. A 2× volume spike that hasn't already run (+3% / +10%), no volatility wait, insiders ≤ 12%.
- **Size and slots:** 3 positions at most, 2 per playbook; 3% of equity a trade; ≤ $3 per position, ≤ $20 in tokens.
- **Loss limits:** daily 5%, account 15%.
- **Daily profit ceiling (real money only):** no new buys once the day's closed profit reaches +15%, until the next day. It's a ceiling, never a target (GOING_LIVE.md).
- **Other rules:** one trade per token a day; launch checks (bundles ≤ 20%, the creator's launch buy ≤ 10%).

- **Marking open positions:** at 85% of the pool model's value for the limits. A risk record that can't be read or saved blocks new entries.

The paper lane `real_next` runs exactly this profile. Five pre-registered experiments each change one rule: `exp_regime`, `exp_confirm`, `exp_spike3` and `exp_rolling` (`logs/research/PREREGISTERED-2026-10-29.md`), and `exp_nolaunch`, which turns the launch check off (`logs/research/PREREGISTERED-2026-10-30-no-launch-check.md`).

Real money starts again only after `real_next` passes the gate in GOING_LIVE.md. Replays for a gate use point-in-time safety data only. `replay --exploratory` and the `tools/research/` scripts, on tapes before 29 Oct, are exploration and never count.

### The original strategy (`config/live.toml`, 27–28 Oct; the baseline `main` lane still runs it)

Calibrated on a live recording of tokens with at least $30k liquidity (15 s polls, 2026-10-27). In it, a fixed 8% stop was touched by noise alone in 24% of random 10-minute windows, and pools under $30k were far worse.

| | rule | why |
|---|---|---|
| Universe | liquidity ≥ $30k, age ≥ 60 min, no "new pair" entries | launch-minute pairs are sniper/bundler territory with the highest rug rate |
| Signals | 5-min volume ≥ 3× the hour's average with buyers leading, **unless the price already rose > 3% in the last 5 min**. Breakouts and dip-buying are off | breakouts had no edge after costs; dip-buying won in-sample and lost out of sample (see below) |
| Rug check | mint + freeze authority revoked · LP ≥ 80% locked/burned · dev ≤ 5% · top-10 ≤ 30% · insider networks ≤ 8% · ≥ 400 holders · RugCheck score ≤ 35 and no danger flags · **no Token-2022 traps** (changeable transfer fee, permanent delegate, transfer hook, pausable, frozen-by-default) · unknown = fail | |
| Volatility | measured per token from our own polls; no trade until measured; skip if > 14% or < 2% per 10 min | too noisy: a stop we can afford sits inside the noise · too calm: can't pay the ~2% round trip (stablecoins) |
| Stop | 2σ (10-minute horizon), clamped 10–22% | |
| Size | 1% of equity at risk ÷ stop distance, ≤ 10% of equity, ≤ 0.5% pool impact, ≤ $25 | a rug gaps through any stop, so the position cap is the true worst case |
| Take profit | sell half at +1R, move the stop to entry +2% (covers fees), trail the rest at 1.5σ (10–22%) from the high; hard take-profit at 5R | |
| Get out | liquidity −30% · volume fades below 35% of entry · no +0.5R after 20 min · 90 min max | |
| Costs (measured) | ~1% per side on pump.fun pools (pool fee + Jupiter 10–50 bps) + ≤ 0.0003 SOL priority fee per swap | round trip ~2%: the strategy needs winners that clear that |

On 100 identical simulated nights, the new exit logic (vol stops + scale-out) lifted the median close from $42.81 to $44.30 and cut the average max drawdown from 15.4% to 9.9%. The simulator has no edge by design, so that's a better *risk profile*, not proof of profit.

**Overnight re-tune (2026-10-28).** 6.9 h of 15 s tapes (~350 tokens). Parameters were chosen on the first 3.3 h with a 6,912-combination grid, judged by main effects; the last 3.6 h were held back, with pass/fail rules written down before that recording started.

| on the tapes | trades | P&L per $100 session | |
|---|---|---|---|
| previous rules, tuning data | 4 | −$0.72 | 3 of 4 were breakouts; all 3 lost |
| previous rules, held-out data | 8 | −$1.09 | 7 of 8 were breakouts |
| dip-buying candidate, tuning data | 7 | +$2.33 | one trade was $1.61 of it |
| dip-buying candidate, held-out data | 7 | −$2.32 | 0 wins; a 3 h live dry run with real quotes lost too (11 trades, 2 wins, −$3.53) → rejected |
| **current rules, all 6.9 h** | 3 | −$0.16 | trades rarely; no proven edge |
| hold experiment (see Tuning), all 6.9 h | 5 | ≈ +$2.3 | 5 wins, but 3 came in one hour and were still open when the tape ended (finished on 1-min candles): promising, not proof |

Also measured: tokens that pass the rug rules and are ≥ 60 min old still drop ≥ 30% in a single 15 s poll about 0.2 times per token-hour (~6% of 20-minute holds), straight through any stop. Keep positions small.

### Confirmation entries, market breadth, replay

- `exec.confirm_polls = N`: don't buy the signal poll. Arm it, then buy once the price has held N polls (never more than `confirm_max_dip_pct` below the signal price, and not falling on the buying poll). Faded or unconfirmed signals are cancelled and logged.
- `risk.breadth_min_up = 0.45`: no new longs while fewer than 45% of liquid tokens are up over `breadth_window_min` (a falling market). The log records each risk-on/risk-off switch.
- `replay`: run any settings on recorded market tapes (`run --tape`), paper fills with measured costs:

```bash
.venv/bin/python -m nightshift run --trade dry-run --tape logs/market.jsonl          # record while you dry-run
python3 -m nightshift replay logs/market.jsonl --fetch-rugcheck --set exec.confirm_polls=2 --set risk.breadth_min_up=0.45
```

Replay reproduced a live dry run's entries exactly (same tokens, same minutes); its exits come out about 1% worse per trade than real quotes, so treat replay results as slightly conservative.

### Where the data comes from

| Source | Used for | Key |
|---|---|---|
| GeckoTerminal | discovery (new, trending and top-volume pools), 1- and 5-minute candles for `calls` and `hindsight` | none |
| DexScreener | discovery (profiles, boosts) and every token's price, liquidity, volume and buys/sells, every 15 s | none |
| Jupiter token lists | discovery: trending (1 h), top organic score (5 min), most traded (5 min); each token's **organic score** (how much of its trading is real buyers, not bots) is logged with every flag and in the market card, so the hindsight report can show whether it predicts anything before any rule uses it | your Jupiter key |
| RugCheck.xyz | safety: authorities, LP lock, holders, insiders, score | none |
| Helius (`getTransactionsForAddress`, `getTokenLargestAccounts`) | launch checks: a token's first trades and its top holders now | your Helius key |
| PumpPortal (wss, `subscribeMigration`) | every pump.fun graduation as it happens (`run.pumpportal`) | none (free stream) |
| CoinGecko paid API (`pro-api.coingecko.com/api/v3/onchain`) | the same GeckoTerminal data when the free tier refuses (`run.coingecko_per_day`), and first for batch jobs | your key, `coingecko_api_key` in `~/.config/nightshift/settings.json` (Basic: 300/min, 100,000/month) |
| Jupiter swap API | quotes for every buy and sell (dry run and real), the swaps themselves | your Jupiter key |
| Helius | Solana RPC: balances, simulating each swap before signing, sending | your Helius key |
| Telegram public pages | new posts from public channels (below) | none |

### Speed

Measured 28 Oct on the same 5 active tokens, polled every 2 s for 90 s: DexScreener's price changed 1–2 times (a pair's price is often 45–90 s old), Jupiter's price API 8–14 times (6–11 s old), and Helius's on-chain stream pushed every transaction as it happened (12 to 27,006 of them). So:

- **Exits react to each trade on-chain** (`run.chain_stream`): the bot follows every token it holds over a Helius WebSocket (standard pubsub, stdlib client, no new dependency), and each transaction that lands triggers an immediate Jupiter re-price and exit check, at most once a second. Measured on a paper position in BONK: 78 re-prices in 2.5 minutes, a median 1.2 s apart. A token trading 100+ times a second is left to the fallback.
- **Fallback re-price every 3 s** (`run.fast_price_s`) from Jupiter while positions are open. The broad 15 s scan stays on DexScreener for volume and liquidity.
- **Jupiter Developer plan:** 600 requests a minute for the account (checked: 119/min with none refused); price lookups take ~170 ms, swap quotes ~285 ms. `live.jupiter_rpm = 300` per executor.
- **Telegram channels are read every 30 s.**
- **Solana only.** The bot is built on Jupiter, Helius and RugCheck, all Solana; a swap costs a fraction of a cent there, against dollars on Ethereum. Base or BSC would mean a second wallet, router and set of rug checks.

Limits to know: Jupiter's free tier is 60 requests a minute for the whole account (all keys); the Developer tier is 600. Helius's free plan includes WebSockets. Same-block sniping needs paid gRPC streams, Jito bundles and a server next to the validators; that's a race a $100 account can't win, so the target is seconds, not milliseconds.

### Telegram channels: watched live, no login

Public channels can be read from their public page, `t.me/s/<handle>`, with no Telegram account. List them in `config/live.toml`:

```toml
[telegram]
channels = ["inside_calls"]   # public handles
mode = "check"                # each token posted goes to Your picks: graded on every rule, never bought ("buy" buys if it passes, "off" only logs)
every_s = 120
```

New posts appear in the console's **Telegram** card and log tab, and every token address in them (including DexScreener / pump.fun links) is graded like a pasted pick. Private groups can't be read this way. The Telegram app's own data on the Mac is encrypted; reading it, or using the Telegram API, would mean logging the bot in as you, which this project doesn't do.

### Telegram call channels: test them before you trust them

```bash
python3 -m nightshift calls ~/Downloads/Telegram\ Desktop/ChatExport_2026-10-28/result.json --out calls.json
```

In Telegram Desktop, open the channel → ⋯ → **Export chat history** → format **JSON**, text only (no media). No login and no Telegram API are involved: the tool reads that file, takes the first post of every Solana address, and fetches 1-minute candles from GeckoTerminal. It then measures what buying 1 minute after the post would have done (+30% / −15% / 60 min, 2% round trip; all adjustable). It also reports how far each token had already run before the post. Calls that come after a big run usually mean the followers are the exit liquidity. A channel is worth wiring into the bot only if its calls clearly beat random entries (about −2% net, i.e. the cost) on our tapes. Even then, every call still has to pass the rug check. GeckoTerminal's free API only keeps 180 days of 1-minute prices, so older posts are skipped.

Channels tested 28 Oct (only posts from the last 6 months have price history):

| Channel | Calls with prices | Buy 1 min after the post | Buy 3 min after |
|---|---|---|---|
| Insider Calls (@inside_calls) | 60 | **+5.3% a trade** (± 2.0; median +4.0%; +2.7% without its best 6) | +2.0% |
| wuzie makes money | 5 | −9.2% | – |
| BULL HOUSE | 3 | −4.9% | – |

Insider Calls is the first source that beats random entries, but it's fading (older half +9.0%, newer half +1.5%) and every minute of delay costs about 1.5% a trade. The `calls` rule set in `config/compare.toml` follows it live, as fast as the rules allow (`telegram.mode = "buy"` with `buy_from = ["inside_calls"]`, no volatility wait).

The first channel tested (a private-sale group, 2.5 years): 38 addresses, but only 12 were tokens; the rest were buyer wallets and pools quoted in buy-bot posts. 10 of the 12 tokens have no liquidity today. Nothing to wire in. For a tip you trust, paste it into **Your picks** instead.

### Paper experiments: top movers and Telegram discovery

Two separate experiments, each in its own process with its own state and logs. Nothing else imports them, they load no wallet or swap code, and they can't place a real order or change a running lane. Each is judged by rules written down before its results came in: they don't count until their pre-registration is on GitHub.

```bash
tools/movers.sh start | stop | restart | status | report      # config/movers.toml
tools/tgcalls.sh start | stop | restart | status | report     # config/tgcalls.toml
```

**CoinGecko top movers** (`logs/research/PREREGISTERED-2026-10-30-top-movers.md`). A coin on the top gainers has already risen: does it still have a move left, after costs? It polls CoinGecko's Solana list every 15 minutes and the whole top 1,000 every 6 hours (about 113 credits a day, capped at 150; CoinGecko's own gainers endpoint needs a higher plan, so the list is ranked here), records why the bot did or didn't trade each mover, and follows its price for 24 hours. Two paper lanes run the real-money profile on the movers: one as it is, and one where top-10 concentration leaves out vesting contracts, pools, burn addresses, bridges and likely exchanges. The 30% rule isn't changed anywhere else. `tools/research/movers_study.py` is a 30-day study of the same signal, for context: `logs/research/2026-10-30-top-movers-study.md`.

**Telegram discovery** (`logs/research/PREREGISTERED-2026-10-30-telegram-discovery.md`). Copying `t.me/faycalldegen` loses money, so a post only puts a token on a watch list, and it never counts as a reason to buy. It reads the channel's public page every minute with no login, keeps only each contract's first public mention, and follows what it did next (lane A, no trades). Lanes B to E can buy only on Nightshift's own signal, through the quick playbook's rules and a sell route, with wallet-flow checks, depth and crash checks, or both on top. Anything missing refuses the trade and is counted. Each lane's trades are scored at a 1-minute and a 5-minute delay, at normal and bad-case costs.

### Hindsight: what happened to everything the bot bought, skipped or blocked

```bash
python3 -m nightshift hindsight                    # logs/dryrun, last 48 h -> logs/hindsight-<time>.md (~7 min of API calls)
python3 -m nightshift hindsight logs/ --hours 24
```

Every decision in the logs is graded by what the price did next (GeckoTerminal 5-minute candles, DexScreener for today): the move after 1 h, 4 h and now, the best and worst point in the first hour, what buying right then would have made (+15% target, −15% stop, at most 1 h, after a 2% round trip), and whether the token is dead now. It's grouped by what the bot did, skip reason, rug-check reason, signal type and the token's move in the hour before the signal, with each trade and what the price did after the sale. Bad prints (one candle 10× away from its neighbours) are clipped.

First run, 28 Oct (288 decisions about 44 tokens since the evening before; `logs/hindsight-20261028-overnight.md`):

- **Dip-buying caught falling knives:** tokens it flagged are down a median 59% since, and the ones it bought (−15%, −21%, −12%, −1%) mostly kept falling; $SIB went to zero minutes after the session sold it. It stays off.
- **The rug check costs nothing:** blocked tokens would have done no better than the ones that passed (−3.8% per trade for "insiders over the limit" vs −2.8%). It stays as it is.
- **The skips cost nothing either:** cooling off after losses −3.0%, too volatile −1.6% (with ±35% swings in the first hour), not enough history −0.1%.
- **Exits weren't too early:** the median price an hour after a sale was 1.9% below it. Holding 60 minutes would have been worse overall (−14% a trade, because of the dip trades that collapsed), slightly better for the spike trades alone.
- **Memecoins decay fast:** tokens that were up 10%+ on the hour can still give +15% within the hour, but a median −64% and 43% dead within the day. Never hold for hours.
- **A pattern that didn't survive the next session:** spikes in tokens already down 10%+ on the hour lost 8.4% a trade overnight (7 signals) but made 8% the next morning (6 signals). `scanner.max_drop_pct` (skip a signal in a token down more than this over `trend_window_min`) is in the code for testing, off by default; on the replays it only removed one winning trade, because the other rules already skip most falling tokens.

Read the report as a source of ideas for `config/compare.toml`, not as tuning: with a few dozen tokens, patterns flip from one night to the next. A rule earns its place by winning live, side by side.

### Tuning (do this before raising the caps)

Run `--trade dry-run` for at least 1–2 weeks and read every morning report. What matters is **expectancy per trade after costs** and the exit-reason mix, not the win rate. If "no follow-through" and "breakeven stop" dominate, the signals have no edge at this latency, and no stop setting will fix that.

**The 28 Oct re-tune.** 3,000 random combinations of 14 entry and exit settings, chosen on the overnight tapes and checked on the day's. Winning on one half barely predicts the other (correlation +0.13): the best overnight combination lost $3.48 in the day. So `config/live.toml` changed only the settings that helped in **both** halves on average over everything else: spike 2× (was 3×), sell everything at +15% (was half at +1R), a 45-minute limit (was 90), and no volume-fade or 20-minute flat exit (volume always drops after a spike, so the fade exit sold nearly every trade after ~5 minutes). Replayed: +$2.86 overnight and +$0.74 in the day per $100, against −$1.10 and −$0.06 for the old rules, on 11 trades. A direction, not a proven edge.

**Selling in steps (`exec.ladder`), 28 Oct evening.** E.g. `[[50, 0.33], [95, 0.5]]`: a third at +50% (the stake back on a $10 buy), half the rest at +95%, the stop at breakeven after the first step, the rest on the trailing stop. Bought at the first flag, every one of the day's 186 spikes made +0.5% a trade this way and −2.7% with the +15% target: nine runners (+90% to +410%) pay for everything else. The live rules never see those runners: the ~8-minute volatility wait comes too late, and 4 of the 9 have insiders over 8%. The `fast_steps` and `fast_tp15` rule sets (no volatility wait, fixed 30% stop, insiders up to 12%, 5 slots of $10) replayed to +$8–12 per $100 that day, but lose without their best three trades, so they run side by side before any real money uses them. Scripts and results: `tools/research/`, `logs/research/`.

**One wallet, rules per token (`config/playbooks.toml`).** `run --set run.playbooks=config/playbooks.toml` sends each flagged token to the first `[[playbook]]` whose `match` fits (pool size, age, volatility, volume for the pool), and that playbook's rules decide its checks, rug limits, stop, size and exits; the position remembers its playbook through restarts. The session's own limits still cover the whole wallet. Now: pools under $133k get the fast entry and selling in steps (`wild`), the rest the fast entry and +15% (`quick`): +$24.14 per $100 on the 28 Oct replay, against +$1.41 for the live rules. It runs as the `router` rule set until it has won live. Write-up: `logs/research/2026-10-28-night.md`.

`--compare config/compare.toml` runs rule sets side by side (now: the live rules, the old rules as the control, the two fast rule sets, and Insider Calls) in **one process on one market feed** (same tokens, same polls, one console, a third of the API calls), each rule set with its own state folder and log. `tools/dryrun.sh` keeps that running 24/7 and restarts it if it ever exits:

```bash
tools/dryrun.sh start      # the one console http://127.0.0.1:8787 (this bot's own page :8788) · Compare in its sidebar
                           # + a hindsight report every morning from 08:00 (logs/dryrun/hindsight-<date>.md, on /experiments)
tools/dryrun.sh status     # stop · restart (after a code change: back in 30 s) · logs, tapes, reports in logs/dryrun/
tools/dryrun.sh autostart on   # a login item: resumes it after every restart, unless you stopped it by hand
.venv/bin/python -m nightshift run --trade dry-run --serve --compare config/compare.toml   # the same, by hand
```

Add a rule set by adding a `[[run]]` with an `id`, a `name` and its `set` overrides to `config/compare.toml`. Compare mode is dry-run or paper only: several rule sets can't share one real wallet. Stop and Sell everything act on the rule set that's selected.

It uses a never-funded test wallet (`~/.config/nightshift/dryrun-wallet.json`): don't send money to it.

A restart keeps each rule set's open positions and its closed balance, read from its own last log, so the balance stays in step with its daily and drawdown records. The console counts profit from what the rule set began with. A rule set whose state folder was cleared starts over, and real money reads its wallet.

The pause rules carry on in every mode, real money included: the closed trades they count, a losing streak in full and any pause still running, read from that mode's own logs, so a restart doesn't change when one fires. Clearing a state folder doesn't clear them.

**Launch checks and PumpPortal (29 Oct, on paper first).**
- What a launch check reads: when a token is flagged, `nightshift/feeds/launch.py` reads its first 5 blocks from Helius with one call. It measures how much of the supply three groups held when those blocks were over:
  - **bundles**: wallets that bought in a block with 4+ buys;
  - **the creator**: its own launch buy;
  - **snipers**: the other early buyers.
  It also measures how much the bundles and snipers still hold now, among the top 20 holders. The pool a token moves to never counts as a buyer.
- The rules: `rug.max_launch_bundle_pct`, `rug.max_launch_dev_pct` and `rug.max_launch_sniper_pct`, all off (0) by default. A token that wasn't measured is never blocked by them.
- The evidence so far: on the 36 tokens our bots traded on 28–29 Oct, bundles ≤ 20% and creator ≤ 10% kept 16 tokens averaging +1.3% a trade. They refused 20 tokens averaging −7.7%. That's hindsight, so the `router_launch` lane (those two) and `router_snipers` (plus snipers ≤ 10%) test it live next to `router`.
- What gets logged: every `pass`/`filter` event carries the launch numbers, and every flag the discovery source that found the token first (`src`).
- PumpPortal: `run.pumpportal=true` (set in `tools/dryrun.sh`) puts every pump.fun graduation on the watch list the moment it happens, from PumpPortal's free websocket, about 1–2 a minute. Health events count how many it saw and how many no other source had listed yet.
- The real-money session uses neither until you switch.

**CoinGecko's paid API (29 Oct).** Its Basic plan allows 300 calls a minute but only 100,000 a month, so it's spent where the free tier fails (`nightshift/feeds/coingecko.py`):
- **The bots:** each asks GeckoTerminal's free API first. When that refuses, or is waiting after refusing, the bot asks the paid one, up to a daily cap (`run.coingecko_per_day`): 600 for each of ETH, BASE and BNB, 200 for the Solana paper run.
- **Batch jobs:** the morning hindsight report and the Telegram backtests use the paid API first: 600 and 300 calls a run.
- **Monthly total:** that's at most ~85,000 calls.
- **Checking use:** `python -m nightshift coingecko` shows the plan and this month's use.
- **The key:** it's sent in a header, never in a URL, so it can't reach a log.

**Other chains (`run --chain ethereum|base|bsc`). Archived on 30 Oct:** stopped to concentrate on Solana and save API credits. The code, logs and state folders are all kept, and `tools/chains.sh start` brings them back, with their sidebar entries and the comparison on Compare. What follows describes them when running. The same rules on another market, paper trading only (no wallet,
nothing sent): DexScreener and GeckoTerminal for that network, GoPlus's token security report instead of RugCheck,
mapped onto the same safety fields so the rug rules don't change (an owner who can still mint, pause or blacklist
counts as mint/freeze authority; honeypots, unsellable tokens, changeable or >10% taxes and unpublished code are
danger flags; GoPlus has no insider data, so that check is skipped). Paper fills charge each pool's own fee where
GoPlus knows the pool, the token's buy and sell tax, and the chain's network fee. `tools/chains.sh start` runs
`config/compare-chains.toml` (the router rules real money uses, and the 28 Oct live rules) on all three, consoles on
ports :8791 (Ethereum), :8792 (Base), :8793 (BNB Chain), all in the one console's sidebar; Compare shows them against
Solana over the same hours, and
`tools/research/chains_report.py` lists what each one flagged, blocked and bought.

**Fixed take-profit (`exec.take_profit_pct`).** Selling everything at +30% or +40% changes nothing on our tapes: across 3,456 exit combinations, no trade the bot took ever got past +18.5%. Spikes that did run +30–110% in an hour were almost all tokens the bot refuses: one insider-held token (91% of supply) six times, and two that moved 28–48% per 10 minutes, too wild for any stop. On the spikes it would trade, a +15% target was hit 5 times in 8 (+20%: 2 in 7), which is why the 28 Oct rules sell everything at +15%. Hold time: 45–60 min beat 20, 90 and 120 min.

## Layout

| Path | What |
|---|---|
| `nightshift/agents/scanner.py` | volume spike (m5 vs h1/12, optional no-chase filter), dip in a falling token, new pair + buy share, 1h-high breakout, per-token realised volatility. Flags only |
| `nightshift/agents/rugcheck.py` | liquidity, authorities, LP lock, dev wallet, top-10, insiders, holders, Token-2022 extensions, RugCheck score/flags. Unknown = fail |
| `nightshift/agents/sizer.py` | risk-based: risk% ÷ this trade's stop, capped by max position % **and** pool depth |
| `nightshift/agents/executor.py` | exit rules + paper fills on a constant-product pool model |
| `nightshift/agents/live_executor.py` | real fills via Jupiter, guards, caps, state persistence, rent reclaim |
| `nightshift/agents/logger.py` | JSONL event log. The log *is* the event stream the dashboard reads |
| `nightshift/agents/equity.py` | closed-equity curve, drawdown, win rate, expectancy, profit factor, costs |
| `nightshift/chain/` | encrypted keystore, Solana RPC + simulation guard, SPL instructions, sends, Jupiter Swap v2 |
| `nightshift/calls.py` | backtest a Telegram chat export's token calls on GeckoTerminal 1-minute candles |
| `nightshift/picks.py` | "Your picks": pasted addresses the engine grades every poll and buys when every check passes |
| `nightshift/experiments.py` | summarises the side-by-side dry runs' logs for the `/experiments` page |
| `nightshift/hindsight.py` | `hindsight`: grades every logged decision by what the token's price did afterwards |
| `nightshift/feeds/stream.py` | the live chain stream: a small stdlib WebSocket client following the held tokens' transactions |
| `nightshift/feeds/telegram.py` | reads public Telegram channels' public pages; new posts' tokens go to Your picks |
| `nightshift/wallet_cli.py` | `wallet new / import / address / balance / receive / send / export` |
| `nightshift/selftest.py` | `selftest`: one $3 round trip through the real executor, before the first real session |
| `nightshift/engine.py` | the per-tick pipeline, kill switch, rate cap, cooldowns, loss-streak pause, STOP/FLATTEN |
| `nightshift/feeds/sim.py` | seeded memecoin market simulator (assumptions in its docstring) |
| `nightshift/feeds/live.py` | GeckoTerminal new pools + DexScreener refresh + RugCheck enrichment |
| `dashboard/console.html` · `experiments.html` | the console (SSE from the engine, or replay of a `.jsonl` file) and the experiments page |
| `dashboard/index.html` | the original terminal view, at `/classic` |
| `config/nightshift.toml` · `grok_clone.toml` · `live.toml` | sim rules · the original's rules · live rules |
| `tools/build_demo.py` | records real runs and embeds them in a standalone demo page |
| `config/playbooks.toml` | one wallet, rules per token: which tokens each playbook takes and its rules |
| `tools/research/` · `logs/research/` | the studies behind the rules (sweeps, scenarios, router, scalping) and their results |
| `tools/dryrun.sh` · `config/compare.toml` | the side-by-side dry run (one process, every rule set in the compare file), kept running 24/7 |
| `tools/chains.sh` · `config/compare-chains.toml` | the same rules paper-trading Ethereum, Base and BNB Chain, one process per chain. Archived on 30 Oct |
| `nightshift/movers/` · `tools/movers.sh` · `config/movers.toml` | paper experiment: do CoinGecko's top movers still have a move left to trade? |
| `nightshift/tgcalls/` · `tools/tgcalls.sh` · `config/tgcalls.toml` | paper experiment: Telegram calls as a watch list, with Nightshift's own signal and stronger checks |
| `nightshift/shell.py` · `dashboard/shell.html` | the one console: every bot behind one page, picked from a sidebar |

```bash
.venv/bin/python -m unittest discover -s tests    # 197 tests (plain python3 skips the live ones)
```

## What the simulator says (and what it can't)

200 simulated nights per preset (identical markets), $44.82 start:

| rules | median close | worst | best | losing nights | nights losing half | nights ≥ 2× | nights ≥ 260× | avg fees |
|---|---|---|---|---|---|---|---|---|
| nightshift | $40.83 | $34.11 | $61.79 | 66.5% | 0% | 0% | 0% | $3.37 |
| grok_clone | $32.45 | $6.31 | $87.29 | 78.0% | 25.5% | 0% | 0% | $5.54 |

The simulator is deliberately built with **no free edge**: by the time a poller sees a pump, most of it is done, and snipers sell into followers.
So it tests the plumbing and the **risk controls**, not whether a strategy makes money. It shows that 24–44% sizing turns an ordinary losing night into a wipe-out, and that at a $45 account, network and DEX fees alone cost about 7% a night.
Only live data can show whether the signals have edge, and even then only after many nights.

Never paste a seed phrase or private key into any bot, site or Telegram channel, and certainly not one from a "Grok bot" post.

Not financial advice. Memecoin trading has a high chance of total loss.
