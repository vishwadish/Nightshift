"""The pre-registered verdict on an exit lane against router_jup: logs/research/PREREGISTERED-2026-11-12-exits.md.

  .venv/bin/python tools/research/exit_verdict.py                      # jup_w20 (wild stop 20%) against router_jup
  .venv/bin/python tools/research/exit_verdict.py --out logs/research/exit_verdict-2026-12-02.md
  .venv/bin/python tools/research/exit_verdict.py --lane jup_q15 --book quick   # the stopped sister lanes, for the record

Reads every dry-run session of both lanes since the count started (the 12 Nov 2026 22:58:25 restart; a session's clock is
its file stamp plus each event's `t`) and applies the document's five criteria exactly as written, on the changed playbook's
trades only. Before the full sample it still prints every number but says "not judged". Written 24 Nov, before the
sample completed on 2 Dec, so the computation is fixed ahead of the result.
"""
import argparse
import datetime as dt
import glob
import json
import os
import statistics as st
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOGS = ROOT / "logs/dryrun"
COUNT_FROM = "20261112-225825"                     # the restart that started the count
NEED = {"trades": 100, "tokens": 50, "days": 20}  # the sample, in both lanes


def sessions(lane):
    for f in sorted(glob.glob(str(LOGS / f"{lane}-*.jsonl"))):
        stamp = os.path.basename(f)[len(lane) + 1:-6]
        if len(stamp) == 15 and stamp >= COUNT_FROM:
            yield f, dt.datetime.strptime(stamp, "%Y%m%d-%H%M%S")


def load(lane, book):
    """-> trades [{mint, sym, pnl, when, entry_day}], lives [{when, pnl, trades, max_dd}]"""
    trades, lives = [], []
    for f, t0 in sessions(lane):
        for line in open(f):
            if '"e":"exit"' not in line and '"e":"episode"' not in line:
                continue
            d = json.loads(line)
            when = t0 + dt.timedelta(seconds=d["t"])
            if d["e"] == "episode":
                lives.append({"when": when, "pnl": d["pnl"], "trades": d["trades"], "max_dd": d.get("max_dd_pct")})
            elif d.get("playbook") == book:
                entry = when - dt.timedelta(minutes=d.get("held_min") or 0)
                trades.append({"mint": d["mint"], "sym": d.get("sym"), "pnl": d["pnl_usd"], "when": when,
                               "day": entry.date(), "id": (f, d.get("line"), d.get("id"))})
    return trades, lives


def by_token_day(trades):
    out = defaultdict(float)
    for x in trades:
        out[(x["mint"], x["day"])] += x["pnl"]
    return out


def paired(lane_trades, base_trades):
    """Advantage of the lane over the base on the token-days both bought: total, per-token-day list in date order."""
    a, b = by_token_day(base_trades), by_token_day(lane_trades)
    shared = sorted(set(a) & set(b), key=lambda k: (k[1], k[0]))
    diffs = [(k, b[k] - a[k]) for k in shared]
    return diffs


