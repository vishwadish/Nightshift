"""How soon after a token's pool goes live does each source list it: Jupiter, DexScreener or GeckoTerminal (CoinGecko)?

  .venv/bin/python tools/research/listing_speed.py [minutes]     # -> logs/research/listing_speed.md / .json

Live, from now: every new token Jupiter's /tokens/v2/recent or GeckoTerminal's new_pools shows is then polled on
  Jupiter       GET /tokens/v2/search?query={mints}        every 10 s until it answers
  DexScreener   GET /tokens/v1/solana/{30 mints}           every 10 s until it has a pair
  GeckoTerminal GET /networks/solana/new_pools              every 15 s (when the pool first shows there)
for up to 15 minutes. Lag = first time a source had it - the pool's on-chain creation time (the earliest any source
reports). Pump.fun launches (bonding curve) and graduations (PumpSwap pool, LP burned) are counted separately.
At the end, CoinGecko's main coin pages are checked for tokens from yesterday's tapes that grew past $50k.
"""
import asyncio
import datetime
import glob
import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nightshift.chain.jupiter import find_api_key  # noqa: E402
from nightshift.feeds.http import RateLimitedClient  # noqa: E402

MINUTES = float(sys.argv[1]) if len(sys.argv) > 1 else 40
TRACK_S = 900
OUT = ROOT / "logs/research/listing_speed"
CURVES = {"pump-fun", "raydium-launchlab", "meteora-dbc"}            # GeckoTerminal ids of launchpad bonding curves
DS_CURVES = {"pumpfun", "launchlab", "meteoradbc", "dynamic-bc"}     # DexScreener's


