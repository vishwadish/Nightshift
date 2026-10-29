# 29 Oct: is "spikes >= 2x that haven't run +3% yet" costing profit? And which data sources would help

## The entry filters, replayed (tools/research/run_up.py)

24 Solana tapes as one stretch, router playbooks, paper fills with pool-size costs, split at 29 Oct 06:00. The part
before the split includes 28 Oct, which the rules were picked on; the part after it is new data. $ per $100:

| setting | before 06:00 | after 06:00 | total |
|---|---|---|---|
| **as now: wild 3%, quick 10%, spike 2x** | **+40.93 (37 trades)** | **-16.87 (16)** | **+24.06** |
| wild 6% / 10% | +34.36 | -16.87 | +17.49 |
| wild 20% | +30.96 | -15.42 | +15.54 |
| wild no limit | +30.96 | -15.23 | +15.73 |
| quick 20% | +34.15 | -15.43 | +18.72 |
| quick no limit | +34.82 | -15.43 | +19.39 |
| both no limit | +35.43 | -15.43 | +20.00 |
| spike 1.5x | +25.66 (50) | -15.19 | +10.47 |
| spike 3x | +21.60 (29) | -17.62 | +3.98 |

**Verdict:**
- The current settings are the best of these. Loosening the +3% limit or the 2x spike makes less, not more.
- After 06:00 every version lost $15–18 per $100. That loss doesn't come from this filter.
- The rules are losing on new data, as real money did (-14.4% for the session).

## Data sources (web research, 29 Oct)

Vendor and affiliate pages; verify prices on each site.

**What we use now:**
- DexScreener (free; 300/min pairs, 60/min profiles and boosts, no history).
- GeckoTerminal (free, 30/min for this whole machine: the bottleneck with 6 bots).
- Jupiter Developer: paid, 15 s fresh stats, and /recent lists launches in 8 s.
- Helius free: the chain stream.
- GoPlus free: one address a call.

**Free, worth adding:** PumpPortal's websocket (wss://pumpportal.fun/api/data). New tokens and migrations are free; trades on chosen tokens cost 0.01 SOL per 10,000 events.

**Paid, would fix the bottleneck:**
- A CoinGecko API plan: the on-chain (GeckoTerminal) endpoints at a few hundred calls/min, for all four chains.
- Birdeye (websockets from ~$199/mo).
- Codex (websockets, launchpad events).
- Bitquery (streams).
- Helius Business ($499/mo, LaserStream gRPC): overkill for now.

**What traders say they use:**
- Tools: GMGN (smart money, copy trading), Axiom (Pulse: new / final stretch / migrated), Photon, BullX, Trojan.
- Filters commonly quoted:
  - dev holds ≤ 5%;
  - top 10 ≤ 30%;
  - bundle % ceilings, where a bundle is 4+ buys in one block (GMGN measures it by volume, Axiom by supply);
  - sniper and insider ceilings;
  - liquidity ~$5–8k;
  - 500+ holders.
- Exits commonly quoted: stops at -30 to -40%; targets 2x conservative, 5x aggressive.
- Copy trading: wallets with >60% wins over 30+ trades, 5–7 wallets at most.
- None of these sources publish verified results.

**Telegram callers:** the lists of channels online come without track records. Ours so far:

| channel | result | trades |
|---|---|---|
| Insider Calls | +5.3% a trade, fading | 60 |
| lowtaxbsc | -5.9% | 39 |
| wuzie | -9.2% | 5 |
| BULL HOUSE | -4.9% | 3 |
