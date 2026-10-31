"""python -m nightshift.tgcalls run [--hours H] | report [--out FILE] | status. Paper only: there is no option for anything else."""
from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import signal
import sys
import time
from pathlib import Path

from ..engine import run_lanes
from ..feeds.coingecko import find_key
from ..feeds.http import RateLimitedClient
from ..movers.coingecko import Budget
from ..movers.lane import MoversFeed, Reports, _jupiter_key
from ..movers.monitor import EventLog, Store, dexscreener_pairs, jupiter_roundtrip
from ..movers.trail import TapeIndex
from .config import DEFAULT, TgCfg, load_cfg
from .facts import Facts, jupiter_snapshots
from .lanes import build_lanes, quick_config
from .monitor import TgMonitor
from .report import build as build_report


def lock(cfg: TgCfg):
    """One copy at a time: two would process each post twice."""
    cfg.state_path.mkdir(parents=True, exist_ok=True)
    fh = open(cfg.state_path / "lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise SystemExit("the Telegram experiment is already running") from None
    return fh


def build(cfg: TgCfg) -> tuple[TgMonitor, list, MoversFeed]:
    from ..chain.rpc import rpc_url
    stamp = time.strftime("%Y%m%d-%H%M%S")
    store = Store(cfg.state_path / "calls.json")
    store.data.setdefault("budget", {})
    log = EventLog(cfg.log_path / f"monitor-{stamp}.jsonl")
    ds = RateLimitedClient(30)
    jup_key = _jupiter_key()
    jup = RateLimitedClient(30, headers={"x-api-key": jup_key}) if jup_key else None
    key = find_key() if cfg.paid_fallback_per_day else None

    async def quote(mint: str):
        return await jupiter_roundtrip(jup, mint, cfg.size_usd)

    async def pairs(mints: list[str], now: float) -> dict:
        return await dexscreener_pairs(ds, mints, now)

    async def jup_market(mints: list[str], now: float) -> dict:
        doc = await jup.get_json(f"https://api.jup.ag/tokens/v2/search?query={','.join(mints[:100])}", retries=0)
        if doc is None:
            raise ValueError("no answer")
        return jupiter_snapshots(doc, now)
    budget = Budget(store.data["budget"], cfg.paid_fallback_per_day, 0, cfg.monthly_floor_pct)
    facts = Facts(ds, RateLimitedClient(6), quote, RateLimitedClient(30, headers={"x-cg-pro-api-key": key}) if key else None, budget)
    rules = quick_config(f"{cfg.state_path}-b")
    feed = MoversFeed(Reports())
    feed.launch_rpc_url = rpc_url(rules.live.rpc_url)
    lanes = build_lanes(cfg, stamp, facts, log.write)
    monitor = TgMonitor(cfg, store, log, TapeIndex(cfg.tape_path, cfg.state_path / "tape-index.json"), rules, feed, facts, pairs, quote, lanes=lanes, jup_market=jup_market if jup else None)
    return monitor, lanes, feed


async def _run(cfg: TgCfg, hours: float) -> None:
    monitor, lanes, feed = build(cfg)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    if hours:
        loop.call_later(hours * 3600, stop.set)

    async def tapes() -> None:                             # who saw it first: the bot's tapes, kept up to date
        while not stop.is_set():
            try:
                await asyncio.to_thread(monitor.tape.update)
                monitor.tape.save()
            except OSError:
                pass
            try:
                await asyncio.wait_for(stop.wait(), 300)
            except asyncio.TimeoutError:
                pass
    try:
        await asyncio.gather(monitor.run(stop), tapes(), run_lanes(lanes, stop, feed=feed))
    finally:
        stop.set()
        monitor.store.save()
        monitor.log.close()
        for ln in lanes:
            ln.executor.save_state()
            ln.logger.close()


def status(cfg: TgCfg) -> str:
    path = cfg.state_path / "calls.json"
    if not path.exists():
        return "not started yet"
    d = json.loads(path.read_text())
    started = time.strftime("%m-%d %H:%M", time.localtime(d["started_at"])) if d.get("started_at") else "not yet"
    return f"started {started} · {sum((d.get('kinds') or {}).values())} posts · {len(d.get('calls') or [])} first-time calls · last post {d.get('last_id')}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m nightshift.tgcalls", description="Telegram discovery with stronger safety checks: a paper-only experiment")
    ap.add_argument("--config", default=str(DEFAULT))
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="keep polling, with the paper lanes")
    run.add_argument("--hours", type=float, default=0.0, help="stop after this long (0 = until stopped)")
    rep = sub.add_parser("report", help="the report, from what's been saved")
    rep.add_argument("--out")
    sub.add_parser("status")
    args = ap.parse_args(argv)
    cfg = load_cfg(Path(args.config))
    if args.cmd == "status":
        print(status(cfg))
    elif args.cmd == "report":
        path = cfg.state_path / "calls.json"
        text = build_report(json.loads(path.read_text()) if path.exists() else {}, cfg)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"wrote {args.out}")
        else:
            print(text)
    else:
        guard = lock(cfg)
        try:
            asyncio.run(_run(cfg, args.hours))
        finally:
            guard.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
