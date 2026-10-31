"""The experiment's settings (config/movers.toml, which explains each one). None of them can turn on real money."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT = ROOT / "config" / "movers.toml"


@dataclass
class MoversCfg:
    category: str = "solana-ecosystem"
    solana_pages: int = 1
    poll_minutes: float = 15.0
    global_pages: int = 4
    global_every_hours: float = 6.0
    top_n: int = 30
    min_volume_usd: float = 50_000.0
    min_gain_pct: float = 20.0
    rearm_hours: float = 24.0
    credits_per_day: int = 150
    tickers_per_day: int = 20
    monthly_floor_pct: float = 30.0
    cex_share_pct: float = 80.0
    delay_s: float = 60.0
    size_usd: float = 3.0
    price_every_s: float = 60.0
    run_lanes: bool = True
    max_priority: int = 20
    compare_lanes: list = field(default_factory=lambda: ["real_next", "main", "router"])
    state_dir: str = "state-movers"
    log_dir: str = "logs/movers"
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


def load_cfg(path: Path = DEFAULT) -> MoversCfg:
    doc = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    flat = {k: v for section in doc.values() for k, v in section.items()}
    unknown = set(flat) - {f.name for f in fields(MoversCfg)}
    if unknown:
        raise ValueError(f"{path}: unknown settings: {', '.join(sorted(unknown))}")
    return MoversCfg(**flat)
