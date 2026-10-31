"""The report, from what's been saved. It reads; it spends nothing and asks nothing of any API, and it claims nothing until the pre-registered test has been passed."""
from __future__ import annotations

import json
import time
from collections import Counter
from pathlib import Path

from ..experiments import _session_start
from .lanes import LANES, exit_rules, quick_config
from .monitor import HORIZONS, LATE_S
from .trades import PathLog, board, costs, simulate, test_lane
from ..movers.trail import TapeIndex

UNTRADEABLE = (("no_pool", "no market anywhere"), ("thin_pool", "pool or launch curve under the $30k minimum"), ("no_route", "no route on Jupiter"), ("route_too_costly", "a round trip over 4%"), ("route_unknown", "Jupiter couldn't be asked"))
COST_NAMES = (("normal", "normal cost"), ("bad", "bad-case cost"))


def _pct(x, digits: int = 1) -> str:
    return "–" if x is None else f"{x:+.{digits}f}%"


def _when(t) -> str:
    return "–" if not t else time.strftime("%m-%d %H:%M", time.gmtime(t))


def _num(x, fmt: str = "{:g}") -> str:
    return "–" if x is None else fmt.format(x)


def read_decisions(log_dir: Path) -> list[dict]:
    out = []
    for f in sorted(Path(log_dir).glob("monitor-*.jsonl")):
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if '"decision"' in line:
                    try:
                        e = json.loads(line)
                    except ValueError:
                        continue
                    if e.get("e") == "decision":
                        out.append(e)
    return out