def verdict(lane, book, base="router_jup"):
    lt, ll = load(lane, book)
    bt, bl = load(base, book)
    out = []
    say = out.append
    now = dt.datetime.now()
    say(f"# {lane} against {base}, {book} playbook: the pre-registered verdict")
    say(f"\n{now:%Y-%m-%d %H:%M}. Count from 12 Nov 2026 22:58:25 (logs/research/PREREGISTERED-2026-11-12-exits.md).")
    if not lt or not bt:
        say("\nNo trades found for one of the lanes; nothing to judge.")
        return "\n".join(out), False

    # the sample
    def sample(tr):
        return {"trades": len(tr), "tokens": len({x["mint"] for x in tr}), "days": len({x["day"] for x in tr})}
    s_l, s_b = sample(lt), sample(bt)
    full = all(s_l[k] >= NEED[k] and s_b[k] >= NEED[k] for k in NEED)
    say("\n## The sample\n")
    say("| | trades | tokens | days | needed |\n|---|---:|---:|---:|---|")
    say(f"| {lane} | {s_l['trades']} | {s_l['tokens']} | {s_l['days']} | {NEED['trades']} / {NEED['tokens']} / {NEED['days']} |")
    say(f"| {base} | {s_b['trades']} | {s_b['tokens']} | {s_b['days']} | same |")
    say(f"\n**Sample {'complete' if full else 'NOT complete: nothing below is a verdict'}.**")

    # criterion 1: paired expectancy on shared token-days, both chronological halves
    diffs = paired(lt, bt)
    total = sum(v for _, v in diffs)
    h = len(diffs) // 2
    h1, h2 = sum(v for _, v in diffs[:h]), sum(v for _, v in diffs[h:])
    c1 = bool(diffs) and h1 > 0 and h2 > 0
    better = sum(1 for _, v in diffs if v > 0)
    say("\n## Criteria (all must hold)\n")
    say(f"1. **Paired expectancy, both halves:** {'PASS' if c1 else 'FAIL'}. {len(diffs)} shared token-days; advantage "
        f"${total:+.2f} in all, ${total / len(diffs):+.3f} a token-day, better on {better}; first half ${h1:+.2f}, "
        f"second half ${h2:+.2f}." if diffs else "1. **Paired expectancy:** FAIL, no shared token-days.")

    # criterion 2: deaths
    c2 = len(ll) <= len(bl)
    say(f"2. **Deaths:** {'PASS' if c2 else 'FAIL'}. {lane} {len(ll)} lives ended, {base} {len(bl)}.")

    # criterion 3: max drawdown within a life (ended lives; the running life isn't in the log as an episode)
    dd_l = [x["max_dd"] for x in ll if x["max_dd"] is not None]
    dd_b = [x["max_dd"] for x in bl if x["max_dd"] is not None]
    c3 = bool(dd_l) and bool(dd_b) and max(dd_l) <= max(dd_b)
    say(f"3. **Max drawdown within a life:** {'PASS' if c3 else 'FAIL'}. {lane} worst {max(dd_l) if dd_l else float('nan'):.1f}% "
        f"(mean {st.mean(dd_l) if dd_l else float('nan'):.1f}%), {base} worst {max(dd_b) if dd_b else float('nan'):.1f}% "
        f"(mean {st.mean(dd_b) if dd_b else float('nan'):.1f}%); ended lives only.")

    # criterion 4: survives removing the lane's best 3 trades
    best3 = {x["id"] for x in sorted(lt, key=lambda x: -x["pnl"])[:3]}
    diffs4 = paired([x for x in lt if x["id"] not in best3], bt)
    total4 = sum(v for _, v in diffs4)
    c4 = total4 > 0
    say(f"4. **Without the lane's best 3 trades:** {'PASS' if c4 else 'FAIL'}. Those three made "
        f"${sum(x['pnl'] for x in lt if x['id'] in best3):+.2f} ({', '.join(str(x['sym']) for x in lt if x['id'] in best3)}); "
        f"advantage without them ${total4:+.2f}.")

    # criterion 5: no single token more than a third of the advantage
    per_tok = defaultdict(float)
    for (mint, _), v in diffs:
        per_tok[mint] += v
    top_mint, top = max(per_tok.items(), key=lambda kv: kv[1]) if per_tok else (None, 0.0)
    share = top / total if total > 0 else float("inf")
    c5 = total > 0 and share <= 1 / 3
    sym = next((x["sym"] for x in lt if x["mint"] == top_mint), top_mint)
    say(f"5. **No token over a third of the advantage:** {'PASS' if c5 else 'FAIL'}. Biggest {sym}: ${top:+.2f}, "
        f"{share:.0%} of ${total:+.2f}.")

    passed = full and c1 and c2 and c3 and c4 and c5
    say("\n## Verdict\n")
    if not full:
        say("**Not judged: the sample isn't complete.** The numbers above are interim and decide nothing.")
    elif passed:
        say(f"**PASS.** {lane}'s one change beats {base} by the document's five tests. By the document this makes it a "
            "candidate for config/playbooks.toml only; nothing here moves toward real money, and both lanes still lose.")
    else:
        failed = [n for n, ok in zip("12345", (c1, c2, c3, c4, c5)) if not ok]
        say(f"**FAIL** on criteri{'on' if len(failed) == 1 else 'a'} {', '.join(failed)}. The change isn't adopted.")

    # the lanes themselves, for context
    say("\n## For context, not a criterion\n")
    for name, tr, lv in ((lane, lt, ll), (base, bt, bl)):
        p = [x["pnl"] for x in tr]
        say(f"- {name}: {len(tr)} {book} trades, ${sum(p):+.2f}, mean ${st.mean(p):+.3f}, median ${st.median(p):+.3f}, "
            f"win {100 * sum(1 for v in p if v > 0) / len(p):.0f}%, {len(lv)} deaths.")
    say("- Passing says the change beats the base, not that the base makes money.")
    return "\n".join(out), passed


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--lane", default="jup_w20")
    ap.add_argument("--book", default="wild", choices=["wild", "quick"])
    ap.add_argument("--base", default="router_jup")
    ap.add_argument("--out", help="also write the report here")
    a = ap.parse_args()
    text, _ = verdict(a.lane, a.book, a.base)
    print(text)
    if a.out:
        Path(a.out).write_text(text + "\n")
        print(f"\nwritten {a.out}")


if __name__ == "__main__":
    main()
