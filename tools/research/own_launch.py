"""What became of the launches the tapes saw, from the side of the person who launched them.

  .venv/bin/python tools/research/own_launch.py cohort     # tapes -> logs/research/own_launch/cohort.json
  .venv/bin/python tools/research/own_launch.py now        # DexScreener today -> logs/research/own_launch/now.json
  .venv/bin/python tools/research/own_launch.py report     # what became of them, by age
  .venv/bin/python tools/research/own_launch.py fees       # pool volume -> what the creator fee would have paid
  .venv/bin/python tools/research/own_launch.py patterns   # winners against the rest, first 10 minutes
  .venv/bin/python tools/research/own_launch.py launchread # Helius: how winners were launched (needs credits)

cohort: every token a 15-second tape first saw within 10 minutes of its pool going live (age <= 10), with its path
kept at one sample a minute: price, liquidity, 5-minute volume, buys and sells. PumpPortal puts every pump.fun
graduation on the watch list as it happens, so from 29 Oct this is close to every graduation while the bot was up.
A token leaves the tape when discovery stops listing it and newer ones push it out (240 slots), so the tape has the
first hours; `now` asks DexScreener what each one is worth today.
"""
import glob
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "logs/research/own_launch"
YOUNG_MIN = 10.0


def scan(path):
    """One tape -> {mint: {"sym", "org", "rows": [[t, p, liq, v5, v1h, b, s, age], ...]}} for tokens first seen young."""
    keep, skip, last = {}, set(), {}
    for line in open(path):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        m = r.get("mint")
        if not m or m in skip:
            continue
        t, age = r.get("t"), r.get("age")
        if t is None or age is None:
            continue
        k = keep.get(m)
        if k is None:
            if age > YOUNG_MIN:
                skip.add(m)
                continue
            k = keep[m] = {"sym": r.get("sym"), "org": r.get("org"), "rows": []}
            last[m] = 0.0
        row = [round(t, 1), r.get("p") or 0.0, r.get("liq") or 0, r.get("v5") or 0, r.get("v1h") or 0, r.get("b") or 0,
               r.get("s") or 0, round(age, 1)]
        if t - last[m] >= 60:
            k["rows"].append(row)
            last[m] = t
        else:                                           # inside the minute: keep the minute's high so a peak isn't lost
            prev = k["rows"][-1]
            if row[1] > prev[1]:
                prev[1], prev[2] = row[1], row[2]
    return keep


def cohort():
    files = sorted(glob.glob(str(ROOT / "logs/dryrun/tape-2026*.jsonl")))
    merged = {}
    with ProcessPoolExecutor(6) as ex:
        for path, part in zip(files, ex.map(scan, files)):
            for m, k in part.items():
                if m in merged:
                    merged[m]["rows"].extend(k["rows"])
                else:
                    merged[m] = k
            print(Path(path).name, len(part), "young", file=sys.stderr)
    # a token seen young in one tape may appear older in the next tape; pick those rows up too
    for k in merged.values():
        k["rows"].sort()
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "cohort.json").write_text(json.dumps(merged))
    print(len(merged), "tokens ->", OUT / "cohort.json")


