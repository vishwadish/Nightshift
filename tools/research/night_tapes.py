"""The router's exact rules on our own tapes, cut into overnight (21:00-07:00 Eastern) and daytime windows.

  .venv/bin/python tools/research/night_tapes.py        # -> logs/research/night_tapes.md

Each window is its own session from $100 (as if the bot ran only then), through the real engine with paper fills.
"""
import sys
import time
import tomllib
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wild_ladder as w  # noqa: E402

BOOKS = tomllib.loads((w.ROOT / "config/playbooks.toml").read_text())["playbook"]
_polls = None


def windows(polls):
    """[(label, polls)]: each daytime 07-21 and each night 21-07 the tapes cover."""
    out, cur, key = [], [], None
    for t, snaps in polls:
        lt = time.localtime(t)
        night = lt.tm_hour >= 21 or lt.tm_hour < 7
        day0 = time.strftime("%m-%d", time.localtime(t - (86400 if night and lt.tm_hour < 7 else 0)))
        k = ("night " if night else "day ") + day0
        if k != key and cur:
            out.append((key, cur))
            cur = []
        key = k
        cur.append((t, snaps))
    if cur:
        out.append((key, cur))
    return out


def run(i):
    global _polls
    from nightshift.config import parse_set
    if _polls is None:
        h = w.halves()
        _polls = windows(sorted(h["am"] + h["pm"], key=lambda x: x[0]))
    label, polls = _polls[i]
    over = parse_set(["exec.max_concurrent=10"])
    over.setdefault("run", {}).update(start_balance=100, feed="live")
    cfg = w.load_config(w.ROOT / "config/live.toml", over)
    cfg.playbook = BOOKS
    r = w.replay(cfg, [polls], w.RUG)
    hours = (polls[-1][0] - polls[0][0]) / 3600
    return label, hours, r["pnl_usd"], r["trades"], r["wins"]


if __name__ == "__main__":
    h = w.halves()
    n = len(windows(sorted(h["am"] + h["pm"], key=lambda x: x[0])))
    with ProcessPoolExecutor(2) as pool:
        res = list(pool.map(run, range(n)))
    lines = ["router rules, each window from $100, paper fills with pool-size costs"]
    for label, hours, pnl, n, wins in res:
        lines.append(f"  {label:12} {hours:4.1f} h  {pnl:+7.2f}  {n:3} trades {wins:3} won  ({pnl / hours:+.2f} $/h)")
    print("\n".join(lines))
    (w.ROOT / "logs/research/night_tapes.md").write_text("```\n" + "\n".join(lines) + "\n```\n")
