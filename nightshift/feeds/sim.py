"""Seeded memecoin market simulator.

This is NOT a model of any real market. It exists to exercise the pipeline end to end and
to compare policies (sizing, stops, filters) under the same, stated assumptions:

* New pairs launch as a Poisson process (~0.6/min). Most are "shady" (55%).
* Each token has a hidden fate: rug / pump-then-fade / dud / runner. Shady tokens rug far
  more often. 20% of shady tokens are "disguised" and look clean to every safety check.
* Observable red flags (dev wallet %, LP lock, authorities, top-10 concentration, dev
  selling) are drawn from the token's type, so a rug check helps but can't catch everything.
* Price is a regime-switching random walk; pool liquidity follows x*y=k (liq ∝ √price);
  volume and buy share rise during pumps, so volume spikes carry some (not much) signal.
* A rug pulls 90-98% of liquidity in one tick. You cannot exit before it happens.
"""
from __future__ import annotations

import math
import random
from collections import deque
from dataclasses import dataclass, field

from ..models import Snapshot

_ONSET = ["FL", "GL", "H", "K", "Y", "Z", "BL", "FR", "SN", "GR", "W", "M", "D", "PL", "SQ", "CH", "SP", "TR", "B", "N", "R", "J"]
_VOWEL = ["O", "U", "A", "I", "E", "OO", "AU"]
_CODA = ["MP", "RP", "NK", "PPO", "PPU", "TH", "ZY", "MPY", "BZ", "TIX", "SH", "ZZO", "LLO", "FFL", "RB", "NGO", "NKR", "X", "LT", "RG", "BBY", "DGE"]


# what the simulated market doesn't model (RugCheck's own verdicts): not unknown, just not part of the simulation
SIM_NA = ("rugcheck score", "insiders", "rugged", "holders")


@dataclass
class _Phase:
    until_min: float
    drift: float        # log-return per minute
    vol: float          # log-return std per sqrt(minute)
    turnover: float     # volume per minute as a fraction of liquidity
    flow: float         # buy-share bias


@dataclass
class SimToken:
    sym: str
    mint: str
    born: float
    shady: bool
    fate: str
    price: float
    liq0: float
    p0: float
    phases: list[_Phase]
    rug_at_min: float | None
    dev_sells: bool
    # observables
    lp_locked_pct: float
    lp_lock_days: float
    dev_wallet_pct: float
    mint_revoked: bool
    freeze_revoked: bool
    top10_pct: float
    ticket: float
    liq_mult: float = 1.0
    dead: bool = False
    rugged: bool = False
    tape: deque = field(default_factory=deque)       # (t, vol, buys, sells)
    sum1h: list = field(default_factory=lambda: [0.0, 0, 0])

    def phase(self, age_min: float) -> _Phase:
        for ph in self.phases:
            if age_min < ph.until_min:
                return ph
        return self.phases[-1]


