"""nightshift CLI

  python -m nightshift run                          # one simulated night, as fast as possible
  python -m nightshift run --serve --speed 120      # watch it in the dashboard (8 h in 4 min)
  python -m nightshift run --feed live --serve      # real Solana market data, paper fills
  python -m nightshift serve logs/night.jsonl       # replay a finished night in the dashboard
  python -m nightshift report logs/night.jsonl      # morning report (.md) + trades.csv
  python -m nightshift montecarlo --nights 200      # compare presets over many simulated nights
  python -m nightshift probe <mint>                 # check live API parsing for one token
  python -m nightshift calls result.json            # backtest a Telegram channel export's token calls
  python -m nightshift hindsight                    # what happened to every token the bot bought, skipped or blocked
  python -m nightshift scorecard                    # every gated paper lane against its pre-registered gate, one page
  python -m nightshift shell                        # the one console: every bot behind one page (:8787)
  python -m nightshift coingecko                    # your CoinGecko plan and this month's calls
  python -m nightshift ledger                       # every real trade across all sessions (CSV + summary)
  python -m nightshift risk [--reset]               # the account loss limits; unlock the drawdown lock by hand

Live trading (needs .venv with requirements-live.txt):
  .venv/bin/python -m nightshift wallet new                     # the bot's own wallet
  .venv/bin/python -m nightshift selftest [--real]              # a $3 round trip through the real buy/sell code
  .venv/bin/python -m nightshift run --trade dry-run --serve    # real quotes, nothing sent
  .venv/bin/python -m nightshift run --trade dry-run --serve --compare config/compare.toml   # rule sets side by side
  .venv/bin/python -m nightshift run --trade real --serve       # real money
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CFG = ROOT / "config" / "nightshift.toml"
LIVE_CFG = ROOT / "config" / "live.toml"


def _cfg(args):
    from .config import load_config
    over: dict = {"run": {}}
    trade = getattr(args, "trade", None)
    if getattr(args, "feed", None):
        over["run"]["feed"] = args.feed
    if trade:
        over["run"]["trade"] = trade
        if trade != "paper":
            over["run"]["feed"] = "live"
    for key, name in (("seed", "seed"), ("speed", "speed"), ("hours", "night_hours"), ("balance", "start_balance")):
        if getattr(args, key, None) is not None:
            over["run"][name] = getattr(args, key)
    if getattr(args, "chain", None):
        over["run"]["chain"] = args.chain
    if getattr(args, "cmd", "") == "replay":
        over["run"]["feed"] = "live"
    sets = list(getattr(args, "set", None) or [])
    if getattr(args, "cmd", "") == "run" and trade == "real":
        from .profile import REAL_ONLY, profile_sets   # real money: its locked profile first, any --set on top
        sets = profile_sets() + REAL_ONLY + sets
    if getattr(args, "cmd", "") == "run" and sets:
        from .replay import parse_set
        for section, kv in parse_set(sets).items():
            over.setdefault(section, {}).update(kv)
    default = LIVE_CFG if (trade and trade != "paper") or getattr(args, "cmd", "") in ("wallet", "replay") else DEFAULT_CFG
    cfg = load_config(args.config or default, over)
    if not Path(cfg.live.state_dir).is_absolute():
        cfg.live.state_dir = str(ROOT / cfg.live.state_dir)
    return cfg


def _confirm_real(summary: dict, cfg, given: str | None) -> None:
    lc = cfg.live
    print("\n=== REAL MONEY ===")
    print(f"wallet {summary['address']} · {summary['sol']:.4f} SOL · ${summary['tradable_usd']:.2f} {summary['base']} to trade")
    print(f"caps: ${lc.max_position_usd:g}/position · ${lc.max_exposure_usd:g} total · kill switch "
          f"-{cfg.risk.kill_switch_dd_pct:g}% · {cfg.exec.max_concurrent} at once · on stop: {lc.on_stop}")
    from .config import playbooks
    from .experiments import match_text
    books = playbooks(cfg)
    print("rules: " + (" · ".join(f"{b['name']} ({match_text(b['match']) or 'everything else'})" for b in books)
                       + f", from {cfg.run.playbooks or 'this config'}" if books else "config/live.toml as it is"))
    extra = [x for x in (
        f"no new buys once today's closed profit reaches +{cfg.risk.daily_profit_stop_pct:g}%" if cfg.risk.daily_profit_stop_pct else "",
        f"launch bundles <= {cfg.rug.max_launch_bundle_pct:g}%" if cfg.rug.max_launch_bundle_pct else "",
        f"creator's launch buy <= {cfg.rug.max_launch_dev_pct:g}%" if cfg.rug.max_launch_dev_pct else "",
        f"launch snipers <= {cfg.rug.max_launch_sniper_pct:g}%" if cfg.rug.max_launch_sniper_pct else "",
        "pump.fun graduations from PumpPortal" if cfg.run.pumpportal else "",
        f"CoinGecko paid: {cfg.run.coingecko_per_day} fallback + {cfg.run.coingecko_trades_per_day} who's-buying calls a day"
        if cfg.run.coingecko_per_day or cfg.run.coingecko_trades_per_day else "") if x]
    if extra:
        print("also: " + " · ".join(extra))
    print("Memecoins can go to zero in seconds. Only trade what you can lose entirely.")
    last4 = summary["address"][-4:]
    typed = given if given is not None else input(f"type TRADE {last4} to start: ").strip()
    if typed not in (f"TRADE {last4}", last4):
        raise SystemExit("not confirmed, nothing traded")


def _variants(args) -> list[tuple[str, str, list[str]]]:
    """--compare file -> [(id, name, extra --set items)]. Without --compare: the one run."""
    if not getattr(args, "compare", None):
        return [("main", "", [])]
    import re
    import tomllib
    doc = tomllib.loads(Path(args.compare).read_text(encoding="utf-8"))
    out = []
    for r in doc.get("run", []):
        rid = str(r.get("id", ""))
        if not re.fullmatch(r"[a-z0-9][a-z0-9_]{0,31}", rid):
            raise SystemExit(f"--compare: run id {rid!r} must be lower-case letters, digits or _")
        chain = getattr(args, "chain", None) or "solana"
        state = f"state-{rid}" if chain == "solana" else f"state-{chain}-{rid}"
        prof = []
        if r.get("profile"):                           # a lane running a whole profile (real_next: real money's)
            from .profile import profile_sets
            prof = profile_sets(ROOT / str(r["profile"]))
            if any("reset_on_halt" in str(s) for s in r.get("set", [])):
                raise SystemExit(f"--compare: {rid} runs the real-money profile, which must stop exactly as real "
                                 "money would; risk.reset_on_halt is for the research lanes")
        out.append((rid, str(r.get("name") or rid), [f"live.state_dir={state}", *prof, *map(str, r.get("set", []))]))
    if not out or len({rid for rid, *_ in out}) != len(out):
        raise SystemExit("--compare needs [[run]] entries with unique ids")
    return out


async def _run(args, keypair=None) -> None:
    from .agents import Logger
    from .engine import Lane, run_lanes, run_sim
    from .report import write_report
    variants = _variants(args)
    cfgs = [_cfg(argparse.Namespace(**{**vars(args), "set": [*args.set, *extra]})) for _, _, extra in variants]
    cfg = cfgs[0]
    compare = bool(getattr(args, "compare", None))
    if compare and cfg.run.trade == "real":
        raise SystemExit("--compare is for dry runs and paper trading: several rule sets can't share one real wallet")
    if compare and cfg.run.feed != "live":
        raise SystemExit("--compare needs live market data (--trade dry-run, or --feed live)")
    if cfg.run.chain != "solana" and (cfg.run.trade != "paper" or cfg.run.feed != "live"):
        raise SystemExit(f"--chain {cfg.run.chain} is paper trading on live market data only (--trade paper --feed live): "
                         "the wallet, quotes and swaps are Solana's")
    executors: list = [None] * len(cfgs)
    if cfg.run.trade != "paper":
        from .agents.live_executor import LiveExecutor
        for i, c in enumerate(cfgs):
            executors[i] = LiveExecutor(c, keypair, mode=c.run.trade)
            summary = await executors[i].connect()
        print(json.dumps(summary, indent=2))
        if not summary["jupiter_key"]:
            print("note: no Jupiter API key (set JUPITER_API_KEY or `jup config set --api-key`), "
                  "so Jupiter is limited to ~0.5 requests/s")
        if cfg.run.trade == "real":
            from .profile import check_real
            bad = check_real(cfg, summary.get("start_equity"))
            if bad:
                raise SystemExit("real money refused: a protection is off or too loose (config/real_profile.toml, "
                                 "nightshift/profile.py):\n  - " + "\n  - ".join(bad))
            _confirm_real(summary, cfg, args.confirm)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    tag = cfg.run.feed if cfg.run.trade == "paper" else cfg.run.trade
    lanes = []
    for (rid, name, _), c, ex in zip(variants, cfgs, executors):
        if compare:
            log_path = Path(args.log_dir or ROOT / c.run.log_dir) / f"{rid}-{stamp}.jsonl"
        else:
            log_path = Path(args.log or ROOT / c.run.log_dir / f"{c.run.name}-{tag}-{stamp}.jsonl")
        picks = None
        if c.run.feed == "live":
            from .picks import Picks
            picks = Picks(Path(c.live.state_dir) / "picks.json")
        lanes.append(Lane(rid, name or c.run.name, c, Logger(log_path), ex, picks))
    server = None
    if args.serve:
        from .server import ServedRun, serve
        console_wallet = None
        if executors[0] is not None:
            from .wallet_console import ConsoleWallet
            console_wallet = ConsoleWallet(cfg)
        runs = [ServedRun(ln.id, ln.name, ln.logger, Path(ln.cfg.live.state_dir) if ln.executor is not None else None,
                          ln.picks) for ln in lanes]
        server = await serve(lanes[0].logger, port=args.port, wallet=console_wallet, runs=runs)
    stop = asyncio.Event()
    live_execs = [ex for ex in executors if ex is not None]

    def on_sigint():
        if not stop.is_set():
            stop.set()
            if cfg.live.on_stop == "flatten" and any(ex.positions for ex in live_execs):
                print("\nstopping: selling open positions first (Ctrl-C again to quit now; positions stay saved)")
            return
        for ex in live_execs:
            ex.save_state()
        for ln in lanes:
            ln.logger.close()
        os._exit(130)
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGINT, on_sigint)
    except (NotImplementedError, RuntimeError):
        pass
    awake = None
    if cfg.run.feed == "live" and cfg.run.keep_awake and sys.platform == "darwin":
        import shutil
        import subprocess
        if shutil.which("caffeinate"):
            # -i idle sleep, -s system sleep (on AC power); -w exits with us. A closed MacBook lid still sleeps.
            awake = subprocess.Popen(["caffeinate", "-i", "-s", "-w", str(os.getpid())])
            print("keeping this Mac awake while the bot runs (plugged in, lid open)")
    if cfg.run.feed == "live":
        print("live market data · " + {"paper": "PAPER fills", "dry-run": "DRY RUN (real quotes, nothing sent)",
                                       "real": "REAL ORDERS"}[cfg.run.trade]
              + (f" · {len(lanes)} rule sets side by side" if compare else "")
              + " · Ctrl-C to stop and write the morning report")
        all_stats = await run_lanes(lanes, stop, tape=Path(args.tape) if args.tape else None)
    else:
        all_stats = [await run_sim(cfg, lanes[0].logger)]
    for ln, stats in zip(lanes, all_stats):
        ln.logger.close()
        if ln.logger.path:
            md, csv_path = write_report(ln.logger.path)
            print(f"{ln.name}: " + json.dumps({k: v for k, v in stats.items() if k != "filter_reasons"}))
            print(f"log     {ln.logger.path}\nreport  {md}\ntrades  {csv_path}")
    if server:
        print("night finished; dashboard still up, Ctrl-C to quit")
        stop.clear()
        await stop.wait()
        server.close()


async def _serve(args) -> None:
    from .agents import Logger
    from .report import load
    from .server import serve
    logger = Logger(None)
    logger.events = load(args.log)
    server = await serve(logger, port=args.port)
    stop = asyncio.Event()
    try:
        asyncio.get_running_loop().add_signal_handler(signal.SIGINT, stop.set)
    except (NotImplementedError, RuntimeError):
        pass
    await stop.wait()
    server.close()


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="nightshift", description="six-agent, log-first memecoin trader")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run one night")
    r.add_argument("--config", help=f"TOML config (default {DEFAULT_CFG.relative_to(ROOT)}; "
                                    f"{LIVE_CFG.relative_to(ROOT)} with --trade dry-run|real)")
    r.add_argument("--feed", choices=["sim", "live"])
    r.add_argument("--chain", choices=["solana", "ethereum", "base", "bsc"],
                   help="live: the chain to watch (default solana). Other chains: paper trading only")
    r.add_argument("--trade", choices=["paper", "dry-run", "real"],
                   help="paper (default) · dry-run: wallet + real Jupiter quotes, nothing sent · real: real orders")
    r.add_argument("--confirm", help="skip the real-money prompt: pass 'TRADE <last 4 of the wallet address>'")
    r.add_argument("--seed", type=int)
    r.add_argument("--speed", type=float, help="sim only: N x real time (0 = as fast as possible)")
    r.add_argument("--hours", type=float, help="session length (live: 0 = until Ctrl-C)")
    r.add_argument("--balance", type=float)
    r.add_argument("--log")
    r.add_argument("--serve", action="store_true", help="serve the dashboard while running")
    r.add_argument("--port", type=int, default=8789, help="console port (8787 is the one console, tools/dryrun.sh)")
    r.add_argument("--tape", help="live: also record every poll's market snapshots to this JSONL file")
    r.add_argument("--compare", help="run several rule sets side by side on one market feed, from a TOML file of "
                                     "[[run]] entries (see config/compare.toml); dry-run or paper only")
    r.add_argument("--log-dir", help="with --compare: folder for each run's log, <id>-<time>.jsonl (default logs/)")
    r.add_argument("--set", action="append", default=[], metavar="SECTION.KEY=VALUE",
                   help="override a setting for this session, e.g. --set exec.volume_fade_exit=0 (repeatable)")

    s = sub.add_parser("serve", help="replay a log in the dashboard")
    s.add_argument("log")
    s.add_argument("--port", type=int, default=8789)

    rp = sub.add_parser("report", help="morning report from a log")
    rp.add_argument("log")

    m = sub.add_parser("montecarlo", help="compare presets over many simulated nights")
    m.add_argument("--presets", nargs="+", default=[str(ROOT / "config/nightshift.toml"), str(ROOT / "config/grok_clone.toml")])
    m.add_argument("--nights", type=int, default=200)
    m.add_argument("--workers", type=int)

    sub.add_parser("coingecko", help="your CoinGecko plan and this month's calls")
    lg = sub.add_parser("ledger", help="every closed trade across all sessions, one account ledger (CSV + summary)")
    lg.add_argument("--mode", choices=["real", "dry-run"], default="real")
    rk = sub.add_parser("risk", help="the account limits a restart can't reset: show them, or unlock the drawdown lock")
    rk.add_argument("--reset", action="store_true", help="unlock the drawdown lock and restart the high-water mark")

    sh = sub.add_parser("shell", help="the one console: every bot (real wallet, SOL, ETH, BASE, BNB) behind one page")
    sh.add_argument("--port", type=int, default=8787)

    pr = sub.add_parser("probe", help="fetch + parse live data for one token mint")
    pr.add_argument("mint")
    pr.add_argument("--chain", choices=["solana", "ethereum", "base", "bsc"], default="solana")

    rpl = sub.add_parser("replay", help="replay recorded live tapes through the engine (paper fills)")
    rpl.add_argument("tapes", nargs="+", help="JSONL tapes written by `run --tape`")
    rpl.add_argument("--config", help=f"TOML config (default {LIVE_CFG.relative_to(ROOT)})")
    rpl.add_argument("--set", action="append", default=[], metavar="SECTION.KEY=VALUE",
                     help="override a setting, e.g. --set exec.tp1_r=1.5 (repeatable)")
    rpl.add_argument("--balance", type=float, default=100.0)
    rpl.add_argument("--rugcheck", help="extra RugCheck cache JSON (default: <tape>.rugcheck.json next to each tape)")
    rpl.add_argument("--fetch-rugcheck", action="store_true",
                     help="first fetch safety data for liquid tokens the tapes saw but nobody checked")
    rpl.add_argument("--exploratory", action="store_true",
                     help="also use safety reports of unknown time (tapes before 29 Oct, and --fetch-rugcheck's): they "
                          "may be from after a decision, so the result can't count toward a gate")

    hs = sub.add_parser("hindsight", help="what happened to every token the bot bought, skipped or blocked")
    hs.add_argument("paths", nargs="*", default=[str(ROOT / "logs" / "dryrun")], help="log folders or files (default logs/dryrun)")
    hs.add_argument("--hours", type=float, default=48.0, help="decisions from the last N hours (default 48)")
    hs.add_argument("--out", help="write the report here (default logs/hindsight-<time>.md)")

    sc = sub.add_parser("scorecard", help="every gated paper lane against its pre-registered gate, one page")
    sc.add_argument("--out", help="write the page here (default logs/scorecard.md)")

    cl = sub.add_parser("calls", help="backtest the token calls in a Telegram chat export (result.json)")
    cl.add_argument("export", help="Telegram Desktop: Export chat history, format JSON")
    cl.add_argument("--latency-min", type=float, default=1.0, help="minutes from the post to our buy (default 1)")
    cl.add_argument("--tp", type=float, default=30.0, help="take profit %% (default 30)")
    cl.add_argument("--sl", type=float, default=15.0, help="stop %% (default 15)")
    cl.add_argument("--hold-min", type=float, default=60.0, help="max hold in minutes (default 60)")
    cl.add_argument("--cost", type=float, default=2.0, help="round-trip cost %% (default 2, measured)")
    cl.add_argument("--limit", type=int, default=200, help="newest N calls only (GeckoTerminal allows ~30 requests/min)")
    cl.add_argument("--out", help="also write every call's result to this JSON file")

    try:
        from . import selftest, wallet_cli
        wallet_cli.add_parser(sub)
        selftest.add_parser(sub)
    except ImportError:          # live dependencies not installed: everything else still works
        wallet_cli = None

    args = p.parse_args(argv)
    if args.cmd == "run":
        keypair = None
        if args.trade in ("dry-run", "real"):
            if wallet_cli is None:
                raise SystemExit("live trading needs: python3 -m venv .venv && .venv/bin/pip install -r requirements-live.txt")
            try:
                keypair = wallet_cli.unlock(_cfg(args))
            except wallet_cli.keystore.KeystoreError as e:
                raise SystemExit(str(e))
        asyncio.run(_run(args, keypair))
    elif args.cmd == "wallet":
        wallet_cli.run(_cfg(args), args)
    elif args.cmd == "selftest":
        cfg = _cfg(argparse.Namespace(**{**vars(args), "trade": "real" if args.real else "dry-run"}))
        if args.path:
            cfg.live.keystore = args.path
        try:
            keypair = wallet_cli.unlock(cfg)
        except wallet_cli.keystore.KeystoreError as e:
            raise SystemExit(str(e))
        raise SystemExit(0 if asyncio.run(selftest.run(cfg, keypair, args.real, args.usd)) else 1)
    elif args.cmd == "serve":
        asyncio.run(_serve(args))
    elif args.cmd == "report":
        from .report import write_report
        md, c = write_report(args.log)
        print(md.read_text())
        print(f"report {md}\ntrades {c}")
    elif args.cmd == "montecarlo":
        from .montecarlo import format_table, run
        res = run(args.presets, nights=args.nights, workers=args.workers)
        print(format_table(res))
    elif args.cmd == "replay":
        from .config import load_config
        from .replay import fetch_rugcheck, load_rug_cache, load_tape, parse_set, replay, rug_cache_path
        over = parse_set(args.set)
        over.setdefault("run", {})["start_balance"] = args.balance
        cfg = load_config(args.config or LIVE_CFG, {**over, "run": {**over["run"], "feed": "live"}})
        rug = load_rug_cache(args.tapes, args.rugcheck)
        if args.fetch_rugcheck:
            n = asyncio.run(fetch_rugcheck(args.tapes, cfg.scanner.min_liquidity_usd, rug,
                                       Path(args.rugcheck) if args.rugcheck else rug_cache_path(args.tapes[0])))
            print(f"fetched RugCheck data for {n} tokens")
        res = replay(cfg, [load_tape(t) for t in args.tapes], rug, point_in_time=not args.exploratory)
        if args.exploratory:
            print("exploratory: safety reports of unknown time were used; this result can't count toward a gate")
        trades = res.pop("trade_list")
        print(json.dumps(res, indent=2))
        for e in trades:
            print(f"  {e['clock']} {e['sym']:10s} {e['pnl_usd']:+7.2f} ({e['pnl_pct']:+6.2f}%) {e['held_min']:5.1f}m  "
                  f"{e['entry_reason'][:45]} -> {e['reason']}")
    elif args.cmd == "calls":
        from .calls import backtest, fmt_row, parse_export, summary
        from .feeds.http import RateLimitedClient
        calls = parse_export(Path(args.export))[-args.limit:]
        print(f"{len(calls)} Solana addresses posted · fetching price history (~{len(calls) * 2 / 25:.0f} min)")
        from .feeds.coingecko import Gecko
        rows = asyncio.run(backtest(calls, Gecko(300, RateLimitedClient(25)), args.latency_min, args.tp, args.sl, args.hold_min,
                                    args.cost, progress=lambda i, n, r: print(fmt_row(r), flush=True)))
        print("\n" + summary(rows, args.latency_min, args.tp, args.sl, args.hold_min, args.cost))
        if args.out:
            Path(args.out).write_text(json.dumps(rows, indent=1))
    elif args.cmd == "hindsight":
        from .hindsight import run as hindsight
        md, graded = asyncio.run(hindsight(args.paths, args.hours))
        from .daylimits import section
        md += "".join("\n" + "\n".join(section(p)) + "\n" for p in map(Path, args.paths) if p.is_dir())
        out = Path(args.out or ROOT / "logs" / f"hindsight-{time.strftime('%Y%m%d-%H%M')}.md")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
        print(md)
        print(f"{len(graded)} decisions graded · report {out}")
    elif args.cmd == "scorecard":
        from .scorecard import build
        md = build(ROOT)
        out = Path(args.out or ROOT / "logs" / "scorecard.md")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(md, encoding="utf-8")
        print(md)
        print(f"page {out}")
    elif args.cmd == "ledger":
        from .ledger import read, summary, write_csv
        d = read(args.mode)
        out = ROOT / "logs" / f"{args.mode}-ledger.csv"
        write_csv(d, out)
        print(summary(d))
        print(f"every trade: {out}")
    elif args.cmd == "risk":
        files = sorted((ROOT / "state").glob("risk-real-*.json"))
        if not files:
            raise SystemExit("no real-money risk record yet (state/risk-real-*.json): it starts with the next real session")
        for f in files:
            d = json.loads(f.read_text())
            print(f"{f.name}: day {d.get('day')} started at ${d.get('day_start', 0):.2f} · high ${d.get('high_water', 0):.2f} · "
                  f"first seen ${d.get('account_start', 0):.2f} · traded today: {len(d.get('traded', {}))} tokens")
            print(f"  locked: {d['locked']}" if d.get("locked") else "  not locked")
            if args.reset and d.get("locked"):
                if input("type RESET to unlock it (the high-water mark starts again from the current equity): ").strip() != "RESET":
                    raise SystemExit("not reset")
                from .agents.account import AccountRisk
                a = AccountRisk(f)
                a.reset_lock(a.state.get("last"))
                print(f"  unlocked · the high-water mark starts again at ${a.state.get('high_water', 0):.2f}")
    elif args.cmd == "coingecko":
        from .feeds.coingecko import usage
        u = asyncio.run(usage())
        if not u:
            raise SystemExit("no CoinGecko key: put it in ~/.config/nightshift/settings.json as \"coingecko_api_key\"")
        used, credit = u.get("current_total_monthly_calls", 0), u.get("monthly_call_credit", 0)
        day = int(time.strftime("%d"))
        print(f"{u.get('plan')} plan · {u.get('rate_limit_request_per_minute')} calls/min · {used:,} of {credit:,} calls used "
              f"this month ({u.get('current_remaining_monthly_calls', credit - used):,} left) · at this pace "
              f"~{used / max(day, 1) * 30:,.0f} by the month's end")
    elif args.cmd == "shell":
        from .shell import serve as serve_shell

        async def _shell():
            server = await serve_shell(args.port)
            async with server:
                await server.serve_forever()
        try:
            asyncio.run(_shell())
        except KeyboardInterrupt:
            pass
    elif args.cmd == "probe":
        from .feeds.live import LiveFeed
        print(json.dumps(asyncio.run(LiveFeed(chain=args.chain).probe(args.mint)), indent=2, default=str))


if __name__ == "__main__":
    sys.exit(main())
