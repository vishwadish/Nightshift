"""Who the largest holders really are.

The live rule reads RugCheck's raw top-10 share, leaving out only liquidity pools. For an established token that can mean tokens
sitting in a vesting contract, a bridge or an exchange. BIRB on 30 Oct: "top 10 wallets hold 89%", of which 71.5% sat in six accounts
of one vesting program. This works out what's left once those are set aside. It's used only by the movers_holders paper lane and
the report: the 30% rule itself, and every other lane, read the raw number.

A kind is only as good as its evidence, and each row says what that was. What can't be pinned down stays counted, on purpose.
  pool      RugCheck's market accounts or AMM labels. Set aside
  burn      the incinerator. Set aside
  vesting   RugCheck's LOCKER label, or a known vesting program owns it. Set aside, but it can unlock: shown separately
  bridge    a bridge's custody. Set aside
  exchange  likely: an ordinary wallet with over 100,000 SOL. Set aside
  treasury  owned by Squads, or a wallet no one holds a key to (off curve): a multisig, escrow or similar. Counted: it can sell
  program   owned by a program we don't recognise. Counted
  insider   RugCheck's insider flag or its creator label. Counted
  holder    an ordinary wallet. Counted
"""
from __future__ import annotations

import hashlib

from ..calls import B58
from ..feeds.live import parse_rugcheck

BURN = {"1nc1nerator11111111111111111111111111111111"}
SYSTEM = "11111111111111111111111111111111"
VESTING = {
    # developers.streamflow.finance/docs/resources/program-ids
    "strmRqUCoQUgGUan5YhzUZa6KqdzwX5L6FpUxfmKg5m": "Streamflow", "strmdbLr6w7QNmsiEXyFwWg3VSfg1GiELgU27P8aCGw": "Streamflow",
    "strn1sS2qKxs7SgJ1xx4trPKSWdqxFim6HFG9ETXiCL": "Streamflow", "aSTRM2NKoKxNnkmLWk9sz3k74gKBk9t7bpPrTGxMszH": "Streamflow",
    "LocpQgucEQHbqNABEYvBvwoxCPsSbG91A1QaQhQQqjn": "Jupiter Lock (address from a third-party listing)",
    "magnaSHyv8zzKJJmr8NSz5JXmtdGDTTFPEADmvNAwbj": "Magna (inferred from the address; not confirmed by an official list)",
}
SQUADS = {"SQDS4ep65T869zMMBKyuUq6aD6EgTu8psMjkvj52pCf": "Squads v4"}      # docs.squads.so
# wormhole.com/docs/reference/contract-addresses: the programs, and the wallet that holds locked tokens (the token bridge's
# "custody_signer" address, worked out in tests/test_movers.py)
BRIDGES = {"wormDTUJ6AWPNvk59vGQbDvGJmqbDTdgWgAqcLBCgUb": "Wormhole", "worm2ZoG2kUd4vFXhvjh93UUH596ayRfgQ2MgjNMTth": "Wormhole",
           "GugU1tP7doLeTw9hQP51xRJyS8Da1fWxuiy2rVrnMD2m": "Wormhole"}
EXCHANGE_SOL = 100_000.0
SET_ASIDE = {"pool", "burn", "vesting", "bridge", "exchange"}
# RugCheck's danger flags that only restate raw concentration: they go when the concentration is measured properly
CONCENTRATION_FLAGS = {"top 10 holders high ownership", "high ownership", "single holder ownership"}


def _decode(addr: str) -> bytes | None:
    n = 0
    for ch in addr:
        i = B58.find(ch)
        if i < 0:
            return None
        n = n * 58 + i
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    raw = b"\0" * (len(addr) - len(addr.lstrip("1"))) + raw
    return raw if len(raw) == 32 else None


def _encode(raw: bytes) -> str:
    n, out = int.from_bytes(raw, "big"), ""
    while n:
        n, r = divmod(n, 58)
        out = B58[r] + out
    return "1" * (len(raw) - len(raw.lstrip(b"\0"))) + out


