"""Jupiter Swap API v2: GET /order (quote + unsigned transaction) and POST /execute (Jupiter lands it).

  https://developers.jup.ag/docs/swap/order-and-execute
  Keyless works at ~0.5 req/s. For real use get a key at developers.jup.ag/portal and either
  export JUPITER_API_KEY, or store it the Jupiter-CLI way (`jup config set --api-key ...`), which
  writes ~/.config/jup/settings.json; we read it from there when the env var isn't set.

Prices come from Jupiter Price API v3 on the same host.
"""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from solders.message import to_bytes_versioned
from solders.transaction import VersionedTransaction

from ..feeds.http import ApiError, RateLimitedClient

API_KEY_ENV = "JUPITER_API_KEY"
JUP_CLI_SETTINGS = Path("~/.config/jup/settings.json")


class JupiterError(Exception):
    pass


def find_api_key(settings: Path = JUP_CLI_SETTINGS) -> tuple[str | None, str]:
    """(key, where it came from): $JUPITER_API_KEY first, then the Jupiter CLI's settings file."""
    if os.environ.get(API_KEY_ENV):
        return os.environ[API_KEY_ENV], f"${API_KEY_ENV}"
    path = Path(os.path.expanduser(str(settings)))
    try:
        key = json.loads(path.read_text()).get("apiKey")
    except (OSError, ValueError, AttributeError):
        return None, "none"
    return (key, f"jup CLI ({settings})") if key else (None, "none")


class Jupiter:
    def __init__(self, base_url: str = "https://api.jup.ag/swap/v2", per_minute: int = 0, api_key: str | None = None,
                 exclude_routers: tuple[str, ...] = ("jupiterz",)):
        """per_minute 0 = auto: 28 keyless (limit 30/min), 55 with a key (Free plan limit 60/min).
        Swap, Price and Token calls share that budget; /execute has its own (20-100 req/s).
        exclude_routers: JupiterZ (RFQ) orders are gasless, so the market maker is the fee payer and sign() refuses
        them; the self-test's JUP sell got one every time (29 Oct). Excluded, the same sell routes through Metis."""
        self.base = base_url.rstrip("/")
        self.exclude_routers = tuple(exclude_routers)
        host = urlsplit(self.base)
        self.price_url = f"{host.scheme}://{host.netloc}/price/v3"
        key, self.key_source = (api_key, "argument") if api_key else find_api_key()
        headers = {"x-api-key": key} if key else {}
        self.keyed = bool(key)
        self.http = RateLimitedClient(per_minute or (55 if key else 28), timeout=15, headers=headers)
        self.exec_http = RateLimitedClient(600, timeout=60, headers=headers)   # /execute has its own bucket

    async def order(self, input_mint: str, output_mint: str, amount: int, taker: str | None = None,
                    slippage_bps: int | None = None, priority_cap_lamports: int | None = None) -> dict:
        q = {"inputMint": input_mint, "outputMint": output_mint, "amount": str(int(amount))}
        if taker:
            q["taker"] = taker
        if slippage_bps is not None:
            q["slippageBps"] = int(slippage_bps)
        if priority_cap_lamports:
            q["priorityFeeLamports"] = int(priority_cap_lamports)
            q["broadcastFeeType"] = "maxCap"
        if self.exclude_routers:
            q["excludeRouters"] = ",".join(self.exclude_routers)
        try:
            o = await self.http.get_json(f"{self.base}/order?{urlencode(q)}", retries=2)
        except ApiError as e:
            msg = e.body.get("error") if isinstance(e.body, dict) else e.body
            raise JupiterError(f"order rejected ({e.status}): {msg}") from None
        if not o:
            raise JupiterError("no route")
        return o

    async def execute(self, signed_tx_b64: str, request_id: str) -> dict:
        try:
            return await self.exec_http.post_json(f"{self.base}/execute",
                                                  {"signedTransaction": signed_tx_b64, "requestId": request_id})
        except ApiError as e:
            return {"status": "Failed", "code": -e.status, "error": str(e.body)[:300]}

    async def prices(self, mints: list[str]) -> dict[str, float]:
        d = await self.http.get_json(f"{self.price_url}?ids={','.join(mints)}", retries=2) or {}
        return {m: float(v["usdPrice"]) for m, v in d.items() if isinstance(v, dict) and v.get("usdPrice")}


def order_problem(o: dict, taker: str | None) -> str | None:
    """Why an /order response can't be traded, or None."""
    if taker and not o.get("transaction"):
        code = o.get("errorCode")
        known = {1: "insufficient funds", 2: "not enough SOL for fees", 3: "below gasless minimum"}
        return f"{o.get('router', 'jupiter')}: {known.get(code, o.get('errorMessage') or o.get('error') or 'no transaction')}"
    if int(o.get("outAmount") or 0) <= 0:
        return "no route"
    return None


def price_impact_pct(o: dict) -> float:
    """Percentage points (v2 `priceImpact`; falls back to the deprecated fraction `priceImpactPct`)."""
    if o.get("priceImpact") is not None:
        return abs(float(o["priceImpact"]))
    return abs(float(o.get("priceImpactPct") or 0)) * 100


def network_fee_lamports(o: dict) -> int:
    return int(o.get("signatureFeeLamports") or 0) + int(o.get("prioritizationFeeLamports") or 0)


def sign(tx_b64: str, keypair, expect_fee_payer: str) -> str:
    """Sign an /order transaction with our key only, leaving other signer slots for /execute (RFQ makers).

    Refuses if our wallet isn't the fee payer or isn't a required signer at all.
    """
    tx = VersionedTransaction.from_bytes(base64.b64decode(tx_b64))
    msg = tx.message
    signers = list(msg.account_keys[: msg.header.num_required_signatures])
    me = keypair.pubkey()
    if not signers or str(signers[0]) != expect_fee_payer:
        raise JupiterError(f"refusing to sign: fee payer is {signers[0] if signers else 'missing'}, not this wallet")
    if me not in signers:
        raise JupiterError("refusing to sign: this wallet is not a signer of the transaction")
    sigs = list(tx.signatures)
    sigs[signers.index(me)] = keypair.sign_message(to_bytes_versioned(msg))
    return base64.b64encode(bytes(VersionedTransaction.populate(msg, sigs))).decode()
