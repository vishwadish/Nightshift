"""The historical project (29 Oct, after the re-audit): build the universe, fetch history, run the walk-forward test.

  .venv/bin/python tools/research/hist.py universe [days=120]  # graduations from the chain (Helius), sampled by time;
                                                               # refuses once logs/research/hist/graduations.jsonl exists
  .venv/bin/python tools/research/hist.py fetch [per_day=30]   # CoinGecko 5-minute candles for a sample a day, plus SOL
                                                               # and BTC hourly prices
  .venv/bin/python tools/research/hist.py evaluate             # the development period only
  .venv/bin/python tools/research/hist.py holdout              # ONCE: the quick-only candidate on the held-out month

Frozen, in code (America/New_York): development = graduations before 2026-09-26; the hold-out = 2026-09-26 through
2026-10-26 (logs/research/PREREGISTERED-2026-10-29-quick-only.md). Every sampled token is evaluated, however few
candles it has. A signal whose candles end before it can exit gets more candles fetched; if the token never traded
again, the trade is a total loss (-100%): nothing is silently dropped.

Data: logs/research/hist/ (graduations.jsonl, candles/<pool>.json, prices.json; not in git). Reports, in git:
logs/research/hist-report-development.md, logs/research/hist-holdout-quick-only.md.
Candidates for the development period are fixed in CANDIDATES (each the real-money profile's entry with one change,
like the paper experiments; the 15-second confirmation can't be tested on 5-minute candles, so it isn't here).
Scope: pump.fun graduations (most of what the router trades), in their first two weeks at most. No historical safety
data: RugCheck at the moment of a past trade can't be rebuilt, so the rug check isn't applied.
"""
import asyncio
import json
import random
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nightshift.feeds.coingecko import PRO, pro_client  # noqa: E402
from nightshift.research import clock, sim, universe, walkforward as wf  # noqa: E402

DIR = ROOT / "logs/research/hist"
CANDLES = DIR / "candles"
GRADS = DIR / "graduations.jsonl"
PRICES = DIR / "prices.json"
REPORT_DEV = ROOT / "logs/research/hist-report-development.md"
REPORT_HOLDOUT = ROOT / "logs/research/hist-holdout-quick-only.md"
HOLDOUT_OPENED = DIR / "HOLDOUT_OPENED.json"

PER_DAY = 30
DEV_END = clock.at(2026, 9, 26)                 # development: graduations before this
HOLDOUT_START, HOLDOUT_END = clock.at(2026, 9, 26), clock.at(2026, 10, 27)   # the hold-out: 26 Sep through 26 Oct
HOLDOUT_MID = clock.at(2026, 10, 11)             # its two halves: graduations 26 Sep - 10 Oct and 11 Oct - 26 Oct
CANDIDATES = [
    sim.Rules("baseline"),                                         # the real-money profile's entry rules
    sim.Rules("spike3", spike=3.0),
    sim.Rules("regime_breadth", breadth_min=0.45),                 # the paper lane's market-mood filter
    sim.Rules("regime_sol", sol_trend_min=0.0),                    # SOL not down over the last 4 hours
    sim.Rules("rolling", rolling=(10, 3.0, 360)),                  # the paper lane's rolling pause
    sim.Rules("night", hours="21-7"),                              # entries 21:00-07:00 New York only
]
# pre-registered on 29 Oct before the hold-out was opened (PREREGISTERED-2026-10-29-quick-only.md): the quick rules
# alone, pools of $133k+ at the signal, everything else the profile's
QUICK_ONLY = sim.Rules("quick_only", min_liq=133_000.0)
DEV_BASELINE_MAX_DD = 14.8                       # the development baseline's max drawdown at median costs, % (the
                                                 # corrected run of 29 Oct, logs/research/hist-report-development.md)


def rpc():
    from nightshift.chain.rpc import Rpc, rpc_url
    from nightshift.config import load_config
    return Rpc(rpc_url(load_config(ROOT / "config/live.toml").live.rpc_url))


