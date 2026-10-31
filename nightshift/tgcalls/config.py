"""The experiment's settings (config/tgcalls.toml, which explains each one). None of them can turn on real money."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT = ROOT / "config" / "tgcalls.toml"


@dataclass
class TgCfg:
    channel: str = "faycalldegen"
    poll_seconds: float = 60.0
    backoff_max_seconds: float = 900.0
    backfill_pages: int = 40
    edit_grace_seconds: float = 600.0
    watch_hours: float = 24.0
    path_hours: float = 25.5
    price_every_s: float = 30.0
    max_watch: int = 60
    min_buyers_5m: int = 10
    max_top_buyer_pct: float = 30.0
    max_churn_pct: float = 50.0
    require_covered: bool = True
    min_liq_to_mcap_pct: float = 5.0
    max_drop_6h_pct: float = 30.0
    max_drop_12h_pct: float = 40.0
    max_drop_24h_pct: float = 50.0
    size_usd: float = 3.0
    network_fee_usd: float = 0.03
    max_roundtrip_loss_pct: float = 4.0
    bad_cost_multiplier: float = 2.0
    bad_cost_extra_pct: float = 2.0
    latencies_s: list = field(default_factory=lambda: [60, 300])
    paid_fallback_per_day: int = 30
    monthly_floor_pct: float = 30.0
    state_dir: str = "state-tgcalls"
    log_dir: str = "logs/tgcalls"
    tape_dir: str = "logs/dryrun"

    def _path(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else ROOT / p

    @property
    def state_path(self) -> Path:
        return self._path(self.state_dir)

    @property
    def log_path(self) -> Path:
        return self._path(self.log_dir)

    @property
    def tape_path(self) -> Path:
        return self._path(self.tape_dir)


def load_cfg(path: Path = DEFAULT) -> TgCfg:
    doc = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    flat = {k: v for section in doc.values() for k, v in section.items()}
    unknown = set(flat) - {f.name for f in fields(TgCfg)}
    if unknown:
        raise ValueError(f"{path}: unknown settings: {', '.join(sorted(unknown))}")
    return TgCfg(**flat)
