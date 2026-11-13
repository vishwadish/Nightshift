import json, bisect, collections, statistics as st, datetime as dt, sys
S='logs/research/exit_sim'
entries=json.load(open(f'{S}/entries.json'))
# dedupe: one entry per (mint, 5-min bucket); keep first by time
seen={}
for e in sorted(entries, key=lambda e:e['t']):
    k=(e['mint'], int(e['t']//300))
    if k not in seen: seen[k]=e
E=list(seen.values())
# tape rows
T=collections.defaultdict(list)
for line in open(f'{S}/all_tape.jsonl'):
    try: r=json.loads(line)
    except: continue
    if 'p' not in r or not r.get('p'): continue
    T[r['mint']].append((r['t'], r['p'], r.get('liq') or 0.0))
for m in T: T[m].sort()
TT={m:[x[0] for x in v] for m,v in T.items()}
print('entries', len(E), 'mints with tape', len(T), file=sys.stderr)

def cost_pct(liq):
    if liq is None: return 2.0
    if liq<30000: return 3.0
    if liq<133000: return 2.23
    if liq<1e6: return 0.67
    return 0.21

def path(e, horizon_min):
    """price path after entry, cut at a >15-min gap; returns list of (dt_min, price) and whether it was cut"""
    rows=T.get(e['mint']); 
    if not rows: return None, True
    ts=TT[e['mint']]; i=bisect.bisect_left(ts, e['t'])
    if i>=len(ts) or ts[i]-e['t']>120: return None, True   # no tape row within 2 min after entry
    out=[]; last=e['t']; cut=False
    for j in range(i, len(rows)):
        t,p,l=rows[j]
        if t-last>900: cut=True; break
        if t-e['t']>horizon_min*60: break
        out.append(((t-e['t'])/60.0, p)); last=t
    else:
        cut = (horizon_min*60 - (last-e['t']) > 900)   # tape ended before the horizon
    return out, cut

def sim(e, pts, family, stop, tlimit, tp=15.0, ladder=((50,1/3),(95,0.5)), trail=30.0, trail_after=50.0):
    """returns net % on the whole position after costs, exit reason"""
    e0=e['price']; c=cost_pct(e['liq'])
    if family=='quick':
        for m,p in pts:
            ch=(p/e0-1)*100
            if stop and ch<=-stop: return -stop-c, 'stop'
            if ch>=tp: return tp-c, 'target'
            if tlimit and m>=tlimit: return ch-c, 'time'
        return (pts[-1][1]/e0-1)*100-c, 'end'
    # wild: ladder + breakeven + trail
    rem=1.0; realized=0.0; step=0; high=e0; be=False
    for m,p in pts:
        ch=(p/e0-1)*100; high=max(high,p)
        # stop / breakeven / trail
        if step==0:
            if stop and ch<=-stop: return realized + rem*(-stop) - c, 'stop'
        else:
            trail_level=high*(1-trail/100)
            if p<=max(e0, trail_level):
                lvl=max(0.0,(max(e0,trail_level)/e0-1)*100)
                return realized + rem*lvl - c, ('trail' if trail_level>e0 else 'breakeven')
        while step<len(ladder) and ch>=ladder[step][0]:
            frac=ladder[step][1]*rem; realized+=frac*ladder[step][0]; rem-=frac; step+=1
            if rem<1e-9: return realized-c, 'ladder'
        if tlimit and m>=tlimit: return realized + rem*ch - c, 'time'
    return realized + rem*((pts[-1][1]/e0-1)*100) - c, 'end'

def family_of(e):
    if e['playbook'] in ('wild','quick'): return e['playbook']
    return 'wild' if (e['liq'] or 0)<=133000 else 'quick'

half_cut=dt.datetime(2026,11,5).timestamp()
def report(rows, label):
    if not rows: print(f"{label:34s} n=0"); return
    nets=[r[0] for r in rows]; reasons=collections.Counter(r[1] for r in rows)
    n=len(nets); w=sum(1 for x in nets if x>0)
    print(f"{label:34s} n={n:4d} avg {st.mean(nets):+6.2f}% med {st.median(nets):+6.2f}% win {100*w/n:3.0f}%  $/100 trades at $10: {sum(nets)/n*10:+7.1f}  stop {100*reasons['stop']/n:3.0f}% time {100*reasons['time']/n:3.0f}% tgt/ladder {100*(reasons['target']+reasons['ladder'])/n:3.0f}% trail/be {100*(reasons['trail']+reasons['breakeven'])/n:3.0f}%")

# precompute paths at 24h horizon
P={}; cut24=0; nodata=0
for idx,e in enumerate(E):
    pts,cut=path(e, 24*60)
    if not pts: nodata+=1; continue
    P[idx]=(pts,cut)
    if cut: cut24+=1
print(f"entries with a tape path: {len(P)} of {len(E)}; without: {nodata}; path cut before 24 h (token dropped from the feed or tape ended): {cut24}", file=sys.stderr)
def coverage(minutes):
    return sum(1 for idx,(pts,cut) in P.items() if pts[-1][0]>=minutes-1)
print("coverage: entries whose path reaches", {m: coverage(m) for m in (45,240,480,1440)})

# sanity: replicate the lanes' own result (wild stop30/240m, quick stop30/tp15/45m)
print("\n=== sanity: the rules as they run (stop 30) vs what the lanes logged for the same entries ===")
for fam in ('wild','quick'):
    rows=[]; logged=[]
    for idx,e in enumerate(E):
        if idx not in P or family_of(e)!=fam: continue
        pts,_=P[idx]
        if fam=='wild': rows.append(sim(e,pts,'wild',30,240))
        else: rows.append(sim(e,pts,'quick',30,45))
        if e['pnl_pct'] is not None and e['playbook']==fam: logged.append(e['pnl_pct'])
    report(rows, f"sim {fam}")
    if logged: print(f"{'logged '+fam+' (playbook lanes)':34s} n={len(logged):4d} avg {st.mean(logged):+6.2f}% med {st.median(logged):+6.2f}%")

print("\n=== Q1: STOP LADDER (time limits as now: wild 240 m, quick 45 m) ===")
for fam in ('wild','quick'):
    tl=240 if fam=='wild' else 45
    print(f"-- {fam} pools ({'<= $133k' if fam=='wild' else '> $133k'})")
    for stop in (10,15,20,25,30,40,50,None):
        rows=[sim(e,P[idx][0],fam,stop,tl) for idx,e in enumerate(E) if idx in P and family_of(e)==fam]
        report(rows, f"stop {stop if stop else 'none'}%")
    print("   by half (before / from 5 Nov):")
    for stop in (10,15,20,30):
        a=[sim(e,P[idx][0],fam,stop,tl) for idx,e in enumerate(E) if idx in P and family_of(e)==fam and e['t']<half_cut]
        b=[sim(e,P[idx][0],fam,stop,tl) for idx,e in enumerate(E) if idx in P and family_of(e)==fam and e['t']>=half_cut]
        print(f"   stop {stop:2d}%: first half avg {st.mean([r[0] for r in a]):+6.2f}% (n={len(a)})  second half avg {st.mean([r[0] for r in b]):+6.2f}% (n={len(b)})")

print("\n=== Q1b: do the winners dip first? deepest dip before reaching the target, for trades that reached it (no stop) ===")
for fam,target,tl in (('wild',50,240),('quick',15,45)):
    dips=[]; 
    for idx,e in enumerate(E):
        if idx not in P or family_of(e)!=fam: continue
        pts=P[idx][0]; e0=e['price']; low=0.0; hit=None
        for m,p in pts:
            if m>tl: break
            ch=(p/e0-1)*100
            if ch>=target: hit=m; break
            low=min(low,ch)
        if hit is not None: dips.append(-low)
    n=len(dips)
    if n:
        print(f"{fam}: {n} trades reached +{target}% within {tl} min. Deepest dip before that: median {st.median(dips):.1f}%, p75 {sorted(dips)[int(0.75*n)]:.1f}%, p90 {sorted(dips)[int(0.9*n)]:.1f}%")
        for s in (10,15,20,25,30):
            print(f"   a {s}% stop would have killed {100*sum(1 for d in dips if d>=s)/n:4.0f}% of these winners before they paid")
    else: print(fam, 'no winners')

print("\n=== Q2: TIME LIMIT LADDER (stop 30 as now) ===")
for fam in ('wild','quick'):
    print(f"-- {fam}")
    for tl in ((45,120,240,480,1440,None) if fam=='wild' else (45,90,240,480,1440,None)):
        rows=[sim(e,P[idx][0],fam,30,tl) for idx,e in enumerate(E) if idx in P and family_of(e)==fam and P[idx][0][-1][0]>= (min(tl,1440) if tl else 1440)-1]
        report(rows, f"time limit {tl if tl else 'none (to 24 h / data end)'} (only entries with data that far)")
    # same entries compared fairly: restrict to entries with >= 24h of data for every limit
    print("   same entries, all with 24 h of data:")
    for tl in ((45,240,480,1440) if fam=='wild' else (45,240,1440)):
        rows=[sim(e,P[idx][0],fam,30,tl) for idx,e in enumerate(E) if idx in P and family_of(e)==fam and P[idx][0][-1][0]>=1439]
        report(rows, f"   limit {tl}")

print("\n=== Q2b: what the price did after the 240-min exit (wild entries that timed out at 240 m, no stop/ladder hit) ===")
later=collections.defaultdict(list)
for idx,e in enumerate(E):
    if idx not in P or family_of(e)!='wild': continue
    pts,_=P[idx]; net,why=sim(e,pts,'wild',30,240)
    if why!='time': continue
    e0=e['price']; p240=None
    for m,p in pts:
        if m>=240: p240=p; break
    if not p240: continue
    for h in (8,12,24):
        q=[p for m,p in pts if m<=h*60]
        if pts[-1][0]>=h*60-1: later[h].append((q[-1]/p240-1)*100)
for h in (8,12,24):
    v=later[h]
    if v: print(f"  {len(v)} timed-out wild trades with data to {h} h: from the 240-min price, median {st.median(v):+.1f}%, mean {st.mean(v):+.1f}%, up {100*sum(1 for x in v if x>0)/len(v):.0f}%, down >50%: {100*sum(1 for x in v if x<-50)/len(v):.0f}%")
