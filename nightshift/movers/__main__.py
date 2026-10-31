"""python -m nightshift.movers poll | run [--hours H] | report [--out FILE] | status. Paper only: there is no option for anything else."""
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
from .coingecko import Budget, Cache, CoinGecko
from .config import DEFAULT, MoversCfg, load_cfg
from .lane import HolderBook, MoversFeed, Reports, _jupiter_key, build_lanes, paper_config
from .monitor import EventLog, Monitor, Store
from .report import build as build_report, hindsight, latest_list_table
from .trail import TapeIndex


def lock(cfg: MoversCfg):
    """One copy at a time: two would spend the budget twice and overwrite each other's state."""
    cfg.state_path.mkdir(parents=True, exist_ok=True)
    fh = open(cfg.state_path / "lock", "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        raise SystemExit("the movers experiment is already running") from None
    return fh


def build(cfg: MoversCfg, with_lanes: bool) -> tuple[Monitor, list]:
    from ..chain.rpc import Rpc, rpc_url                 # read only here: getMultipleAccounts, and the launch look-ups the rules use
    key = find_key()
    if not key:
        raise SystemExit("no CoinGecko key: $NIGHTSHIFT_COINGECKO_KEY, or coingecko_api_key in ~/.config/nightshift/settings.json")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    store = Store(cfg.state_path / "movers.json")
    budget = Budget(store.data["budget"], cfg.credits_per_day, cfg.tickers_per_day, cfg.monthly_floor_pct)
    cg = CoinGecko(RateLimitedClient(30, timeout=20.0, headers={"x-cg-pro-api-key": key}), budget, Cache(cfg.state_path / "cache.json"))
    rules = paper_config(f"{cfg.state_path}-signal")
    url = rpc_url(rules.live.rpc_url)
    reports = Reports()
    holders = HolderBook(reports, Rpc(url))
    feed = MoversFeed(reports, holders, False)
    feed.launch_rpc_url = url
    pairs = build_lanes(cfg, stamp, reports, holders) if with_lanes and cfg.run_lanes else []
    jup_key = _jupiter_key()
    monitor = Monitor(cfg, store, cg, EventLog(cfg.log_path / f"monitor-{stamp}.jsonl"), TapeIndex(cfg.tape_path, cfg.state_path / "tape-index.json"), rules, feed, holders,
                      ds=RateLimitedClient(30), jup=RateLimitedClient(30, headers={"x-api-key": jup_key}) if jup_key else None, lanes=[ln for ln, _ in pairs])
    return monitor, pairs


async def _run(cfg: MoversCfg, hours: float) -> None:
    monitor, pairs = build(cfg, True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    if hours:
        loop.call_later(hours * 3600, stop.set)
    try:
        await asyncio.gather(monitor.run(stop), *(run_lanes([ln], stop, feed=feed) for ln, feed in pairs))
    finally:
        stop.set()
        monitor.store.save()
        monitor.log.close()
        for ln, _ in pairs:
            ln.executor.save_state()
            ln.logger.close()


def status(cfg: MoversCfg) -> str:
    path = cfg.state_path / "movers.json"
    if not path.exists():
        return "not started yet"
    d = json.loads(path.read_text())
    eps, b = d.get("episodes") or [], d.get("budget") or {}
    follow = sum(1 for e in eps if e.get("forward") and not e["forward"]["done"])
    last = time.strftime("%m-%d %H:%M", time.localtime(d["last_poll"])) if d.get("last_poll") else "never"
    return (f"{d.get('polls', 0)} polls, last {last} · {len(eps)} Solana episodes, {follow} still being followed · {len(d.get('priority') or {})} on the lanes' list · "
            f"credits today {b.get('used', 0)} of {cfg.credits_per_day}" + (" · stopped spending: month's credits low" if b.get("month_low") else ""))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m nightshift.movers", description="CoinGecko top movers: a paper-only experiment")
    ap.add_argument("--config", default=str(DEFAULT))
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("poll", help="one poll of the lists, then stop")
    run = sub.add_parser("run", help="keep polling, with the paper lanes")
    run.add_argument("--hours", type=float, default=0.0, help="stop after this long (0 = until stopped)")
    rep = sub.add_parser("report", help="the report, from what's been saved")
    rep.add_argument("--out")
    rep.add_argument("--hindsight", action="store_true", help="add what the tapes show from the bot's own first flag")
    sub.add_parser("status")
    args = ap.parse_args(argv)
    cfg = load_cfg(Path(args.config))
    if args.cmd == "status":
        print(status(cfg))
    elif args.cmd == "report":
        path = cfg.state_path / "movers.json"
        data = json.loads(path.read_text()) if path.exists() else {}
        extra = latest_list_table(data)
        if args.hindsight:
            extra += hindsight(data.get("episodes") or [], cfg.tape_path, paper_config(f"{cfg.state_path}-signal").exec, cfg.size_usd)
        text = build_report(data, cfg.log_path, cfg.size_usd, extra=extra)
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(text, encoding="utf-8")
            print(f"wrote {args.out}")
        else:
            print(text)
    else:
        guard = lock(cfg)
        try:
            if args.cmd == "poll":
                monitor, _ = build(cfg, False)
                asyncio.run(monitor.poll())
                monitor.log.close()
                print(status(cfg))
            else:
                asyncio.run(_run(cfg, args.hours))
        finally:
            guard.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