def _on_curve_bytes(raw: bytes) -> bool:
    p = 2 ** 255 - 19
    y, sign = int.from_bytes(raw, "little") & (2 ** 255 - 1), raw[31] >> 7
    if y >= p:
        return False
    d = -121665 * pow(121666, p - 2, p) % p
    x2 = (y * y - 1) * pow(d * y * y + 1, p - 2, p) % p
    if x2 == 0:
        return sign == 0
    x = pow(x2, (p + 3) // 8, p)
    return (x * x - x2) % p == 0 or (x * x + x2) % p == 0


def on_curve(addr: str) -> bool | None:
    """Does a private key exist for this address? Off the ed25519 curve, no: only a program can move what it holds. None = not an address."""
    raw = _decode(addr)
    return None if raw is None else _on_curve_bytes(raw)


def program_address(seeds: list[bytes], program: str) -> str:
    """Solana's find_program_address: the address a program controls for these seeds."""
    pid = _decode(program)
    for bump in range(255, -1, -1):
        h = hashlib.sha256(b"".join(seeds) + bytes([bump]) + pid + b"ProgramDerivedAddress").digest()
        if not _on_curve_bytes(h):
            return _encode(h)
    raise ValueError("no program address")


def _kind(owner: str, addr: str, h: dict, pools: set, known: dict, acct, checked: bool) -> tuple[str, str]:
    label = known.get(owner) or known.get(addr) or {}
    t, name = str(label.get("type") or "").upper(), label.get("name")
    if owner in BURN:
        return "burn", "the incinerator"
    if owner in pools or addr in pools or t == "AMM":
        return "pool", name or "RugCheck market account"
    if t == "LOCKER":
        return "vesting", f"RugCheck: {name}"
    if owner in BRIDGES:
        return "bridge", f"{BRIDGES[owner]} custody"
    if h.get("insider") or t == "CREATOR":
        return "insider", f"RugCheck: {name or 'insider flag'}"
    if not checked:
        return "holder", "on-chain owner not checked"
    program = (acct or {}).get("program")
    if program in VESTING:
        return "vesting", f"owned by {VESTING[program]}"
    if program in BRIDGES:
        return "bridge", f"owned by {BRIDGES[program]}"
    if program in SQUADS:
        return "treasury", f"owned by {SQUADS[program]}"
    if program and program != SYSTEM:
        return "program", f"owned by program {program[:12]}…"
    if on_curve(owner) is False:
        return "treasury", "no private key exists for it: a multisig, escrow or similar"
    if acct and acct.get("sol", 0) >= EXCHANGE_SOL:
        return "exchange", f"likely: holds {acct['sol']:,.0f} SOL"
    return "holder", "an ordinary wallet"


def classify_holders(report: dict | None, accounts: dict | None = None) -> dict | None:
    """RugCheck's report plus each owner's account ({owner: {"program", "sol"} or None}, from read_accounts) -> the raw share
    the live rule reads, the share once SET_ASIDE is left out, and each holder's kind and evidence."""
    d = report or {}
    if not d.get("topHolders"):
        return None
    pools = set()
    for m in d.get("markets") or []:
        for k in ("pubkey", "liquidityA", "liquidityB", "liquidityAAccount", "liquidityBAccount"):
            v = m.get(k)
            if isinstance(v, str):
                pools.add(v)
            elif isinstance(v, dict) and v.get("owner"):
                pools.add(v["owner"])
    known, rows = d.get("knownAccounts") or {}, []
    for h in d["topHolders"]:
        owner, addr = h.get("owner") or "", h.get("address") or ""
        acct = (accounts or {}).get(owner)
        kind, why = _kind(owner, addr, h, pools, known, acct, accounts is not None)
        rows.append({"owner": owner, "pct": round(float(h.get("pct") or 0), 3), "kind": kind, "why": why})
    counted = [r for r in rows if r["kind"] not in SET_ASIDE]
    by_kind: dict[str, float] = {}
    for r in rows:
        by_kind[r["kind"]] = round(by_kind.get(r["kind"], 0.0) + r["pct"], 2)
    return {"raw_pct": parse_rugcheck(d).get("top10_pct"), "adjusted_pct": round(sum(r["pct"] for r in counted[:10]), 2), "by_kind": by_kind,
            "rows": rows, "listed": len(rows), "owners_checked": accounts is not None}


async def read_accounts(rpc, owners: list[str]) -> dict:
    """Each owner's program and SOL balance. Read only: one getMultipleAccounts."""
    owners = list(dict.fromkeys(o for o in owners if o))[:100]
    res = await rpc.call("getMultipleAccounts", [owners, {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}])
    rows = (res or {}).get("value") or []
    return {o: ({"program": a.get("owner"), "sol": (a.get("lamports") or 0) / 1e9} if a else None) for o, a in zip(owners, rows)}


def apply_adjusted(s, view: dict) -> None:
    """The movers_holders lane only: the top-10 share with SET_ASIDE left out, and without the flags that restated the raw one.
    The 30% limit, the RugCheck score, insider networks and every other check still apply."""
    s.top10_pct = view["adjusted_pct"]
    s.danger_flags = [f for f in s.danger_flags if str(f).lower() not in CONCENTRATION_FLAGS]
