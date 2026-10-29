# Reverse-engineering "Grok Bot Terminal"

Source: an X post by @nikola_mr64990 (screenshots + a ~20 s looping dashboard clip, analysed frame by frame).
Claim: $44.82 → $11,643.21 overnight (23:00 → 07:00), 64 trades, 43 W / 21 L, "six agents logging every trade".

## 1. What the dashboard actually shows (UI spec)

| Zone | Contents |
|---|---|
| Header | Logo, `Grok Bot Terminal v1.0-night`, status `running · 23:47:16` → `morning · 07:00:00`, current-action pill (`EXECUTOR · ENTERED $FROTH`, `RUG CHECK · FILTERED $DOZY`, `TRADE CLOSED · LOGGED $YETIX`), tagline "every trade gets a reason", balance, trades, wins, losses, badge `paper off · live` |
| Agents column | **Scanner** (SCAN) "flags only, never trades" · **Rug Check** (PASS/FILTER) "nothing executes before a pass" · **Sizer** (IDLE/SIZE) "never trades a fixed ticket" · **Executor** (LIVE/FLAT) "slippage cap 2.0%" · **Logger** (WRITE/IDLE) "no trade without a reason" · **Equity** (UPDATE) "updates on every close" · **You** (READING) "reads the log in the morning" |
| Live flow | `SCAN → CHECK → SIZE → EXEC → LOG`, "checked N", 4 scanner chips (`$HOOPL vol 7.8×`, `$MANGO9 spike 3.0×`, `$KRILLO LP 87% locked`, `$KAPPU buys 63%`), rug-check node, executor node, live price line of the open trade |
| Tiles | Filtered (count + skipped), Sizer (% of equity + $), Logger (line #), Equity (last-close P&L) |
| Trade card | symbol, LONG, live %, entry, exit, slip, size (% of equity), entry reason, exit reason, OPEN/CLOSED |
| `tail -f night.log` | two-line entries: `23:43 ENTER $FROTH size 25%` / `spike 4.6× · dev wallet 3%` |
| Result | start vs now bar, W/L, "one night · 23:00 → 07:00", fine print **"trade-level detail illustrative"** |
| Log table | time · ENTER / EXIT / FILTERED · symbol · reason · P&L, size or "not traded" |

## 2. The rules, inferred from the log lines

**Entry signals (scanner):**
- Volume spike, about 3× or more: "spike 4.6×", "volume 3.9×", "vol 7.8×"
- Buy pressure: "buys 72% of flow", "buys 79%"
- New pair: "new pair 2m old"
- Breakout: "breakout over 1h high"

**Rug filters (rug check):**
- LP lock %: passes at 86–94%
- LP lock duration: "LP locked 2h only" fails, while 90d and 120d pass
- Dev wallet %: 3% passes, 31% fails
- Dev selling: "dev sold 40% in 3m" fails

**Sizing:** 24–44% of equity on every trade. The size changes from trade to trade and the dashboard never explains why.

**Execution:** slippage cap of 2.0%. Fills show 0.7–1.47% slippage. Only one position is open at a time.

**Exits:**
- Fixed stop, at an inconsistent level: "stop 6% hit", "stop 7%", "stop 13%"
- Take-profit at 2R or 3R
- Trailing stop
- "volume faded 60%"

So the architecture is a plain linear pipeline. Each stage can veto the trade and every decision gets written to a log.
"Six agents" means six functions, not six LLMs. Nothing in the flow needs a model at run time.

## 3. Does the claim hold up? No.

1. **The dashboard says it is a mock-up.** Under the result bar, in small print: *"trade-level detail illustrative."*
2. **The math doesn't work with its own rules.** 259.8× over 64 trades means the account grew about **9.1% of total equity on every single trade, losers included**.
   With the rules shown (a stop around 8%, take-profit at about 2.5R, roughly 30% size), a win adds about 6% of equity and a loss takes about 2.4%.
   Even with a perfect 43 W / 21 L record, that compounds to about **7×**. Allow 2.5% round-trip cost and it drops to about **4.5×**, not 260×.
3. **The slippage figures are too low for these tokens.** One example is a $3,027 buy ($YETIX, 29% of $10,438) with 1.24% slippage.
   On a constant-product pool, that needs about $490k of liquidity. Two-minute-old memecoin pairs usually have $10k–$50k.
4. **The numbers contradict each other.** At 03:48 the Sizer card reads "27% of $1,882.17" while the balance shows $1,343.47.
5. **The night is scripted.** The whole 8-hour night plays in about 20 s, and every token name is an invented placeholder ($FLUMP, $GLORP, $HONKR, …).
6. **It's built to funnel clicks.** The post has an all-caps hook, borrows the name "Grok" from xAI's chatbot, and points to "the full build in the article below".
   That pattern usually ends at a Telegram bot or website that asks for a wallet private key or seed phrase, or a deposit.
   **Never give either one to anything that came from a post like this.**

## 4. What's worth keeping

The *design* is good, even though the results are made up:

- Separation of duties: the scanner can't trade, and nothing executes without a rug-check pass.
- A sized ticket instead of a fixed one, plus a slippage cap.
- A structured reason on every decision (enter, exit and filter), written to a log you read in the morning.

## 5. Our version: Nightshift

The pipeline, agents and log-first dashboard stay the same. These parts change:

| | Grok Bot (as shown) | Nightshift |
|---|---|---|
| Size | 24–44% of equity per trade | risk-based: 1% equity at risk ÷ stop distance, capped at 10% of equity **and** at 1% pool impact |
| Fills | "slip 1.3%" (no model) | constant-product AMM impact from real pool liquidity, plus DEX fee and network fee on both legs |
| Concurrency | 1 position | up to 3, with a per-token cooldown |
| Blow-up guard | none shown | kill switch at −15% on the night, plus a trades-per-hour cap |
| Rug check | LP %, lock time, dev % | the same, plus mint/freeze authority, top-10 concentration, RugCheck.xyz score and danger flags; anything unknown fails closed |
| Data | not stated | GeckoTerminal new pools + DexScreener pair data + RugCheck.xyz report (or a seeded market simulator) |
| Mode | "paper off · live" | paper first; live order routing is a deliberate later step |
| Log | screenshot | JSONL event log. The dashboard replays it, and `report` turns it into a morning summary and CSV |
| Honesty | "illustrative" | the `grok_clone` preset runs their rules on the same market so you can compare |
