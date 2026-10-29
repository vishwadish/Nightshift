"""Is a public Telegram channel's calls worth following? Read from its public page (t.me/s/<handle>), no login.

  .venv/bin/python tools/research/channel_check.py lowtaxbsc [days] [chain]   # -> logs/research/channel-<handle>.md

Pages back through the channel's posts, takes the first post of each token address (Solana or 0x; a DexScreener
link names its chain, a bare 0x address is taken as `chain`, default bsc), counts how often each was posted again,
and grades each first call on GeckoTerminal 1-minute candles, buying 1 or 5 minutes after the post:
  calls test    +30% / -15% / 60 min (as the Insider Calls test, 28 Oct)
  quick rules   +15% / -30% / 45 min (what the bot's quick playbook does)
Costs: 2% round trip on Solana (measured); on EVM chains the pool fee and slippage (1.5%) plus the token's own buy
and sell tax from GoPlus. GoPlus also says which tokens the bot's safety check would refuse today (honeypots,
high or changeable taxes, owner powers): a honeypot can't be sold, so its result would be -100%.
"""
import asyncio
import json
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from nightshift.calls import first_touch  # noqa: E402
from nightshift.feeds.http import RateLimitedClient  # noqa: E402
from nightshift.feeds.live import CHAINS, GOPLUS, parse_goplus  # noqa: E402
from nightshift.feeds.telegram import _get, parse_page  # noqa: E402

HANDLE = sys.argv[1] if len(sys.argv) > 1 else "lowtaxbsc"
DAYS = float(sys.argv[2]) if len(sys.argv) > 2 else 21
CHAIN = sys.argv[3] if len(sys.argv) > 3 else "bsc"
DS_TO_CHAIN = {"solana": "solana", "bsc": "bsc", "base": "base", "ethereum": "ethereum"}
EVM = re.compile(r"0x[a-fA-F0-9]{40}")
LINK = re.compile(r"dexscreener\.com/(solana|bsc|base|ethereum)/([A-Za-z0-9]{32,44})")
EXITS = {"calls test": (30, 15, 60), "quick rules": (15, 30, 45)}


async def posts_back(days: float) -> list[dict]:
    out, before, oldest = [], None, time.time()
    while oldest > time.time() - days * 86400:
        page = await _get(f"https://t.me/s/{HANDLE}" + (f"?before={before}" if before else ""))
        got = parse_page(page)
        if not got:
            break
        out += got
        before = got[0]["num"]
        oldest = datetime.fromisoformat(got[0]["time"]).timestamp() if got[0]["time"] else 0
        await asyncio.sleep(1.5)                       # be polite to t.me
    return sorted({p["num"]: p for p in out}.values(), key=lambda p: p["num"])


def calls_in(posts: list[dict]) -> tuple[list[dict], dict]:
    first, reposts = {}, {}
    for p in posts:
        if not p["time"]:
            continue
        t = datetime.fromisoformat(p["time"]).timestamp()
        found = [(DS_TO_CHAIN[c], a.lower() if a.startswith("0x") else a) for c, a in LINK.findall(p["text"])]
        found += [(CHAIN, a.lower()) for a in EVM.findall(p["text"])]
        found += [("solana", a) for a in p["cas"]]
        for chain, addr in dict.fromkeys(found):
            key = (chain, addr)
            reposts[key] = reposts.get(key, 0) + 1
            if key not in first:
                first[key] = {"chain": chain, "addr": addr, "t": t, "text": " ".join(p["text"].split())[:70], "url": p["url"]}
    return sorted(first.values(), key=lambda c: c["t"]), reposts


