"""Scalping deep, cheap tokens on 1-minute candles: choose on the first 60% of the data, judge on the last 40%.

  python3 tools/research/scalp.py         # reads logs/research/ohlcv/*.json, writes logs/research/scalp.md

Costs per round trip: Jupiter's quoted $50 round trip on 28 Oct (0.18-0.31%) + 0.1% network fees (2 swaps on $50).
Minutes with no trade in that pool are filled in flat. A signal on a candle's close buys at the next candle's open. Inside one candle, if both the target and the stop are
in range, the stop is assumed to come first. One position per token at a time.
  dip       close below the N-minute average by X%           (mean reversion)
  breakout  close above the N-minute high, volume k x normal (momentum)
  bounce    down X% in 15 min, then a green candle            (flush and bounce)
"""
import glob
import itertools
import json
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COST = {"BONK": .21, "WIF": .26, "POPCAT": .27, "RAY": .18, "PENGU": .20, "TRUMP": .21, "FARTCOIN": .26, "MEW": .31,
        "BOME": .25, "PYTH": .26, "JTO": .26}
NET = 0.10


def load():
    out = {}
    for f in sorted(glob.glob(str(ROOT / "logs/research/ohlcv/*.json"))):
        d = json.loads(Path(f).read_text())
        if d["sym"] in COST and len(d["candles"]) > 1000:
            out[d["sym"]] = regular([tuple(map(float, c[:6])) for c in d["candles"]])
    return out


def regular(candles):
    """GeckoTerminal skips minutes with no trade in that pool: fill them in (flat at the last close, no volume), so
    "the last 30 candles" is always 30 minutes."""
    candles = sorted(candles)
    out = [candles[0]]
    for c in candles[1:]:
        last = out[-1]
        t = last[0] + 60
        while t < c[0]:
            out.append((t, last[4], last[4], last[4], last[4], 0.0))
            t += 60
        out.append(c)
    return out


def signals(c, kind, p):
    closes, vols = [x[4] for x in c], [x[5] for x in c]
    n = p["n"]
    out = []
    for i in range(max(n, 15) + 1, len(c) - 1):
        if kind == "dip":
            avg = sum(closes[i - n:i]) / n
            ok = closes[i] < avg * (1 - p["x"] / 100)
        elif kind == "breakout":
            hi = max(x[2] for x in c[i - n:i])
            v0 = sum(vols[i - n:i]) / n
            ok = closes[i] > hi and vols[i] > p["k"] * max(v0, 1e-9)
        else:
            ok = closes[i] < closes[i - 15] * (1 - p["x"] / 100) and closes[i] > c[i][1]
        out.append(ok)
    return max(n, 15) + 1, out


def trades(c, kind, p, cost):
    start, sig = signals(c, kind, p)
    res, i = [], start
    while i < len(c) - 1:
        if not sig[i - start]:
            i += 1
            continue
        entry = c[i + 1][1]
        tp, sl = entry * (1 + p["tp"] / 100), entry * (1 - p["sl"] / 100)
        j, out = i + 1, None
        while j < len(c) and j - (i + 1) < p["hold"]:
            _, o, h, l, cl, _ = c[j]
            if l <= sl:
                out = sl
                break
            if h >= tp:
                out = tp
                break
            j += 1
        if out is None:
            j = min(j, len(c) - 1)
            out = c[j][4]
        res.append((c[i][0], (out / entry - 1) * 100 - cost - NET))
        i = j + 1
    return res


GRID = {
    "dip": {"n": [30, 60], "x": [1.0, 1.5, 2.5], "tp": [0.75, 1.5, 3.0], "sl": [1.0, 2.0, 4.0], "hold": [30, 120]},
    "breakout": {"n": [30, 60], "k": [2.0, 4.0], "tp": [0.75, 1.5, 3.0], "sl": [1.0, 2.0, 4.0], "hold": [30, 120]},
    "bounce": {"n": [15], "x": [2.0, 4.0, 6.0], "tp": [0.75, 1.5, 3.0], "sl": [1.0, 2.0, 4.0], "hold": [30, 120]},
}


def main():
    data = load()
    cut = {s: c[int(len(c) * 0.6)][0] for s, c in data.items()}
    hours = statistics.mean((c[-1][0] - c[0][0]) / 3600 for c in data.values())
    lines = [f"{len(data)} tokens, ~{hours:.0f} h of 1-min candles each · train = first 60%, test = last 40%",
             "net % per trade after costs · 'total' = sum of trade % (a $50 position each)\n"]
    for kind, g in GRID.items():
        best = []
        for vals in itertools.product(*g.values()):
            p = dict(zip(g, vals))
            tr, te = [], []
            for s, c in data.items():
                for t, r in trades(c, kind, p, COST[s]):
                    (tr if t < cut[s] else te).append(r)
            if len(tr) >= 20:
                best.append((statistics.mean(tr), p, tr, te))
        best.sort(key=lambda x: -x[0])
        lines.append(f"{kind.upper()}: {len(best)} settings with 20+ training trades; the 3 best on training, then their test")
        for avg, p, tr, te in best[:3]:
            lines.append(f"  {p}\n      train {avg:+.3f}%/trade n={len(tr)} win {sum(r > 0 for r in tr) / len(tr):.0%} | "
                         f"test {statistics.mean(te) if te else 0:+.3f}%/trade n={len(te)} "
                         f"win {sum(r > 0 for r in te) / max(len(te), 1):.0%} total {sum(te):+.1f}%")
        pos = sum(1 for a, _, _, te in best if a > 0 and te and statistics.mean(te) > 0)
        lines.append(f"  positive on both: {pos} of {len(best)} settings\n")
    print("\n".join(lines))
    (ROOT / "logs/research/scalp.md").write_text("```\n" + "\n".join(lines) + "\n```\n")


if __name__ == "__main__":
    main()
