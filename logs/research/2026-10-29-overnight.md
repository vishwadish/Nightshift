# Does the bot do better running only overnight (9 pm – 7 am Eastern)?

29 Oct. Three sources of evidence.

## 1. 30 days of CoinGecko history (tools/research/overnight.py)

The data: 466 tokens the bot watched with $30k+ liquidity, 5-minute pool candles from 29 Sep to 29 Oct. The router's entry and exits were emulated on them: 8,846 trades, after fees and 1% slippage.

| | overnight 21–07 | day 07–21 | night − day (95% range, by day) | nights better |
|---|---|---|---|---|
| all trades | −0.62% (3,107) | −1.33% (5,739) | +0.70 pts (+0.08 to +1.32) | 19 of 30 |
| **wild** (pools < $133k) | **+0.27%** (980) | **−1.84%** (1,828) | **+2.10 pts** (+0.07 to +4.16) | 19 of 30 |
| quick (pools ≥ $133k) | −1.03% (2,127) | −1.09% (3,911) | +0.05 pts (−0.21 to +0.30) | 13 of 30 |

**Consistency.** The wild playbook does better at night in both halves of the month: +2.65 pts in the first half (11 of 15 nights better), +1.69 pts in the second (8 of 15).

**Other windows for wild:**

| Window | Avg a trade |
|---|---|
| 19–23 | +1.02% |
| 21–07 | +0.27% |
| 22–06 | +0.26% |
| 00–07 | −0.41% |

The best part of the night is the evening, before midnight. Picking a window after the fact flatters it.

**By hour, all trades:**
- The worst stretch is the US morning and midday (07–16: −0.5% to −2.6% a trade).
- The best hours are 19:00 and 22:00 (+0.13%) and 04:00 (−0.02%).
- Volume is highest 09–12 (median 5-min volume ~$370–400) and lowest 01–06 (~$235).

**Why wild does better at night:** it hits its 30% stop on 8% of trades at night against 14% in the day.

**Caveats:**
- Today's liquidity stands in for the past.
- Tokens alive today are survivors.
- 5-minute candles assume the stop comes before the high.

These shift every hour alike, so the comparison holds better than the absolute numbers. The candle simulation came out about 2 points a trade harsher than real fills on our wild trades.

## 2. Our own trades (real money and every paper copy, 28–29 Oct)

| | Trades | Avg a trade | Won | Total |
|---|---|---|---|---|
| Overnight 21–07 | 90 | +4.0% | 63% | +$34 |
| Daytime | 122 | −12.4% | 22% | −$149 |

That's only one night (28→29 Oct).

## 3. The exact rules on our 15-second tapes (tools/research/night_tapes.py)

Each window is its own $100 session, run through the router:

| Window | Result | Trades | Won |
|---|---|---|---|
| Day 28 Oct | +$37.07 | 18 | 13 |
| Night 28→29 | +$7.66 | 27 | 16 |
| Day 29 Oct | −$18.38 | 10 | 1 |

28 Oct is the day these rules were picked on.

## Verdict

- **Running small-pool (wild) trades only overnight makes sense.** It's the one finding that holds across 30 days and both halves of the month. Even then it's about break-even, not a big edge.
- **The quick playbook doesn't care about the clock, and lost about 1% a trade at every hour.**
- **Paper test.** Two lanes from 29 Oct 21:00:
  - `night_only`: the router, 21–07 only;
  - `night_wild`: wild only, 21–07, no quick.
- **New setting:** `risk.entry_hours` (e.g. `21-7`, local clock), for a whole rule set or one playbook.