async def grade(calls: list[dict]) -> list[dict]:
    from nightshift.feeds.coingecko import Gecko
    gt, gp = Gecko(300, RateLimitedClient(6)), RateLimitedClient(15)     # the paid API first, 300 calls at most
    taxes = {}
    for chain in {c["chain"] for c in calls if c["chain"] != "solana"}:
        for a in [c["addr"] for c in calls if c["chain"] == chain]:     # GoPlus's free tier: one address a call
            try:
                taxes[a] = parse_goplus(await gp.get_json(f"{GOPLUS}/{CHAINS[chain]['goplus']}?contract_addresses={a}"), a)
            except Exception:
                continue
    for c in calls:
        net = CHAINS[c["chain"]]["gt"]
        sec = taxes.get(c["addr"], {})
        c["safety"] = sec
        tax = (sec.get("buy_tax_pct") or 0) + (sec.get("sell_tax_pct") or 0)
        c["cost"] = 2.0 if c["chain"] == "solana" else 1.5 + tax
        try:
            r = await gt.get_json(f"https://api.geckoterminal.com/api/v2/networks/{net}/tokens/{c['addr']}/pools?page=1")
            pool, token = (r["data"][0]["attributes"]["address"], c["addr"]) if r and r.get("data") else (None, None)
            if pool is None:                           # a DexScreener link may carry the pool's address, not the token's
                r = await gt.get_json(f"https://api.geckoterminal.com/api/v2/networks/{net}/pools/{c['addr']}")
                pool, token = (c["addr"], "base") if r and r.get("data") else (None, None)
            if pool is None:
                c["skip"] = "GeckoTerminal doesn't know it"
                continue
            r = await gt.get_json(f"https://api.geckoterminal.com/api/v2/networks/{net}/pools/{pool}/ohlcv/minute?aggregate=1"
                                  f"&limit=140&before_timestamp={int(c['t'] + 120 * 60)}&currency=usd&token={token}")
            candles = ((r or {}).get("data") or {}).get("attributes", {}).get("ohlcv_list") or []
            for lat in (1, 5):
                for name, (tp, sl, hold) in EXITS.items():
                    res = first_touch(candles, c["t"], lat, tp, sl, hold)
                    if res:
                        c[f"{name} {lat}m"] = res["ret"] - c["cost"]
                        c.setdefault("pre_run", res["pre_run"])
            if not any(f"{n} {lat}m" in c for n in EXITS for lat in (1, 5)):
                c["skip"] = "no trades around the post"
        except Exception as e:
            c["skip"] = f"{type(e).__name__}: {str(e)[:60]}"
        print(f"{c['chain']:8} {c['addr'][:10]} {c.get('skip') or ''} {c.get('quick rules 1m', '')}", flush=True)
    return calls


def report(posts, calls, reposts) -> str:
    span = (datetime.fromisoformat(posts[-1]["time"]) - datetime.fromisoformat(posts[0]["time"])).days if posts else 0
    lines = [f"@{HANDLE}: {len(posts)} posts over {span} days · {len(calls)} different tokens called · "
             f"posted more than once: {sum(1 for v in reposts.values() if v > 1)} (most: {max(reposts.values(), default=0)}×)"]
    graded = [c for c in calls if "skip" not in c]
    lines.append(f"graded on 1-minute prices: {len(graded)} (skipped {len(calls) - len(graded)}: "
                 + ", ".join(sorted({c['skip'] for c in calls if 'skip' in c}))[:160] + ")")
    blocked = [c for c in graded if c["safety"] and (c["safety"].get("danger_flags") or c["safety"].get("safety_error")
                                                     or c["safety"].get("mint_revoked") is False)]
    honey = [c for c in graded if "honeypot" in (c["safety"].get("danger_flags") or [])]
    taxes = [(c["safety"].get("buy_tax_pct") or 0) + (c["safety"].get("sell_tax_pct") or 0) for c in graded if c["safety"]]
    if taxes:
        lines.append(f"token taxes, buy + sell: median {statistics.median(taxes):.1f}%, worst {max(taxes):.0f}% · "
                     f"the bot's safety check would refuse {len(blocked)} of {len(graded)} today, {len(honey)} of them honeypots")
    for lat in (1, 5):
        for name in EXITS:
            k = f"{name} {lat}m"
            v = [c[k] for c in graded if k in c]
            if v:
                lines.append(f"  {name:12} buying {lat} min after the post: n={len(v):3} · wins {sum(x > 0 for x in v):3} · "
                             f"avg {statistics.mean(v):+6.2f}% · median {statistics.median(v):+6.2f}% a trade after costs")
    pre = [c for c in graded if c.get("pre_run") is not None]
    if pre:
        lines.append(f"  already up 30%+ in the 15 min before the post: {sum(c['pre_run'] >= 30 for c in pre)} of {len(pre)}")
    lines.append("")
    for c in graded[-25:]:
        when = datetime.fromtimestamp(c["t"]).strftime("%m-%d %H:%M")
        q = c.get("quick rules 1m")
        lines.append(f"  {when} {c['addr'][:10]}… {'' if q is None else f'{q:+6.1f}%':8} tax {c['cost'] - 1.5:4.1f}% "
                     f"{'BLOCKED ' if c in blocked else ''}{c['text'][:50]}")
    return "\n".join(lines)


async def main():
    posts = await posts_back(DAYS)
    calls, reposts = calls_in(posts)
    print(f"{len(posts)} posts, {len(calls)} tokens", flush=True)
    calls = await grade(calls)
    out = report(posts, calls, reposts)
    print(out)
    (ROOT / f"logs/research/channel-{HANDLE}.md").write_text("```\n" + out + "\n```\n")
    (ROOT / f"logs/research/channel-{HANDLE}.json").write_text(json.dumps(calls, default=str))


if __name__ == "__main__":
    asyncio.run(main())