async def build_universe(days: float) -> None:
    if GRADS.exists():
        raise SystemExit(f"{GRADS} exists: the universe is frozen (read on 29 Oct). Move it aside to rebuild.")
    DIR.mkdir(parents=True, exist_ok=True)
    end = time.time() - 3 * 86400            # leave the last 3 days: their tokens need a few days of history
    r, n = rpc(), 0
    wins = universe.windows(end - days * 86400, end)
    print(f"{len(wins)} windows to read", flush=True)
    with open(GRADS, "a") as fh:
        for w0, w1 in wins:
            try:
                found, read = await universe.graduations_in(r, w0, w1)
            except Exception as e:
                print("window", clock.local(w0).strftime("%m-%d %H:%M"), str(e)[:100], flush=True)
                continue
            for g in found:
                fh.write(json.dumps({**g, "window": round(w0)}) + "\n")
            fh.write(json.dumps({"window": round(w0), "read": read, "marker": True}) + "\n")
            fh.flush()
            n += len(found)
    print("done", n, flush=True)


def graduations() -> list[dict]:
    """Each token once, at its first graduation (some graduate in two transactions, e.g. a retried migration)."""
    rows = [json.loads(line) for line in GRADS.read_text().splitlines() if line.strip()]
    first: dict[str, dict] = {}
    for g in sorted((r for r in rows if not r.get("marker")), key=lambda r: r["t"]):
        first.setdefault(g["mint"], g)
    return list(first.values())


def sample(grads: list[dict], per_day: int = PER_DAY, seed: int = 29) -> list[dict]:
    by_day = defaultdict(list)
    for g in grads:
        by_day[clock.day(g["t"])].append(g)
    rng, out = random.Random(seed), []
    for d in sorted(by_day):
        gs = sorted(by_day[d], key=lambda g: g["mint"])
        out += rng.sample(gs, min(per_day, len(gs)))
    return out