class SimMarket:
    def __init__(self, seed: int = 7, tick_seconds: float = 30.0, spawn_per_min: float = 0.6):
        self.rng = random.Random(seed)
        self.tick = tick_seconds
        self.spawn_per_min = spawn_per_min
        self.tokens: dict[str, SimToken] = {}
        self._syms: set[str] = set()
        self.fates: dict[str, str] = {}
        self._n = 0

    # ---------------------------------------------------------------- spawning
    def _symbol(self) -> str:
        r = self.rng
        for _ in range(50):
            s = (r.choice(_ONSET) + r.choice(_VOWEL) + r.choice(_CODA))[:7]
            if r.random() < 0.08:
                s = s[:6] + str(r.randint(2, 9))
            if s not in self._syms:
                self._syms.add(s)
                return "$" + s
        return f"$TKN{self._n}"

    def _spawn(self, t: float) -> SimToken:
        r = self.rng
        self._n += 1
        shady = r.random() < 0.55
        disguised = shady and r.random() < 0.20
        looks_clean = (not shady) or disguised

        if shady:
            fate = r.choices(["rug", "fade", "dud", "runner"], [0.55, 0.30, 0.12, 0.03])[0]
        else:
            fate = r.choices(["rug", "fade", "dud", "runner"], [0.08, 0.45, 0.35, 0.12])[0]

        if looks_clean:
            dev = r.uniform(0.5, 5.0)
            lp = r.uniform(85, 100)
            lock = r.choice([30, 90, 120, 365, 9999])
            mint_ok, freeze_ok = r.random() < 0.99, r.random() < 0.99
            top10 = r.uniform(10, 32)
        else:
            dev = r.uniform(8, 40) if r.random() < 0.65 else r.uniform(1, 6)
            lp = r.choices([0.0, r.uniform(10, 60), r.uniform(80, 100)], [0.35, 0.25, 0.40])[0]
            lock = r.choices([2 / 24, 1, 7, 30, 90, 365], [0.3, 0.2, 0.2, 0.1, 0.1, 0.1])[0] if lp > 0 else 0.0
            mint_ok, freeze_ok = r.random() < 0.7, r.random() < 0.8
            top10 = r.uniform(25, 70)

        liq = min(max(r.lognormvariate(math.log(18_000), 0.8), 3_000), 600_000)
        price = 10 ** r.uniform(-6, -2)
        launch = r.uniform(3, 15)
        phases = [_Phase(launch, r.gauss(-0.002, 0.008), 0.05, r.uniform(0.04, 0.10), 0.0)]
        rug_at = None
        end = launch

        def add(dur, drift, vol, turnover, flow):
            nonlocal end
            end += dur
            phases.append(_Phase(end, drift, vol, turnover, flow))

        def leg(jump_lo, jump_hi, grind_lo, grind_hi, grind_drift_lo, grind_drift_hi):
            # A pump is mostly one burst of 30-60 s (the burst is what makes the volume spike
            # visible, so by the time a poller sees it, it's largely done). Snipers then sell
            # into the followers for a few minutes, and price chops while early buyers distribute.
            jd = r.uniform(0.5, 1.0)
            add(jd, r.uniform(jump_lo, jump_hi) / jd, 0.05, r.uniform(0.15, 0.30), 0.20)
            add(r.uniform(2, 8), r.uniform(-0.015, -0.004), 0.045, r.uniform(0.06, 0.10), -0.08)
            add(r.uniform(grind_lo, grind_hi), r.uniform(grind_drift_lo, grind_drift_hi), 0.04,
                r.uniform(0.03, 0.06), 0.0)

        if fate == "runner":
            for _ in range(r.randint(2, 5)):
                leg(0.15, 0.45, 10, 30, -0.001, 0.006)
            add(10_000, r.uniform(-0.008, -0.003), 0.03, 0.01, -0.05)
        elif fate == "fade":
            leg(0.10, 0.35, 5, 20, -0.006, 0.001)
            add(10_000, r.uniform(-0.012, -0.003), 0.03, r.uniform(0.008, 0.02), -0.06)
        elif fate == "dud":
            add(10_000, r.uniform(-0.006, 0.0), 0.02, r.uniform(0.003, 0.012), -0.02)
        else:  # rug: pump to attract buyers, pull while they're still holding
            first_jump_end = end + 1.0
            for _ in range(r.randint(1, 2)):
                leg(0.10, 0.40, 5, 20, -0.003, 0.003)
            rug_at = first_jump_end + r.uniform(2, 30)
            add(10_000, r.uniform(-0.004, 0.004), 0.03, r.uniform(0.02, 0.06), 0.0)

        tok = SimToken(
            sym=self._symbol(), mint=f"SIM{self._n:05d}", born=t, shady=shady, fate=fate,
            price=price, liq0=liq, p0=price, phases=phases, rug_at_min=rug_at,
            dev_sells=(fate == "rug" and r.random() < 0.5) or (shady and fate == "fade" and r.random() < 0.3),
            lp_locked_pct=lp, lp_lock_days=lock, dev_wallet_pct=dev, mint_revoked=mint_ok,
            freeze_revoked=freeze_ok, top10_pct=top10, ticket=r.uniform(40, 200),
        )
        self.tokens[tok.mint] = tok
        self.fates[tok.mint] = tok.fate
        return tok

    # ---------------------------------------------------------------- dynamics
    def _liquidity(self, tok: SimToken) -> float:
        return tok.liq0 * math.sqrt(tok.price / tok.p0) * tok.liq_mult

    def _dev_sold_15m(self, tok: SimToken, age_min: float) -> float:
        if not tok.dev_sells:
            return 0.0
        if tok.fate == "rug" and tok.rug_at_min is not None:
            lead = tok.rug_at_min - age_min
            return 0.0 if lead > 12 else min(60.0, (12 - max(lead, 0)) * 4.5)
        # shady fade: dev dumps during the fade
        fade_start = tok.phases[1].until_min if len(tok.phases) > 1 else 20
        return 0.0 if age_min < fade_start else min(40.0, (age_min - fade_start) * 2.0)

    def _advance(self, tok: SimToken, t: float) -> None:
        r = self.rng
        dt = self.tick / 60.0
        age = (t - tok.born) / 60.0
        ph = tok.phase(age)
        ret = ph.drift * dt + ph.vol * math.sqrt(dt) * r.gauss(0, 1)

        if tok.rug_at_min is not None and not tok.rugged and age >= tok.rug_at_min:
            tok.rugged = True
            ret = math.log(r.uniform(0.02, 0.12))
            tok.liq_mult *= r.uniform(0.02, 0.10)
        tok.price *= math.exp(ret)

        liq = self._liquidity(tok)
        surge = 1 + 15 * max(ret, 0) + 5 * max(-ret, 0)
        vol = liq * ph.turnover * dt * surge * r.lognormvariate(0, 0.5)
        if tok.rugged:
            vol *= 0.1
        n = max(int(vol / tok.ticket), 0)
        share = min(max(0.5 + ph.flow + 4 * ret + r.gauss(0, 0.06), 0.1), 0.92)
        buys = min(max(round(n * share + r.gauss(0, math.sqrt(n * share * (1 - share)))), 0), n)
        sells = n - buys

        tok.tape.append((t, vol, buys, sells))
        tok.sum1h[0] += vol
        tok.sum1h[1] += buys
        tok.sum1h[2] += sells
        while tok.tape and t - tok.tape[0][0] >= 3600:
            _, v, b, s = tok.tape.popleft()
            tok.sum1h[0] -= v
            tok.sum1h[1] -= b
            tok.sum1h[2] -= s

        if liq < 1_500 or age > 360 or (tok.rugged and age > tok.rug_at_min + 15):
            tok.dead = True

    def _snapshot(self, tok: SimToken, t: float) -> Snapshot:
        v5 = b5 = s5 = 0
        for tt, v, b, s in reversed(tok.tape):
            if t - tt >= 300:
                break
            v5 += v
            b5 += b
            s5 += s
        age = (t - tok.born) / 60.0
        return Snapshot(
            sym=tok.sym, mint=tok.mint, pair=f"PAIR{tok.mint[3:]}", t=t, price=tok.price,
            liquidity_usd=self._liquidity(tok), vol_5m=v5, vol_1h=max(tok.sum1h[0], 0.0),
            buys_5m=b5, sells_5m=s5, age_min=age,
            lp_locked_pct=tok.lp_locked_pct, lp_lock_days=tok.lp_lock_days,
            dev_wallet_pct=tok.dev_wallet_pct, dev_sold_pct_15m=self._dev_sold_15m(tok, age),
            top10_pct=tok.top10_pct, mint_revoked=tok.mint_revoked, freeze_revoked=tok.freeze_revoked,
            na_checks=list(SIM_NA),
        )

    async def step(self, t: float) -> list[Snapshot]:
        return self.step_sync(t)

    def step_sync(self, t: float) -> list[Snapshot]:
        lam = self.spawn_per_min * self.tick / 60.0
        # Poisson arrivals this tick
        k, p, L = 0, 1.0, math.exp(-lam)
        while True:
            p *= self.rng.random()
            if p <= L:
                break
            k += 1
        for _ in range(k):
            self._spawn(t)

        snaps = []
        for mint in list(self.tokens):
            tok = self.tokens[mint]
            self._advance(tok, t)
            if tok.dead:
                del self.tokens[mint]
                continue
            snaps.append(self._snapshot(tok, t))
        return snaps

    def fate_of(self, mint: str) -> str | None:
        return self.fates.get(mint)
