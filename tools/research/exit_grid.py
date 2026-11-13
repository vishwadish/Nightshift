import sys, statistics as st, collections, datetime as dt
sys.argv=['x']; exec(open('logs/research/exit_sim/exit_sim.py').read().split('# sanity:')[0])
PROFILE={'real_next','exp_regime','exp_confirm','exp_spike3','exp_rolling','exp_nolaunch'}
def rows_for(fam, stop, tl, subset=None, need=None, half=None):
    out=[]
    for idx,e in enumerate(E):
        if idx not in P or family_of(e)!=fam: continue
        if subset=='profile' and e['lane'] not in PROFILE: continue
        if half=='a' and e['t']>=half_cut: continue
        if half=='b' and e['t']<half_cut: continue
        pts=P[idx][0]
        if need and pts[-1][0]<need-1: continue
        out.append(sim(e,pts,fam,stop,tl))
    return out
def line(label, rows):
    if not rows: print(f"{label:40s} n=0"); return
    nets=[r[0] for r in rows]; n=len(nets)
    print(f"{label:40s} n={n:4d} avg {st.mean(nets):+6.2f}% med {st.median(nets):+6.2f}% win {100*sum(1 for x in nets if x>0)/n:3.0f}%  stop {100*sum(1 for r in rows if r[1]=='stop')/n:3.0f}%")

print("=== COMBINED GRID: quick (big pools) · entries with 24 h of data (n=268) and, right, all entries with data to the limit ===")
for stop in (10,15,30):
    for tl in (45,240,480,None):
        a=rows_for('quick',stop,tl,need=1440); b=rows_for('quick',stop,tl,need=(tl or 1440))
        na=[r[0] for r in a]; nb=[r[0] for r in b]
        print(f"quick stop {stop:2d} / limit {str(tl or 'none'):4s}: same-268 avg {st.mean(na):+6.2f}% med {st.median(na):+6.2f}% win {100*sum(1 for x in na if x>0)/len(na):3.0f}%  |  all-with-data n={len(nb):3d} avg {st.mean(nb):+6.2f}%")
print("\n   quick, by half (all entries with data to the limit):")
for stop,tl in ((30,45),(15,45),(15,240),(10,240),(15,None),(10,None)):
    a=rows_for('quick',stop,tl,need=(tl or 1440),half='a'); b=rows_for('quick',stop,tl,need=(tl or 1440),half='b')
    print(f"   stop {stop:2d} / limit {str(tl or 'none'):4s}: first half avg {st.mean([r[0] for r in a]):+6.2f}% (n={len(a)})   second half avg {st.mean([r[0] for r in b]):+6.2f}% (n={len(b)})")
print("\n   quick, only entries made by the real-money-profile lanes (real_next + exp_*):")
for stop,tl in ((30,45),(15,45),(15,240),(10,240),(15,None)):
    line(f"   stop {stop} / limit {tl or 'none'}", rows_for('quick',stop,tl,subset='profile',need=(tl or 1440)))

print("\n=== survivorship check: quick entries whose tape path was cut before 24 h ===")
cut=[]; full=[]
for idx,e in enumerate(E):
    if idx not in P or family_of(e)!='quick': continue
    pts,c=P[idx]
    (full if pts[-1][0]>=1439 else cut).append(sim(e,pts,'quick',30,None))
print(f"  cut before 24 h: n={len(cut)} avg net at the cut {st.mean([r[0] for r in cut]):+.2f}% (median {st.median([r[0] for r in cut]):+.2f}%, stopped {100*sum(1 for r in cut if r[1]=='stop')/len(cut):.0f}%)   |  full 24 h: n={len(full)} avg {st.mean([r[0] for r in full]):+.2f}%")
print("  hold time if the 45-min limit is lifted (quick, stop 15, limit 240): median minutes held =", end=' ')
hold=[]
for idx,e in enumerate(E):
    if idx not in P or family_of(e)!='quick': continue
    pts=P[idx][0]; e0=e['price']; done=None
    for m,p in pts:
        ch=(p/e0-1)*100
        if ch<=-15 or ch>=15 or m>=240: done=m; break
    hold.append(done if done is not None else pts[-1][0])
print(f"{st.median(hold):.0f}, mean {st.mean(hold):.0f}")

print("\n=== COMBINED GRID: wild (small pools) ===")
for stop in (20,30):
    for tl in (45,120,240,None):
        a=rows_for('wild',stop,tl,need=1440); b=rows_for('wild',stop,tl,need=(tl or 1440))
        na=[r[0] for r in a]; nb=[r[0] for r in b]
        print(f"wild stop {stop:2d} / limit {str(tl or 'none'):4s}: same-438 avg {st.mean(na):+6.2f}% med {st.median(na):+6.2f}%  |  all-with-data n={len(nb):4d} avg {st.mean(nb):+6.2f}% med {st.median(nb):+6.2f}% win {100*sum(1 for x in nb if x>0)/len(nb):3.0f}%")
print("\n   wild, by half:")
for stop,tl in ((30,240),(20,240),(20,45),(30,45),(20,120)):
    a=rows_for('wild',stop,tl,need=tl,half='a'); b=rows_for('wild',stop,tl,need=tl,half='b')
    print(f"   stop {stop:2d} / limit {tl:3d}: first half avg {st.mean([r[0] for r in a]):+6.2f}% (n={len(a)})   second half avg {st.mean([r[0] for r in b]):+6.2f}% (n={len(b)})")
print("\n   wild, only the real-money-profile lanes' entries:")
for stop,tl in ((30,240),(20,240),(20,45),(30,45)):
    line(f"   stop {stop} / limit {tl}", rows_for('wild',stop,tl,subset='profile',need=tl))

print("\n=== per-lane load: closed trades since 28 Oct (each costs ~3 Jupiter quotes in dry-run) ===")
cnt=collections.Counter(e['lane'] for e in entries)
for k,v in cnt.most_common(): print(f"  {k:16s} {v:4d}")