def read_lane(log_dir: Path, lane: str) -> dict:
    """A lane's buys and sells, and every token it flagged, from its own logs."""
    enters, exits, flagged = [], [], Counter()
    for f in sorted(Path(log_dir).glob(f"{lane}-*.jsonl")):
        t0 = _session_start(f) or 0.0
        with open(f, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not any(k in line for k in ('"enter"', '"exit"', '"flag"')):
                    continue
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                kind, when = e.get("e"), t0 + e.get("t", 0.0)
                if kind == "enter":
                    enters.append({"t": when, "mint": e.get("mint"), "sym": e.get("sym"), "price": e.get("price")})
                elif kind == "exit":
                    exits.append({"t": when, "mint": e.get("mint"), "pnl_usd": e.get("pnl_usd") or 0.0, "reason": e.get("reason")})
                elif kind == "flag":
                    flagged[e.get("mint")] += 1
    return {"enters": enters, "exits": exits, "flagged": flagged}


def score(mint: str, t: float, lat: int, route, paths: PathLog, rules: dict, cfg, liq=None, ec=None) -> dict:
    """One trade at one latency. It always returns why, if it has no result: nothing drops out without being counted."""
    sim = simulate(paths.read(mint), t + lat, rules)
    if sim["status"] != "closed":
        return sim
    c = costs(route, cfg, liq or sim.get("entry_liq"), ec)
    if c is None:
        return {"status": "no_cost", "entry_t": sim["entry_t"]}
    return {**sim, "costs": c, "net_normal": max(round(sim["gross_pct"] - c["normal"], 3), -100.0), "net_bad": max(round(sim["gross_pct"] - c["bad"], 3), -100.0), "mint": mint, "t": sim["entry_t"]}


def boards_from(scored: list[dict], cfg) -> dict:
    out = {}
    for lat in cfg.latencies_s:
        closed = [s for la, s in scored if la == lat and s["status"] == "closed"]
        for key, _ in COST_NAMES:
            out[(lat, key)] = board([{"t": s["t"], "mint": s["mint"], "net_pct": s[f"net_{key}"]} for s in closed], cfg.size_usd)
    return out


def _board_rows(name: str, boards: dict, cfg) -> list[str]:
    rows = []
    for lat in cfg.latencies_s:
        for key, label in COST_NAMES:
            b = boards.get((lat, key)) or {"n": 0}
            if not b["n"]:
                rows.append(f"| {name} | {lat // 60} min | {label} | 0 | – | – | – | – | – | – | – | – | – |")
                continue
            rows.append(f"| {name} | {lat // 60} min | {label} | {b['n']} | {_pct(b['mean'], 2)} | {_pct(b['median'], 2)} | {b['up_pct']}% | ${b['total_usd']:+.2f} | {b['max_dd_pct']:.2f}% | {_num(b['largest_share_pct'])}{'%' if b['largest_share_pct'] is not None else ''} | {_pct(b['without_best'], 2)} | {_pct(b['first_half'], 2)} | {_pct(b['second_half'], 2)} |")
    return rows


def build(data: dict, cfg, now: float | None = None) -> str:
    now = now or time.time()
    calls, kinds = data.get("calls") or [], data.get("kinds") or {}
    paths = PathLog(cfg.log_path / "paths")
    rule_cfg = quick_config(f"{cfg.state_path}-b")
    rules, ec = exit_rules(rule_cfg), rule_cfg.exec
    tape = TapeIndex(cfg.tape_path, cfg.state_path / "tape-index.json")
    tape.update()
    log_dir, decided = cfg.log_path, read_decisions(cfg.log_path)
    lat_list = cfg.latencies_s

    lines = ["# Telegram discovery: paper experiment", "", f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(now))}. Experiment `telegram-discovery-1`, started {_when(data.get('started_at'))} UTC. Channel: t.me/{cfg.channel}.", "",
             "Paper only: no real order can come from this. **A Telegram post is never a reason to buy, and this claims nothing until the pre-registered test (logs/research/PREREGISTERED-2026-10-30-telegram-discovery.md) has been passed on the full sample.**", ""]

    total_posts = sum(kinds.values())
    lines += ["## Posts", "", f"{total_posts} posts processed, with {len(data.get('known') or {})} contracts known, including those from before the start, which are never scored.", "", "| Post | Count |", "|---|---:|",
              f"| A first-time call | {kinds.get('call', 0)} ({len(calls)} contracts) |", f"| Repeats a contract already called | {kinds.get('duplicate', 0)} |", f"| Only a result (X4, 12x) | {kinds.get('result_only', 0)} |",
              f"| Claims a result, or a recap | {kinds.get('retrospective', 0)} |", f"| Edited claim | {kinds.get('edited_claim', 0)} |", f"| EVM or Robinhood Chain only | {kinds.get('evm_only', 0)} |", f"| No contract | {kinds.get('no_contract', 0)} |", f"| Malformed addresses rejected | {data.get('malformed', 0)} |"]

    earlier, later, never = 0, 0, 0
    for c in calls:
        first = (tape.first.get(c["mint"]) or {}).get("t")
        if first is None:
            never += 1
        elif first < c["t_msg"]:
            later += 1
        else:
            earlier += 1
    delays = sorted(c["delay_s"] for c in calls) or [None]
    lines += ["", "## Who saw it first", "", f"Telegram's post against the Solana bot's own feeds. Our polling delay: median {_num(delays[len(delays) // 2], '{:.0f}')} s, longest {_num(delays[-1], '{:.0f}')} s.", "", "| | Tokens |", "|---|---:|",
              f"| Already known to Nightshift when posted (Telegram was later) | {later} |", f"| Telegram first, Nightshift saw it later | {earlier} |", f"| Only Telegram: Nightshift never saw it | {never} |"]

    cats = Counter(c.get("category") for c in calls)
    late = sum(1 for c in calls if c.get("late"))
    lines += ["", "## Untradeable or missing data", "", "Reported here, and never dropped. These can't be scored, and can't count as a win.", "", "| | Tokens |", "|---|---:|", f"| Tradable by the rules when first checked | {cats.get('tradable', 0)} |"]
    lines += [f"| {label} | {cats.get(key, 0)} |" for key, label in UNTRADEABLE]
    lines += [f"| Seen too late to score (over {LATE_S / 60:.0f} min after the post) | {late} |", f"| Turned away: the watch list was full | {data.get('turned_away', 0)} |"]

    def scoreable_call(c: dict) -> bool:
        """Seen in time, with a sell route that costs at most the cap. Small pools and launch curves count: a $3 trade can be made there, and most calls are there."""
        r = c.get("route") or {}
        return not c.get("late") and bool(r.get("route")) and r.get("roundtrip_cost_pct") is not None and r["roundtrip_cost_pct"] <= cfg.max_roundtrip_loss_pct

    a_scored = []
    for c in calls:
        if scoreable_call(c):
            for lat in lat_list:
                a_scored.append((lat, score(c["mint"], c["t_msg"], lat, c.get("route"), paths, rules, cfg, (c.get("market") or {}).get("liq"), ec)))
    a_boards = boards_from(a_scored, cfg)
    scoreable = sum(1 for c in calls if scoreable_call(c) and any(s["status"] == "closed" for _, s in a_scored if s.get("mint") == c["mint"]))

    lanes = {}
    for lane_id, name, *_ in LANES:
        lane = read_lane(log_dir, lane_id)
        mine = [e for e in decided if e.get("lane") == lane_id]
        scored = []
        for en in lane["enters"]:
            route = next((e["facts"].get("route") for e in reversed(mine) if e.get("mint") == en["mint"] and e.get("passed") and e.get("t", 0) <= en["t"] + 60), None)
            for lat in lat_list:
                scored.append((lat, {**score(en["mint"], en["t"], lat, route, paths, rules, cfg), "lane_t": en["t"], "mint": en["mint"]}))
        lanes[lane_id] = {"name": name, "lane": lane, "mine": mine, "scored": scored, "boards": boards_from(scored, cfg)}

    head = ["| Lane | Delay | Cost | Trades | Mean | Median | Up | Total on $3 a trade | Max drawdown | Largest winner's share | Without it | 1st half | 2nd half |", "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    lines += ["", "## Results", "", "Net of costs, from each lane's decision, at each simulated delay. Lane A is every scoreable call copied blindly, including small pools and launch curves the rules wouldn't touch: for reference only, and it can't pass anything.", "", *head, *_board_rows("A: blind copy (reference)", a_boards, cfg)]
    for v in lanes.values():
        lines += _board_rows(v["name"], v["boards"], cfg)
    statuses = Counter(s["status"] for v in lanes.values() for _, s in v["scored"])
    if statuses:
        lines += ["", "Lane trades by outcome: " + ", ".join(f"{k} {n}" for k, n in sorted(statuses.items())) + ". Only closed trades are in the table: `open` is still running, `no_entry` had no price in time, `data_gap` is a hole in our own readings."]

    horizon_rows = []
    for label, _ in HORIZONS:
        marks = [c["forward"]["marks"].get(label) for c in calls if c.get("forward")]
        ok = [m for m in marks if m and not m["stale"]]
        if ok:
            g = sorted(m["gross_pct"] for m in ok)
            horizon_rows.append(f"| {label} | {len(ok)} | {_pct(sum(g) / len(g))} | {_pct(g[len(g) // 2])} | {sum(x > 0 for x in g) / len(g) * 100:.0f}% | {_pct(sum(m['mfe_pct'] for m in ok) / len(ok))} | {_pct(sum(m['mae_pct'] for m in ok) / len(ok))} | {sum(1 for m in marks if m and m['stale'])} |")
    lines += ["", "## Lane A: what every call did next", "", "From the first observable price, before costs.", "", "| After | n | Mean | Median | Up | Avg best | Avg worst | Late |", "|---|---:|---:|---:|---:|---:|---:|---:|", *(horizon_rows or ["| not measured yet | | | | | | | |"])]

    lines += ["", "## Weekly", "", "Net at normal cost, $ on $3 a trade, at the 1-minute delay.", "", "| Lane | " + " | ".join(sorted({w for v in lanes.values() for w in (v["boards"].get((lat_list[0], "normal")) or {}).get("weeks", {})}) or ["no trades yet"]) + " |"]
    weeks = sorted({w for v in lanes.values() for w in (v["boards"].get((lat_list[0], "normal")) or {}).get("weeks", {})})
    lines.append("|---|" + "---:|" * max(len(weeks), 1))
    for v in lanes.values():
        got = (v["boards"].get((lat_list[0], "normal")) or {}).get("weeks", {})
        lines.append(f"| {v['name']} | " + (" | ".join(f"{got[w]:+.2f}" if w in got else "–" for w in weeks) if weeks else "–") + " |")

    lines += ["", "## Why each lane refused", "", "| Lane | Tokens flagged | Decisions | Passed | Refused | Refused on missing data | Most common reasons |", "|---|---:|---:|---:|---:|---:|---|"]
    for v in lanes.values():
        mine = v["mine"]
        reasons = Counter(_shape(e.get("reason")) for e in mine if not e.get("passed")).most_common(4)
        lines.append(f"| {v['name']} | {len(v['lane']['flagged'])} | {len(mine)} | {sum(1 for e in mine if e.get('passed'))} | {sum(1 for e in mine if not e.get('passed'))} | {sum(1 for e in mine if e.get('missing'))} | {'; '.join(f'{r} ({n})' for r, n in reasons) or '–'} |")

    base = lanes["tg_b_rules"]
    lines += ["", "## What each added check did", "", "Lane B's trades that the other lanes refused, and how those trades did: a negative figure means the check saved money. At the 1-minute delay, normal cost.", "", "| Lane | B's trades it refused | Their mean | B's trades it kept | Their mean |", "|---|---:|---:|---:|---:|"]
    b_closed = [s for la, s in base["scored"] if la == lat_list[0] and s["status"] == "closed"]
    for key in ("tg_c_flow", "tg_d_depth", "tg_e_combined"):
        entered = {e["mint"] for e in lanes[key]["lane"]["enters"]}
        gone, kept = [s["net_normal"] for s in b_closed if s["mint"] not in entered], [s["net_normal"] for s in b_closed if s["mint"] in entered]
        lines.append(f"| {lanes[key]['name']} | {len(gone)} | {_pct(sum(gone) / len(gone), 2) if gone else '–'} | {len(kept)} | {_pct(sum(kept) / len(kept), 2) if kept else '–'} |")

    lines += ["", "## The pre-registered test", ""]
    for lane_id, v in lanes.items():
        res = test_lane(v["boards"], data.get("started_at"), now, scoreable, lat_list)
        passed = all(ok is True for _, ok, _ in res)
        miss = [f"{name} ({val})" for name, ok, val in res if ok is not True]
        lines.append(f"- **{v['name']}: {'passed every test: it earns a review, nothing more' if passed else 'not passed'}.** " + ("" if passed else f"{len(miss)} of {len(res)} not met, including: " + "; ".join(miss[:3]) + "."))
    lines += ["", "Nothing above says this makes money. That can only be claimed for a lane that has passed everything here on the full sample."]

    lines += ["", "## Each call", "", "| Post | Called (UTC) | Contract | First price | 1-min entry | Liquidity | Market cap | Liq / cap | Distinct buyers | Largest buyer | Churn | 6h | 12h | 24h | Nightshift's rules said | Lanes that bought | Blind copy, 1 min |", "|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---:|"]
    for c in calls:
        f, m = c.get("facts") or {}, c.get("market") or {}
        ev = c.get("evaluation") or {}
        s1 = next((s for la, s in a_scored if la == lat_list[0] and s.get("mint") == c["mint"]), None)
        said = "–" if not ev else "passed every check" if ev.get("passed") else ev.get("first_reason")
        bought = ", ".join(v["name"][0] for v in lanes.values() if any(e["mint"] == c["mint"] for e in v["lane"]["enters"])) or "none"
        result = f"{_pct(s1['net_normal'], 1)} ({s1['reason']})" if s1 and s1["status"] == "closed" else (s1 or {}).get("status", c.get("category"))
        lines.append(f"| [{c['id']}]({c['url']}) | {_when(c['t_msg'])} | `{c['mint']}` | {_num(c['forward'].get('entry_p'), '${:,.6g}')} | {_num((s1 or {}).get('entry_p'), '${:,.6g}')} | {_num(m.get('liq'), '${:,.0f}')} | {_num(f.get('market_cap_usd'), '${:,.0f}')} | {_pct(f.get('liquidity_to_market_cap_pct')).lstrip('+')} | "
                     f"{_num(f.get('buyers_5m'))} | {_pct(f.get('top_buyer_pct')).lstrip('+')} | {_pct(f.get('churn_pct')).lstrip('+')} | {_pct(f.get('price_change_6h_pct'))} | {_pct(f.get('price_change_12h_pct'))} | {_pct(f.get('price_change_24h_pct'))} | {said} | {bought} | {result} |")
    if not calls:
        lines.append("| no first-time calls yet | | | | | | | | | | | | | | | | |")

    api = data.get("api") or {}
    lines += ["", "## API use", "", "| Source | Calls | Failures |", "|---|---:|---:|", *[f"| {k} | {v['calls']} | {v['failures']} |" for k, v in sorted(api.items())], "", f"Paid CoinGecko credits today: {(data.get('budget') or {}).get('used', 0)} of {cfg.paid_fallback_per_day} allowed, and only when the free tier refused."]
    warns = [(c["id"], w) for c in calls for w in c.get("warnings") or []]
    lines += ["", "## Data-quality warnings", ""] + ([f"- Post {i}: {w}" for i, w in warns] + [f"- {_when(t)}: {w}" for t, w in (data.get("warnings") or [])[-12:]] or ["- None."])
    return "\n".join(lines) + "\n"


def _shape(reason) -> str:
    """Reasons without their figures, so the same reason counts as one."""
    text = str(reason or "?")
    return "".join("#" if ch.isdigit() else ch for ch in text).replace("##", "#").replace("##", "#").replace("#.#", "#")[:70]