def now():
    """DexScreener's token endpoint, 30 mints a call (free, 300 calls a minute)."""
    import urllib.request
    c = json.loads((OUT / "cohort.json").read_text())
    f = OUT / "now.json"
    got = json.loads(f.read_text()) if f.exists() else {"t": time.time(), "pairs": {}, "asked": []}
    asked = set(got["asked"])
    todo = [m for m in c if m not in asked]
    for i in range(0, len(todo), 30):
        chunk = todo[i:i + 30]
        url = "https://api.dexscreener.com/tokens/v1/solana/" + ",".join(chunk)
        for attempt in range(5):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "research-script", "Accept": "application/json"})
                rows = json.loads(urllib.request.urlopen(req, timeout=20).read())
                break
            except Exception as e:                      # noqa: BLE001
                print("retry", attempt, e, file=sys.stderr)
                time.sleep(5 * (attempt + 1))
        else:
            continue
        for p in rows or []:
            m = (p.get("baseToken") or {}).get("address")
            if m not in c:
                continue
            got["pairs"].setdefault(m, []).append({
                "pair": p.get("pairAddress"), "dex": p.get("dexId"), "created": (p.get("pairCreatedAt") or 0) / 1000,
                "price": float(p.get("priceUsd") or 0), "liq": (p.get("liquidity") or {}).get("usd") or 0,
                "mcap": p.get("marketCap") or p.get("fdv") or 0, "vol": p.get("volume") or {},
                "txns24": sum(((p.get("txns") or {}).get("h24") or {}).values()),
                "name": (p.get("baseToken") or {}).get("name"),
                "socials": len(((p.get("info") or {}).get("socials")) or []),
                "sites": len(((p.get("info") or {}).get("websites")) or []),
                "paid": bool((p.get("info") or {}).get("imageUrl")), "boosts": (p.get("boosts") or {}).get("active") or 0})
        got["asked"].extend(chunk)
        if (i // 30) % 20 == 0:
            f.write_text(json.dumps(got))
            print(i + len(chunk), "/", len(todo), file=sys.stderr)
        time.sleep(0.25)
    got["t"] = time.time()
    f.write_text(json.dumps(got))
    print(len(got["pairs"]), "of", len(c), "still have a pair on DexScreener")




# ---- report ----------------------------------------------------------------------------------------------------------
SOL_USD = 74.72                      # DexScreener SOL/USDC, 17 Nov 2026
GRAD_SOL = 411                       # a pump.fun coin's market cap, in SOL, when its curve sells out


def load():
    c = json.loads((OUT / "cohort.json").read_text())
    n = json.loads((OUT / "now.json").read_text())
    asked = set(n["asked"])
    out = []
    for m, k in c.items():
        if m not in asked:
            continue
        f = k["rows"][0]
        if f[1] <= 0:
            continue
        created = f[0] - f[7] * 60
        pairs = n["pairs"].get(m) or []
        # the pool the tape saw being born, else the deepest one
        own = min(pairs, key=lambda p: abs(p["created"] - created)) if pairs else None
        if own and abs(own["created"] - created) > 900:
            own = None
        best = max(pairs, key=lambda p: p["liq"] or 0) if pairs else None
        out.append({
            "mint": m, "sym": k["sym"], "pump": m.endswith("pump"), "t": f[0], "created": created,
            "age_d": (n["t"] - created) / 86400, "p0": f[1], "liq0": f[2], "v5_0": f[3], "b0": f[5], "s0": f[6],
            "org": k.get("org"), "rows": k["rows"], "pairs": pairs, "own": own, "best": best,
            "mcap0": f[1] * 1e9,
            "px": (best["price"] / f[1]) if best and best["price"] else 0.0,
            "mcap": (best["mcap"] if best else 0) or 0, "liq": (best["liq"] if best else 0) or 0,
            "vol24": sum((p["vol"] or {}).get("h24") or 0 for p in pairs),
            "dex0": own["dex"] if own else None})
    return out, n["t"]


def pct(xs, cond):
    xs = list(xs)
    return f"{sum(1 for x in xs if cond(x)) / len(xs) * 100:5.1f}%" if xs else "    –"


def med(xs):
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0


def outcome_table(rows, title):
    print(f"\n{title}")
    print(f"{'age today':<12}{'coins':>7}{'still listed':>14}{'traded $1k+ /24h':>18}{'liq $10k+':>11}{'above launch px':>17}"
          f"{'mcap $100k+':>13}{'mcap $1M+':>11}{'median px vs launch':>21}")
    for lo, hi in ((0, 1), (1, 3), (3, 7), (7, 14), (14, 30), (0, 30)):
        g = [r for r in rows if lo <= r["age_d"] < hi]
        if not g:
            continue
        label = "all" if (lo, hi) == (0, 30) else f"{lo}-{hi} days"
        print(f"{label:<12}{len(g):>7}{pct(g, lambda r: r['pairs']):>14}{pct(g, lambda r: r['vol24'] >= 1000):>18}"
              f"{pct(g, lambda r: r['liq'] >= 10000):>11}{pct(g, lambda r: r['px'] >= 1):>17}"
              f"{pct(g, lambda r: r['mcap'] >= 100000 and r['liq'] >= 10000):>13}"
              f"{pct(g, lambda r: r['mcap'] >= 1e6 and r['liq'] >= 20000):>11}{(med([r['px'] for r in g]) - 1) * 100:>20.0f}%")


def report():
    rows, t_now = load()
    print(f"{len(rows)} tokens first taped within 10 minutes of their pool going live, 28 Oct - 17 Nov; today = "
          f"{time.strftime('%d %b %H:%M UTC', time.gmtime(t_now))}")
    # a pump.fun graduation: pump-suffix mint, a real pool at first sight, and priced like a fresh graduation
    grads = [r for r in rows if r["pump"] and r["liq0"] >= 5000 and r["mcap0"] < 400_000]
    other = [r for r in rows if not r["pump"] and r["liq0"] >= 5000 and r["mcap0"] < 400_000]
    dust = [r for r in rows if r["liq0"] < 5000]
    print(f"pump.fun graduations {len(grads)} · other launches with a real pool {len(other)} · pools born with under $5k "
          f"{len(dust)} · big-cap tokens getting one more pool {len(rows) - len(grads) - len(other) - len(dust)}")
    outcome_table(grads, "pump.fun graduations (the ~1-2% of pump.fun coins that sold out their curve)")
    outcome_table(other, "other launches with $5k+ in the pool at first sight (Meteora, LaunchLab, Bags, Moonshot...)")
    outcome_table(dust, "pools born with under $5k")
    return rows, grads, other


# ---- how the winners and a random sample of the rest were launched (Helius, ~10 credits a token) -------------------
def is_winner(r):
    """Alive today and worth more than at graduation: still a real market above its launch price."""
    return r["liq"] >= 10000 and r["vol24"] >= 1000 and (r["px"] >= 1 or r["mcap"] >= 100000)


def launchread():
    import asyncio
    import hashlib
    sys.path.insert(0, str(ROOT))
    from nightshift.chain.rpc import Rpc, rpc_url
    from nightshift.feeds import launch
    rows, _ = load()
    grads = [r for r in rows if r["pump"] and r["liq0"] >= 5000 and r["mcap0"] < 400_000 and r["age_d"] >= 1]
    win = [r for r in grads if is_winner(r)]
    # a fixed 1-in-30 of the rest, chosen by the mint itself so the sample doesn't move as the cohort grows
    rest = [r for r in grads if not is_winner(r) and int(hashlib.sha1(r["mint"].encode()).hexdigest(), 16) % 30 == 0]
    f = OUT / "launch_reads.json"
    got = json.loads(f.read_text()) if f.exists() else {}
    todo = [r for r in win + rest if r["mint"] not in got]
    print(len(win), "winners,", len(rest), "of the rest;", len(todo), "to read", file=sys.stderr)

    async def go():
        rpc = Rpc(rpc_url(""))
        for i, r in enumerate(todo):
            try:
                txs = await launch.first_trades(rpc, r["mint"])
                L = launch.parse_launch(txs, r["mint"])
                t0 = next((t.get("blockTime") for t in txs if t.get("blockTime")), None)
                got[r["mint"]] = {"minted": t0, "n": len(txs), "launch": L and {k: L[k] for k in (
                    "dev_bought_pct", "bundle_bought_pct", "sniper_bought_pct", "early_buys", "complete")}}
            except Exception as e:                       # noqa: BLE001
                got[r["mint"]] = {"err": str(e)[:200]}
            if i % 20 == 0:
                f.write_text(json.dumps(got))
                print(i, "/", len(todo), file=sys.stderr)
        f.write_text(json.dumps(got))
    asyncio.run(go())
    print(len(got), "launch readings ->", f)


def fees():
    """What the pool volume would have paid the creator, and who the winners are."""
    import collections
    import contextlib
    import io
    import statistics as st
    with contextlib.redirect_stdout(io.StringIO()):
        rows, grads, other = report()
    SOL=SOL_USD
    def q(xs,ps=(10,25,50,75,90,95,99)):
        xs=sorted(xs); return [round(xs[min(len(xs)-1,int(len(xs)*p/100))]) for p in ps]
    print("== pool volume in the last 24h, pump.fun graduations, by age (delisted = 0)")
    buckets=[(0,.25),(.25,.5),(.5,.75),(.75,1),(1,2),(2,3),(3,5),(5,7),(7,10),(10,14),(14,21)]
    daily={}
    for lo,hi in buckets:
        g=[r for r in grads if lo<=r['age_d']<hi]
        if not g: continue
        v=[r['vol24'] for r in g]
        daily[(lo,hi)]=(st.mean(v),len(g))
        print(f"age {lo:>5}-{hi:<5}d n={len(g):>5} mean ${st.mean(v):>10,.0f}  p10/25/50/75/90/95/99 {q(v)}  share of total from top 1%: {sum(sorted(v)[-max(1,len(v)//100):])/max(sum(v),1):.0%}")
    # lifetime volume estimate: first day (coins 18-24h old: vol24 ~ whole life), then each later day's average
    g1=[r for r in grads if .75<=r['age_d']<1]
    day1=[r['vol24'] for r in g1]
    later=0
    for (lo,hi),(m,n) in daily.items():
        if lo>=1: later+=m*(hi-lo)
    print(f"\nfirst ~day pool volume (coins 18-24h old, n={len(day1)}): mean ${st.mean(day1):,.0f} median ${st.median(day1):,.0f}")
    print(f"days 2-21 add on average ${later:,.0f} per graduated coin (mean; delisted counted as 0)")
    print("\n== creator fee on that volume")
    for name,rate in (("0.30% (mcap under 420 SOL = under its graduation price, where 95%+ of them sit)",0.003),("0.95% (best tier, mcap 420-1,470 SOL = $31k-$110k)",0.0095)):
        f=[v*rate for v in day1]
        print(f"  at {name}: first-day median ${st.median(f):,.0f} · mean ${st.mean(f):,.0f} · p75 ${q(f,(75,))[0]:,} · p90 ${q(f,(90,))[0]:,} · p99 ${q(f,(99,))[0]:,};  later days add mean ${later*rate:,.0f}")
    # all 0-1 day coins too
    d0=[r['vol24'] for r in grads if r['age_d']<1]
    print(f"\nall coins under a day old (n={len(d0)}): vol so far median ${st.median(d0):,.0f} mean ${st.mean(d0):,.0f}  {q(d0)}")
    # who is a winner
    win=[r for r in grads if r['age_d']>=1 and is_winner(r)]
    base=[r for r in grads if r['age_d']>=1]
    print(f"\n== winners (1+ day old, still $10k+ liquidity, $1k+ traded today, and above launch price or $100k+ mcap): {len(win)} of {len(base)} = {len(win)/len(base):.2%}")
    for r in sorted(win,key=lambda r:-r['mcap'])[:45]:
        b=r['best']
        print(f"  {r['sym'][:14]:<15} {b.get('name','')[:26]:<27} age {r['age_d']:>4.1f}d  mcap0 ${r['mcap0']/1000:>6.0f}k -> ${r['mcap']/1000:>9,.0f}k  x{r['px']:>6.1f}  liq ${r['liq']/1000:>6.0f}k  vol24 ${r['vol24']/1000:>8,.0f}k  socials {b['socials']} sites {b['sites']} profile {'Y' if b['paid'] else 'n'} boosts {b['boosts']}")


def patterns():
    """Winners against the rest, on what the tape saw in each coin's first 10 minutes."""
    import collections
    import contextlib
    import io
    import statistics as st
    with contextlib.redirect_stdout(io.StringIO()):
        rows, grads, other = report()
    base=[r for r in grads if r['age_d']>=1]
    win=[r for r in base if is_winner(r)]
    lose=[r for r in base if not is_winner(r)]
    print(len(win),'winners',len(lose),'rest')
    def q(xs,ps=(25,50,75)):
        xs=sorted(x for x in xs if x is not None)
        return [round(xs[min(len(xs)-1,int(len(xs)*p/100))],2) for p in ps] if xs else None
    def feat(r):
        rows_=r['rows']; t0=r['created']; p0=r['p0']
        f5=[x for x in rows_ if x[0]-t0<=5*60+30] or rows_[:1]
        f10=[x for x in rows_ if x[0]-t0<=10*60+30] or rows_[:1]
        last5=f5[-1]; 
        d={}
        d['first-sight mcap $k']=r['mcap0']/1000
        d['first-sight pool $k']=r['liq0']/1000
        d['first-sight 5m volume $k']=r['v5_0']/1000
        d['first-sight buys']=r['b0']; d['first-sight sells']=r['s0']
        d['buy share %']=100*r['b0']/max(1,r['b0']+r['s0'])
        d['px at ~5 min vs first']=last5[1]/p0
        d['max v5 in first 10 min $k']=max(x[3] for x in f10)/1000
        d['max 5m trades in first 10 min']=max(x[5]+x[6] for x in f10)
        d['min px in first 10 min vs first']=min(x[1] for x in f10)/p0
        d['minutes on tape']=(rows_[-1][0]-rows_[0][0])/60
        return d
    W=[feat(r) for r in win]; L=[feat(r) for r in lose]
    print(f"\n{'feature':<36}{'winners p25/50/75':>28}{'rest p25/50/75':>28}")
    for k in W[0]:
        print(f"{k:<36}{str(q([d[k] for d in W])):>28}{str(q([d[k] for d in L])):>28}")
    # simple thresholds: how well would a rule have picked winners?
    def lift(name,cond):
        a=[r for r in base if cond(r)]
        w=sum(1 for r in a if is_winner(r))
        print(f"  {name:<52} coins {len(a):>5}  winners {w:>3}  = {w/max(1,len(a)):.1%}  (base {len(win)/len(base):.1%}; catches {w/len(win):.0%} of winners)")
    F={r['mint']:feat(r) for r in base}
    print("\nrules a deployer or buyer could apply in the first 10 minutes:")
    lift("still above first price at ~5 min",lambda r:F[r['mint']]['px at ~5 min vs first']>=1)
    lift("up 50%+ at ~5 min",lambda r:F[r['mint']]['px at ~5 min vs first']>=1.5)
    lift("never fell 30% below first px in 10 min",lambda r:F[r['mint']]['min px in first 10 min vs first']>=0.7)
    lift("5m volume ever $50k+ in first 10 min",lambda r:F[r['mint']]['max v5 in first 10 min $k']>=50)
    lift("500+ trades in a 5m window, first 10 min",lambda r:F[r['mint']]['max 5m trades in first 10 min']>=500)
    lift("stayed on our tape 60+ min (kept being re-listed)",lambda r:F[r['mint']]['minutes on tape']>=60)
    # hour of day (New York = UTC-5)
    print("\nlaunch hour, New York time: coins / winners")
    by=collections.Counter(); bw=collections.Counter()
    for r in base:
        h=int(((r['created']-5*3600)%86400)//3600)//4*4
        by[h]+=1; bw[h]+=is_winner(r)
    for h in sorted(by): print(f"  {h:02d}-{h+4:02d}h  {by[h]:>5}  {bw[h]:>3}  {bw[h]/by[h]:.1%}")
    bd=collections.Counter(); bdw=collections.Counter()
    for r in base:
        d=time.strftime('%a',time.gmtime(r['created']-5*3600)); bd[d]+=1; bdw[d]+=is_winner(r)
    print("  by weekday:",{d:f"{bdw[d]}/{bd[d]}={bdw[d]/bd[d]:.1%}" for d in ['Mon','Tue','Wed','Thu','Fri','Sat','Sun']})
    # profiles
    listed=[r for r in base if r['pairs']]
    def prof(g):
        n=len(g)
        return f"n={n} profile {sum(1 for r in g if r['best']['paid'])/n:.0%} · social link {sum(1 for r in g if r['best']['socials']>0)/n:.0%} · website {sum(1 for r in g if r['best']['sites']>0)/n:.0%} · boosts on now {sum(1 for r in g if r['best']['boosts']>0)/n:.0%}"
    print("\nDexScreener profile today — winners:",prof(win))
    print("                          still listed, not winners:",prof([r for r in listed if not is_winner(r)]))
    # copycats: same ticker among everything the tapes saw young
    allsym=collections.Counter(k['sym'].upper() for k in [r for r in rows])
    gsym=collections.Counter(r['sym'].upper() for r in grads)
    ws=sorted({r['sym'].upper() for r in win},key=lambda s:-allsym[s])
    print("\nsame ticker launched how many times in 3 weeks (all pools seen young / pump graduations):")
    print("  "+" · ".join(f"{s} {allsym[s]}/{gsym[s]}" for s in ws[:30]))
    print("  winners' tickers with 2+ launches:",sum(1 for s in ws if allsym[s]>1),"of",len(ws),"; median copies",st.median([allsym[s] for s in ws]))
    print("  most-launched tickers overall:",allsym.most_common(25))
    # peak timing for winners: when did the tape see the low and how long before 2x
    print("\nwinners: how they started (tape)")
    dip=[F[r['mint']]['min px in first 10 min vs first'] for r in win]
    print("  lowest price in first 10 min vs first sight p25/50/75:",q(dip))
    print("  share of winners that were below first-sight price at ~5 min:",f"{sum(1 for r in win if F[r['mint']]['px at ~5 min vs first']<1)/len(win):.0%}")


if __name__ == "__main__":
    {"cohort": cohort, "now": now, "report": report, "launchread": launchread, "fees": fees, "patterns": patterns}[sys.argv[1]]()