async def fetch_candles(c, pool: str, mint: str, before: float) -> list:
    r = await c.get_json(f"{PRO}/networks/solana/pools/{pool}/ohlcv/minute?aggregate=5&limit=1000"
                         f"&before_timestamp={int(before)}&currency=usd&token={mint}", retries=2)
    return ((r or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or []


async def fetch(per_day: int) -> None:
    CANDLES.mkdir(parents=True, exist_ok=True)
    c = pro_client()
    grads = sample(graduations(), per_day)
    if not PRICES.exists():
        t0, t1 = min(g["t"] for g in grads) - 86400, time.time()
        prices = {}
        for coin in ("solana", "bitcoin"):
            pts, a = [], t0
            while a < t1:
                b = min(a + 85 * 86400, t1)
                r = await c.get_json(f"https://pro-api.coingecko.com/api/v3/coins/{coin}/market_chart/range?vs_currency=usd"
                                     f"&from={int(a)}&to={int(b)}", retries=2)
                pts += [(p[0] / 1000, p[1]) for p in (r or {}).get("prices") or []]
                a = b
            prices[coin] = sorted(set(map(tuple, pts)))
        PRICES.write_text(json.dumps(prices))
        print("prices:", {k: len(v) for k, v in prices.items()}, flush=True)
    todo = [g for g in grads if not (CANDLES / f"{g['pool']}.json").exists()]
    print(f"{len(grads)} sampled tokens · {len(todo)} to fetch", flush=True)
    sem, done = asyncio.Semaphore(10), [0]

    async def one(g):
        async with sem:
            rows, before, now = {}, int(g["t"] + 1000 * sim.FIVE), time.time()
            for _ in range(4):                       # up to ~2 weeks, while it still trades
                try:
                    got = await fetch_candles(c, g["pool"], g["mint"], min(before, now))
                except Exception:
                    break
                for x in got:
                    rows[int(x[0])] = x
                last_day = sum(x[5] for x in got if x[0] >= before - 86400)
                if not got or before >= now or last_day < 20_000:
                    break
                before += 1000 * sim.FIVE
            (CANDLES / f"{g['pool']}.json").write_text(json.dumps(sorted(rows.values())))
            done[0] += 1
            if done[0] % 100 == 0:
                print(time.strftime("%H:%M:%S"), done[0], "of", len(todo), flush=True)
    await asyncio.gather(*(one(g) for g in todo))
    print("done", flush=True)


def load(t0: float, t1: float) -> tuple[dict, dict]:
    """The sampled tokens that graduated in [t0, t1): {mint: (graduation, candles, liquidity)}, and the accounting
    (every sampled token, and why any of them isn't evaluated)."""
    prices = json.loads(PRICES.read_text())
    quote = {"SOL": sim.price_fn(prices["solana"]), "USD": lambda t: 1.0}
    acct = defaultdict(int)
    data = {}
    for g in sample(graduations()):
        if not (t0 <= g["t"] < t1):
            continue
        acct["sampled"] += 1
        f = CANDLES / f"{g['pool']}.json"
        if not f.exists():
            acct["no candle file"] += 1
            continue
        rows = [r for r in json.loads(f.read_text()) if r[4] > 0]
        if not rows:
            acct["never traded after graduating"] += 1
            continue
        if not g.get("quote_reserve") or g["quote"] not in quote:
            acct["no opening reserve (liquidity can't be rebuilt)"] += 1
            continue
        acct["evaluated"] += 1
        acct["  of them, fewer than 20 candles"] += len(rows) < 20
        data[g["mint"]] = (g, rows, sim.liquidity(rows, g["token_reserve"], g["quote_reserve"], quote[g["quote"]]))
    return data, dict(acct)


def context(data: dict):
    """SOL's 4-hour return, and the sample's market breadth (share of its live $30k+ pools up over 30 minutes)."""
    prices = json.loads(PRICES.read_text())
    sol = sim.price_fn(prices["solana"])
    sol_ret = lambda t: ((sol(t) / sol(t - 4 * 3600) - 1) * 100) if sol(t - 4 * 3600) else None
    ups = defaultdict(lambda: [0, 0])
    for g, rows, liq in data.values():
        for i in range(6, len(rows)):
            if liq[i] >= 30_000 and rows[i][0] - rows[i - 6][0] <= 1800:
                b = ups[rows[i][0]]
                b[0] += rows[i][4] > rows[i - 6][4]
                b[1] += 1
    return sol_ret, sim.price_fn(sorted((t, u / n) for t, (u, n) in ups.items() if n >= 8))


def priced(data: dict, scenario: str, rules: sim.Rules) -> tuple[list[dict], list[tuple[str, int, str]]]:
    """Every signal with its exit under a cost scenario, and the signals that have no exit in the candles. Those
    count as a total loss: the token never traded again after the signal (prepare() first fetches more candles, so
    it's not just a fetch that stopped early)."""
    out, none = [], []
    for g, rows, liq in data.values():
        for sg in sim.signals(rows, liq, g["t"], rules):
            x = sim.exit_of(rows, sg["i"], sg["book"], sg["liq"], sim.COSTS[scenario])
            if x is None:
                none.append((g["mint"], sg["i"], sg["book"]))
                x = (-100.0, "never traded again", sg["t"] + sim.limit_min(sg["book"]) * 60)
            out.append({**sg, "token": g["mint"], "net": x[0], "why": x[1], "exit_t": x[2], "week": clock.week(g["t"])})
    return out, none


async def extend(data: dict, needs: list[tuple[str, int, str]]) -> int:
    """Fetch the candles up to each such signal's time limit (plus an hour) and merge them in. Returns how many
    pools got more candles."""
    c, n = pro_client(), 0
    for mint in {m for m, _, _ in needs}:
        g, rows, _ = data[mint]
        last = max(rows[i][0] + (sim.limit_min(book) + 60) * 60 for m, i, book in needs if m == mint)
        got = await fetch_candles(c, g["pool"], g["mint"], min(last, time.time()))
        have = {int(r[0]) for r in rows}
        new = [x for x in got if int(x[0]) not in have and x[4] > 0]
        if new:
            n += 1
            f = CANDLES / f"{g['pool']}.json"
            f.write_text(json.dumps(sorted({int(r[0]): r for r in json.loads(f.read_text()) + new}.values())))
    return n


async def prepare(t0: float, t1: float, rules: sim.Rules):
    """Load a period; fetch more candles for any signal with no exit yet; load again if that changed anything."""
    data, acct = load(t0, t1)
    _, none = priced(data, "median", rules)
    extended = await extend(data, none) if none else 0
    if extended:
        data, acct = load(t0, t1)
    _, still = priced(data, "median", rules)
    acct["signals with no exit in the first fetch"] = len(none)
    acct["  pools fetched again for them"] = extended
    acct["  never traded again, counted as -100%"] = len(still)
    return data, acct


HEADER = ["| candidate | trades (tokens, days) | avg % a trade | median | won | P&L on $100 | halves | weeks + | worst day | "
          "max DD | avg w/o top 3 | top token | vs baseline, same token-days |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]


def table_rows(res: dict, base: list) -> list[str]:
    rows = []
    for name, (taken, m) in res.items():
        if not m.get("trades"):
            rows.append(f"| {name} | 0 | | | | | | | | | | | |")
            continue
        pr = wf.paired(taken, base) if name != "baseline" else {}
        rows.append(f"| {name} | {m['trades']} ({m['tokens']}, {m['days']}) | {m['avg']:+.2f} | {m['median']:+.2f} | {m['won']}% | "
                    f"{m['pnl_usd']:+.2f} | {m['halves'][0]:+.2f} / {m['halves'][1]:+.2f} | {m['weeks_positive']} | "
                    f"{m['worst_day_pct']:+.2f}% | {m['max_dd_pct']:.1f}% | {m['avg_without_top3']:+.2f} | "
                    f"{m['top_token_share'] if m['top_token_share'] is not None else '-'} | "
                    + (f"{pr['mean_diff']:+.2f} pts on {pr['pairs']}" if pr.get("pairs") else "-") + " |")
    return rows


def evaluate() -> None:
    t0 = min(g["t"] for g in graduations())
    data, acct = asyncio.run(prepare(t0, DEV_END, sim.Rules("profile")))
    sol_ret, bfn = context(data)
    lines = [f"# Walk-forward, development period: {acct.get('evaluated', 0)} pump.fun graduations evaluated", "",
             f"Graduations {clock.day(t0)} to {clock.day(DEV_END - 1)} (America/New_York), {PER_DAY} a day sampled. The "
             f"hold-out ({clock.day(HOLDOUT_START)} through {clock.day(HOLDOUT_END - 1)}) isn't in this report.", "",
             "**Accounting:**", "", *[f"- {k.strip()}: {v}" for k, v in acct.items()], ""]
    for scenario in ("median", "p75"):
        res, by_week = {}, defaultdict(dict)
        base_sigs, _ = priced(data, scenario, sim.Rules("profile"))
        for rules in CANDIDATES:
            sigs = [x for x in base_sigs if sim.keep(x, rules, sol_ret, bfn)]
            taken, days = wf.portfolio(sigs, rules)
            res[rules.name] = (taken, wf.metrics(taken, days))
            for t in taken:
                by_week[t["week"]].setdefault(rules.name, []).append(t["net"])
        lines += [f"## Costs: {scenario} fills", "", *HEADER, *table_rows(res, res["baseline"][0]), "",
                  "Pre-registered checks (those a backtest can check):", ""]
        for name, (taken, m) in res.items():
            ok = wf.passes(m)
            lines.append(f"- **{name}**: " + ("**passes**" if all(v for _, v in ok) else "fails: "
                                                + ", ".join(k for k, v in ok if not v)))
        sel = wf.select_forward(by_week)
        if sel["avg"] is not None:
            lines += ["", f"Choosing each week the candidate that did best over the previous 4 weeks, then trading it "
                          f"that week: {sel['trades']} trades, avg {sel['avg']:+.2f}% a trade."]
        b_taken, b = res["baseline"]
        lines += ["", f"Baseline exits: {b.get('exits')}."]
        for book in ("wild", "quick"):
            t = [x["net"] for x in b_taken if x["book"] == book]
            if t:
                lines.append(f"Baseline's {book} trades (looked at after the fact, not pre-registered): {len(t)}, "
                             f"avg {statistics.mean(t):+.2f}% a trade.")
        lines.append("")
    REPORT_DEV.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


def holdout() -> None:
    """ONCE. The pre-registered quick-only candidate on the untouched month, against the pre-registered checks."""
    if HOLDOUT_OPENED.exists():
        raise SystemExit(f"the hold-out was already opened ({HOLDOUT_OPENED.read_text().strip()}): it can't be used twice")
    if DEV_BASELINE_MAX_DD is None:
        raise SystemExit("DEV_BASELINE_MAX_DD isn't set: the pre-registration's drawdown bar must be fixed first")
    git = lambda *a: subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    head, remote = git("rev-parse", "HEAD"), git("rev-parse", "origin/main")
    dirty = git("status", "--porcelain", "--", "nightshift/research", "tools/research/hist.py", "logs/research")
    if not head or head != remote or dirty:
        raise SystemExit("push the research checkpoint first: the code and the pre-registration that open the hold-out "
                         "must be committed and on GitHub before it's looked at")
    opened = time.strftime("%Y-%m-%d %H:%M:%S %Z")
    HOLDOUT_OPENED.write_text(json.dumps({"opened": opened, "commit": head}))
    data, acct = asyncio.run(prepare(HOLDOUT_START, HOLDOUT_END, QUICK_ONLY))
    grad_t = {m: g["t"] for m, (g, _, _) in data.items()}
    block = lambda t: int((t - HOLDOUT_START) // (7 * 86400))     # 7-day blocks from 26 Sep (the last one 3 days)
    res = {}
    for scenario in ("median", "p75"):
        sigs, _ = priced(data, scenario, QUICK_ONLY)
        for s in sigs:
            s["week"] = f"block {block(grad_t[s['token']])}"
        taken, days = wf.portfolio(sigs, QUICK_ONLY)
        res[scenario] = (taken, wf.metrics(taken, days))
    taken, m = res["median"]
    p75 = res["p75"][1]
    avg = lambda v: round(statistics.mean(v), 2) if v else None
    first = [t["net"] for t in taken if grad_t[t["token"]] < HOLDOUT_MID]
    second = [t["net"] for t in taken if grad_t[t["token"]] >= HOLDOUT_MID]
    blocks = defaultdict(list)
    for t in taken:
        blocks[t["week"]].append(t["net"])
    up_blocks = sum((avg(v) or -1) > 0 for v in blocks.values())
    checks = [
        ("at least 20 trades in distinct tokens", m.get("tokens", 0) >= 20, f"{m.get('tokens', 0)} tokens"),
        ("positive average at median and at p75 costs", (m.get("avg") or -1) > 0 and (p75.get("avg") or -1) > 0,
         f"{m.get('avg')}% / {p75.get('avg')}% a trade"),
        ("positive in both 15-day halves", (avg(first) or -1) > 0 and (avg(second) or -1) > 0,
         f"{avg(first)}% / {avg(second)}% a trade ({len(first)} / {len(second)} trades)"),
        ("positive in a majority of hold-out weeks", up_blocks > len(blocks) / 2, f"{up_blocks} of {len(blocks)} weeks"),
        ("positive after removing the best three", (m.get("avg_without_top3") or -1) > 0, f"{m.get('avg_without_top3')}%"),
        ("no token over a third of the profit", m.get("top_token_share") is not None and m["top_token_share"] <= 1 / 3,
         f"{m.get('top_token_share')}"),
        ("worst day no worse than -5%", m.get("worst_day_pct", -100) >= -5, f"{m.get('worst_day_pct')}%"),
        ("max drawdown no worse than the development baseline", m.get("max_dd_pct", 100) <= DEV_BASELINE_MAX_DD,
         f"{m.get('max_dd_pct')}% against {DEV_BASELINE_MAX_DD}%"),
    ]
    verdict = "PASSES" if all(ok for _, ok, _ in checks) else "REJECTED"
    lines = ["# The hold-out, opened once: quick-only", "",
             f"Opened {opened} at commit {head[:12]}, as pre-registered in "
             "logs/research/PREREGISTERED-2026-10-29-quick-only.md. Graduations "
             f"{clock.day(HOLDOUT_START)} through {clock.day(HOLDOUT_END - 1)} (America/New_York).", "",
             "**Accounting:**", "", *[f"- {k.strip()}: {v}" for k, v in acct.items()], "",
             f"## Verdict: {verdict}", "", "| check | result | value |", "|---|---|---|",
             *[f"| {name} | {'pass' if ok else 'FAIL'} | {val} |" for name, ok, val in checks], "",
             f"Median costs: {m.get('trades', 0)} trades, avg {m.get('avg')}% a trade, median {m.get('median')}%, "
             f"won {m.get('won')}%, P&L ${m.get('pnl_usd')} on $100, exits {m.get('exits')}.",
             f"p75 costs: {p75.get('trades', 0)} trades, avg {p75.get('avg')}% a trade, P&L ${p75.get('pnl_usd')} on $100.", "",
             "Per the pre-registration: failing any check rejects it, and the hold-out isn't searched for another subgroup. "
             "It has now been used and can't test anything else."]
    REPORT_HOLDOUT.write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "evaluate"
    if cmd == "universe":
        asyncio.run(build_universe(float(sys.argv[2]) if len(sys.argv) > 2 else 120))
    elif cmd == "fetch":
        asyncio.run(fetch(int(sys.argv[2]) if len(sys.argv) > 2 else PER_DAY))
    elif cmd == "evaluate":
        evaluate()
    elif cmd == "holdout":
        holdout()
