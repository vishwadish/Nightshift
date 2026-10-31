"""The paper lanes: the real engine and the real-money profile's rules, paper fills, no wallet.

Each lane is an ordinary rule set from the engine's point of view. A mover is added as a "buy" pick, which the engine grades every
poll on the same rules as any other token (nightshift/picks.py), so no safety check is skipped: the mover list only decides which
tokens get looked at. What makes this safe is what's missing: no wallet, no keystore, no swap client. The executor here can only
fill on paper, and assert_paper refuses any config that says otherwise.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import asdict
from pathlib import Path

from ..agents import Logger
from ..agents.executor import PaperExecutor
from ..config import Config, load_config, parse_set
from ..engine import Lane
from ..feeds.http import RateLimitedClient
from ..feeds.live import RC, LiveFeed
from ..models import Position
from ..picks import Picks
from ..profile import profile_sets
from .config import ROOT, MoversCfg
from .holders import apply_adjusted, classify_holders, read_accounts

LANES = (("movers_signal", "Movers: profile as it is", "signal", False),
         ("movers_holders", "Movers: holders classified", "holders", True))
JUP_SETTINGS = Path("~/.config/jup/settings.json")


class PaperOnly(Exception):
    pass


def assert_paper(cfg: Config) -> None:
    if cfg.run.trade != "paper":
        raise PaperOnly(f"the movers experiment is paper only, and this config says run.trade={cfg.run.trade!r}")


def assert_paper_lane(ln: Lane) -> None:
    assert_paper(ln.cfg)
    if not isinstance(ln.executor, SavedPaperExecutor) or ln.executor.live or ln.executor.funded:
        raise PaperOnly(f"lane {ln.id}: only SavedPaperExecutor may fill orders here")


def paper_config(state_dir: Path | str) -> Config:
    """config/live.toml and the real-money profile, in paper mode, with nothing that spends paid API credits."""
    sets = [*profile_sets(), "run.trade=paper", "run.feed=live", "run.night_hours=0", "run.start_balance=100", f"live.state_dir={state_dir}",
            "live.on_stop=keep", "run.pumpportal=false", "run.chain_stream=false", "run.coingecko_per_day=0", "run.coingecko_trades_per_day=0",
            "telegram.channels=[]"]
    over: dict = {}
    for section, kv in parse_set(sets).items():
        over.setdefault(section, {}).update(kv)
    cfg = load_config(ROOT / "config" / "live.toml", over)
    assert_paper(cfg)
    return cfg


class SavedPaperExecutor(PaperExecutor):
    """Paper fills only, with open positions saved, so a restart picks them up rather than selling them at the last price."""
    live, funded, address = False, False, None

    def __init__(self, cfg, state_dir: Path | str, start_equity: float):
        super().__init__(cfg)
        self.state_path, self.start_equity = Path(state_dir) / "positions-paper-movers.json", start_equity
        if self.state_path.exists():
            rows = json.loads(self.state_path.read_text()).get("positions", [])
            self.positions = {p["id"]: Position(**p) for p in rows}
            self._next_id = max(self.positions, default=0) + 1

    def save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"saved": time.time(), "positions": [asdict(p) for p in self.positions.values()]}))
        os.replace(tmp, self.state_path)

    async def aenter(self, *a, **k):
        res = await super().aenter(*a, **k)
        self.save_state()
        return res

    async def aclose(self, *a, **k):
        res = await super().aclose(*a, **k)
        self.save_state()
        return res

    async def aclose_all(self, *a, **k):
        res = await super().aclose_all(*a, **k)
        self.save_state()
        return res

    async def reconcile(self, closed: float) -> dict:
        return {"paper": True}


class Reports:
    """RugCheck's full report, shared by the lanes and the monitor: one token costs one call per ttl, at a rate that leaves the
    running bot's RugCheck limit alone. It stands in for the feed's RugCheck client, and keeps the raw report for holders.py."""

    def __init__(self, per_minute: int = 6, ttl_s: float = 1800.0, http=None, clock=time.time):
        self.http, self.ttl_s, self.clock = http or RateLimitedClient(per_minute, none_on=(400, 404)), ttl_s, clock
        self.docs: dict[str, tuple[float, dict | None]] = {}

    async def get_json(self, url: str, retries: int = 0):
        hit = self.docs.get(url)
        if hit and self.clock() - hit[0] < self.ttl_s:
            return hit[1]
        doc = await self.http.get_json(url, retries=retries)
        self.docs[url] = (self.clock(), doc)
        return doc

    async def report(self, mint: str):
        return await self.get_json(f"{RC}/tokens/{mint}/report")


class HolderBook:
    """Who holds each token, worked out at most once per ttl. Without an answer: None, and everything reads the raw number."""

    def __init__(self, reports: Reports, rpc=None, ttl_s: float = 21600.0, clock=time.time):
        self.reports, self.rpc, self.ttl_s, self.clock = reports, rpc, ttl_s, clock
        self.views: dict[str, tuple[float, dict | None]] = {}

    async def view(self, mint: str) -> dict | None:
        hit = self.views.get(mint)
        if hit and self.clock() - hit[0] < self.ttl_s:
            return hit[1]
        try:
            doc = await self.reports.report(mint)
            accounts = None
            if self.rpc is not None and doc:
                try:
                    accounts = await read_accounts(self.rpc, [h.get("owner") for h in doc.get("topHolders") or []])
                except Exception:
                    accounts = None                # RugCheck's labels alone: nothing beyond them gets set aside
            view = classify_holders(doc, accounts)
        except Exception:
            view = None
        self.views[mint] = (self.clock(), view)
        return view


def _jupiter_key() -> str | None:
    """The same key the bot uses, read here so that chain/jupiter.py, which can sign swaps, is never loaded by this experiment."""
    if os.environ.get("JUPITER_API_KEY"):
        return os.environ["JUPITER_API_KEY"]
    try:
        return json.loads(Path(os.path.expanduser(str(JUP_SETTINGS))).read_text()).get("apiKey") or None
    except (OSError, ValueError, AttributeError):
        return None


class MoversFeed(LiveFeed):
    """The live feed for only the tokens this experiment follows: no discovery, no paid CoinGecko calls, its own low limits."""

    def __init__(self, reports: Reports, holders: HolderBook | None = None, adjust: bool = False):
        super().__init__(max_watch=60, rugcheck_ttl_s=reports.ttl_s)
        self.rc, self.holders, self.adjust = reports, holders, adjust
        self.ds_pairs = RateLimitedClient(30)
        key = _jupiter_key()
        self.jup = RateLimitedClient(30, headers={"x-api-key": key}) if key else None

    async def _discover(self, all_sources: bool = False) -> None:
        return None

    def use_coingecko(self, per_day: int, trades_per_day: int = 0) -> bool:
        return False

    async def enrich(self, s):
        s = await super().enrich(s)
        if self.adjust and self.holders is not None and not s.safety_error:
            view = await self.holders.view(s.mint)
            if view and view["owners_checked"]:
                apply_adjusted(s, view)
        return s


def build_lanes(cfg: MoversCfg, stamp: str, reports: Reports, holders: HolderBook) -> list[tuple[Lane, MoversFeed]]:
    """One feed per lane: only movers_holders' feed reads the adjusted holder number, and no other lane anywhere can."""
    out = []
    for lane_id, name, suffix, adjust in LANES:
        state = f"{cfg.state_path}-{suffix}"
        c = paper_config(state)
        ln = Lane(lane_id, name, c, Logger(cfg.log_path / f"{lane_id}-{stamp}.jsonl"), SavedPaperExecutor(c.exec, state, c.run.start_balance),
                  Picks(Path(state) / "picks.json"))
        assert_paper_lane(ln)
        out.append((ln, MoversFeed(reports, holders, adjust)))
    return out