def iso(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else None


async def main():
    key, _ = find_api_key()
    jup = RateLimitedClient(20, headers={"x-api-key": key})
    gt, ds, cg = RateLimitedClient(8), RateLimitedClient(90), RateLimitedClient(4)
    tok: dict[str, dict] = {}       # mint -> {created: {src: t}, seen: {src: t}, kind, dex}

    def note(m, src, created=None, kind=None, dex=None):
        d = tok.setdefault(m, {"created": {}, "seen": {}, "kind": None, "dex": {}, "t0": time.time()})
        d["seen"].setdefault(src, time.time())
        if created:
            d["created"][src] = created
        if kind and not d["kind"]:
            d["kind"] = kind
        if dex:
            d["dex"][src] = dex

    async def jup_recent():
        while True:
            try:
                for r in await jup.get_json(f"{'https://api.jup.ag/tokens/v2'}/recent", retries=0) or []:
                    note(r["id"], "jupiter", iso((r.get("firstPool") or {}).get("createdAt")), "launch",
                         r.get("launchpad") or "")
            except Exception as e:
                print("jup recent:", str(e)[:100], flush=True)
            await asyncio.sleep(6)

    async def gt_new():
        while True:
            try:
                doc = await gt.get_json("https://api.geckoterminal.com/api/v2/networks/solana/new_pools?page=1", retries=0)
                for p in (doc or {}).get("data", []):
                    m = p["relationships"]["base_token"]["data"]["id"].split("_", 1)[1]
                    dex = p["relationships"]["dex"]["data"]["id"]
                    key, kind = (m, "launch") if dex in CURVES else (m + ":grad", "graduation")
                    if key not in tok:
                        tok[key] = {"created": {}, "seen": {}, "kind": kind, "dex": {}, "t0": time.time(), "mint": m}
                    note(key, "gecko", iso(p["attributes"].get("pool_created_at")), kind, dex)
            except Exception as e:
                print("gt:", str(e)[:100], flush=True)
            await asyncio.sleep(15)

    async def ds_poll():
        while True:
            now = time.time()
            todo = [m for m, d in tok.items() if "dexscreener" not in d["seen"] and now - d["t0"] < TRACK_S]
            for i in range(0, len(todo), 30):
                chunk = todo[i:i + 30]
                mints = [tok[m].get("mint", m) for m in chunk]
                try:
                    doc = await ds.get_json(f"https://api.dexscreener.com/tokens/v1/solana/{','.join(mints)}", retries=0)
                except Exception as e:
                    print("ds:", str(e)[:100], flush=True)
                    continue
                for p in doc or []:
                    m = p["baseToken"]["address"]
                    for k in (m, m + ":grad"):
                        d = tok.get(k)
                        if not d or "dexscreener" in d["seen"]:
                            continue
                        if d["kind"] == "graduation" and p.get("dexId") in DS_CURVES:
                            continue                       # DexScreener only has the curve so far
                        note(k, "dexscreener", (p.get("pairCreatedAt") or 0) / 1000 or None, None, p.get("dexId"))
            await asyncio.sleep(10)

    async def jup_poll():
        while True:
            now = time.time()
            todo = [m for m, d in tok.items() if "jupiter" not in d["seen"] and now - d["t0"] < TRACK_S]
            for i in range(0, len(todo), 100):
                chunk = todo[i:i + 100]
                try:
                    doc = await jup.get_json("https://api.jup.ag/tokens/v2/search?query="
                                             + ",".join(tok[m].get("mint", m) for m in chunk), retries=0)
                except Exception as e:
                    print("jup search:", str(e)[:100], flush=True)
                    continue
                for r in doc or []:
                    for k in (r["id"], r["id"] + ":grad"):
                        d = tok.get(k)
                        if not d or "jupiter" in d["seen"]:
                            continue
                        if d["kind"] == "graduation" and not r.get("graduatedPool"):
                            continue
                        note(k, "jupiter", iso((r.get("firstPool") or {}).get("createdAt")) if d["kind"] == "launch"
                             else iso(r.get("graduatedAt")))
            await asyncio.sleep(10)

    tasks = [asyncio.ensure_future(f()) for f in (jup_recent, gt_new, ds_poll, jup_poll)]
    end = time.time() + MINUTES * 60
    while time.time() < end:
        await asyncio.sleep(60)
        print(time.strftime("%H:%M:%S"), len(tok), "tokens tracked", flush=True)
        OUT.with_suffix(".json").write_text(json.dumps(tok))
    await asyncio.sleep(TRACK_S / 3)          # let the last ones get found
    for t in tasks:
        t.cancel()

    # CoinGecko main listing for tokens that grew big yesterday
    big = {}
    for f in sorted(glob.glob(str(ROOT / "logs/dryrun/tape-20261028-*.jsonl"))):
        for line in open(f):
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r["age"] < 24 * 60 and r["liq"] > 50_000:
                big[r["mint"]] = r["sym"]
    cg_hits = []
    for m in list(big)[:24]:
        try:
            c = await cg.get_json(f"https://api.coingecko.com/api/v3/coins/solana/contract/{m}", retries=1)
            cg_hits.append((big[m], bool(c and c.get("id"))))
        except Exception as e:
            cg_hits.append((big[m], f"error {str(e)[:40]}"))

    def lags(kind, src):
        out = []
        for d in tok.values():
            if d["kind"] != kind or src not in d["seen"] or not d["created"]:
                continue
            created = min(d["created"].values())
            out.append(max(d["seen"][src] - created, 0))
        return out

    lines = [f"{len(tok)} new tokens/pools, {MINUTES:g} min from {time.strftime('%Y-%m-%d %H:%M', time.localtime(end - MINUTES * 60))}"]
    for kind in ("launch", "graduation"):
        n = sum(d["kind"] == kind for d in tok.values())
        lines.append(f"{kind}s: {n}")
        for src in ("jupiter", "dexscreener", "gecko"):
            x = lags(kind, src)
            if x:
                q = statistics.quantiles(x, n=4) if len(x) > 1 else [x[0]] * 3
                lines.append(f"  {src:12} listed {len(x):4} of {n:4} ({len(x) / n:4.0%}) · seconds after the pool went live: "
                             f"median {statistics.median(x):4.0f}, middle half {q[0]:.0f}-{q[2]:.0f}")
            else:
                lines.append(f"  {src:12} listed 0 of {n}")
        first = {"jupiter": 0, "dexscreener": 0, "gecko": 0}
        for d in tok.values():
            if d["kind"] == kind and len(d["seen"]) >= 2:
                first[min(d["seen"], key=d["seen"].get)] += 1
        lines.append("  first to list it (of tokens on 2+ sources): " + ", ".join(f"{k} {v}" for k, v in first.items()))
    lines.append("CoinGecko main coin pages, tokens under a day old that passed $50k liquidity yesterday: "
                 f"{sum(h is True for _, h in cg_hits)} of {len(cg_hits)} listed")
    print("\n".join(lines))
    OUT.with_suffix(".md").write_text("```\n" + "\n".join(lines) + "\n```\n")
    OUT.with_suffix(".json").write_text(json.dumps({"tokens": tok, "coingecko": cg_hits}))


if __name__ == "__main__":
    asyncio.run(main())
