"""`nightshift wallet ...`: the bot's own wallet.

  wallet new                          create a fresh wallet (recommended), encrypted with your passphrase
  wallet import                       import one account's private key (hidden prompt; never a seed phrase)
  wallet address                      show the address (no passphrase needed)
  wallet balance                      SOL + every token, with USD values
  wallet receive [--amount X --token USDC] [--watch]
                                      address + Solana Pay link; --watch prints deposits as they land
  wallet send <to> <amount|max> [--token SOL|USDC|USDT|<mint>]
                                      build, simulate, show, confirm, then sign and send
  wallet export                       print the private key (to import the wallet into Phantom)
"""
from __future__ import annotations

import asyncio
import getpass
import os
import sys
from urllib.parse import urlencode

from .chain import keystore, spl
from .chain.jupiter import Jupiter
from .chain.rpc import LAMPORTS, Rpc, rpc_url
from .config import Config


def passphrase(confirm: bool = False) -> str:
    env = os.environ.get(keystore.PASSPHRASE_ENV)
    if env and not confirm:
        return env
    p = getpass.getpass("wallet passphrase: ")
    if confirm:
        keystore.check_passphrase(p)
        if getpass.getpass("repeat passphrase: ") != p:
            raise SystemExit("passphrases don't match")
    return p


def unlock(cfg: Config):
    return keystore.load(cfg.live.keystore, passphrase())


def _rpc(cfg: Config) -> Rpc:
    return Rpc(rpc_url(cfg.live.rpc_url), cfg.live.rpc_rpm)


def _new(cfg: Config, args) -> None:
    from solders.keypair import Keypair
    path = keystore.default_path(args.path or cfg.live.keystore)
    if path.exists():
        raise SystemExit(f"{path} already exists. Use `wallet address` to see it, or --path for a second wallet.")
    print("Choose a passphrase (12+ characters). It encrypts the key on this machine; without it the file is useless.")
    addr = keystore.save(path, Keypair(), passphrase(confirm=True))
    print(f"\nnew bot wallet  {addr}\nsaved to        {path} (encrypted, readable only by you)\n")
    print("Next: send it a little SOL for fees (0.05-0.1) and the USDC you're willing to lose, then run\n"
          "  wallet balance\nBack up the wallet file AND the passphrase somewhere safe; you need both.")


def _import(cfg: Config, args) -> None:
    path = keystore.default_path(args.path or cfg.live.keystore)
    if path.exists():
        raise SystemExit(f"{path} already exists; use --path to import into a different file")
    print("Paste the private key of ONE account (Phantom: Settings > Manage Accounts > <account> > Show Private Key).\n"
          "Input is hidden. Use a dedicated trading account, not the one holding your savings.")
    kp = keystore.parse_secret(getpass.getpass("private key: "))
    addr = keystore.save(path, kp, passphrase(confirm=True), label="imported")
    print(f"\nimported  {addr}\nsaved to  {path} (encrypted)")


def _address(cfg: Config, args) -> None:
    addr = keystore.address(args.path or cfg.live.keystore)
    print(f"{addr}\nsolana:{addr}\nhttps://solscan.io/account/{addr}")


async def _holdings(cfg: Config, addr: str) -> tuple[int, list[dict], dict[str, float]]:
    rpc = _rpc(cfg)
    lamports = await rpc.balance(addr)
    toks = [a for a in await rpc.token_accounts(addr) if a["raw"] > 0]
    try:
        prices = await Jupiter(cfg.live.jupiter_url, cfg.live.jupiter_rpm).prices(
            [spl.SOL_MINT] + sorted({a["mint"] for a in toks})[:49])
    except Exception:
        prices = {}
    return lamports, toks, prices


def _balance(cfg: Config, args) -> None:
    addr = keystore.address(args.path or cfg.live.keystore)
    lamports, toks, prices = asyncio.run(_holdings(cfg, addr))
    names = {m: s for s, (m, _) in spl.KNOWN.items()}
    sol_usd = prices.get(spl.SOL_MINT, 0)
    total = lamports / LAMPORTS * sol_usd
    print(f"wallet {addr}\n")
    print(f"  {'SOL':<12} {lamports / LAMPORTS:>18,.6f}   ${lamports / LAMPORTS * sol_usd:>10,.2f}")
    for a in sorted(toks, key=lambda a: -a["ui"] * prices.get(a["mint"], 0)):
        usd = a["ui"] * prices.get(a["mint"], 0)
        total += usd
        name = names.get(a["mint"], a["mint"][:4] + "…" + a["mint"][-4:])
        print(f"  {name:<12} {a['ui']:>18,.6f}   {'$' + format(usd, ',.2f') if a['mint'] in prices else 'no price':>11}")
    print(f"\n  total ≈ ${total:,.2f}")
    if lamports < cfg.live.sol_reserve * LAMPORTS:
        print(f"\n  note: below the {cfg.live.sol_reserve:g} SOL fee reserve; the bot won't open trades")


def _receive(cfg: Config, args) -> None:
    addr = keystore.address(args.path or cfg.live.keystore)
    q = {}
    if args.amount:
        q["amount"] = args.amount
    if args.token and args.token.upper() != "SOL":
        q["spl-token"] = spl.KNOWN[args.token.upper()][0] if args.token.upper() in spl.KNOWN else args.token
    print(f"send to   {addr}\npay link  solana:{addr}{'?' + urlencode(q) if q else ''}")
    print("Only send Solana-network assets here (SOL, USDC on Solana, SPL tokens).")
    if args.watch:
        print("\nwatching for deposits, Ctrl-C to stop")
        try:
            asyncio.run(_watch(cfg, addr))
        except KeyboardInterrupt:
            pass


async def _watch(cfg: Config, addr: str) -> None:
    rpc = _rpc(cfg)
    names = {m: s for s, (m, _) in spl.KNOWN.items()}

    async def snap():
        out = {"SOL": await rpc.balance(addr) / LAMPORTS}
        for a in await rpc.token_accounts(addr):
            key = names.get(a["mint"], a["mint"][:4] + "…")
            out[key] = out.get(key, 0) + a["ui"]
        return out
    last = await snap()
    while True:
        await asyncio.sleep(10)
        now = await snap()
        for k in sorted(set(now) | set(last)):
            d = now.get(k, 0) - last.get(k, 0)
            if abs(d) > 1e-9:
                print(f"  {'received' if d > 0 else 'sent'} {abs(d):,.6f} {k}  (balance {now.get(k, 0):,.6f})")
        last = now


def _send(cfg: Config, args) -> None:
    from .chain import transfer
    addr = keystore.address(args.path or cfg.live.keystore)

    async def build():
        rpc = _rpc(cfg)
        return await transfer.simulate(rpc, addr, await transfer.plan(rpc, addr, args.to, args.amount, args.token))
    try:
        plan = asyncio.run(build())
    except transfer.SendError as e:
        raise SystemExit(f"not sent: {e}")
    print(f"from     {addr}\n{plan.summary()}\n")
    print("Check the recipient address character by character (clipboard malware swaps addresses).")
    typed = input("type the first 4 characters of the recipient address to send, anything else cancels: ").strip()
    if typed != plan.to[:4]:
        raise SystemExit("cancelled, nothing sent")
    kp = unlock(cfg)
    if str(kp.pubkey()) != addr:
        raise SystemExit("keystore mismatch")
    try:
        sig = asyncio.run(transfer.execute(_rpc(cfg), kp, plan))
    except Exception as e:
        raise SystemExit(f"send failed: {e}")
    print(f"sent ✓  https://solscan.io/tx/{sig}")


def _export(cfg: Config, args) -> None:
    path = args.path or cfg.live.keystore
    print("This prints the wallet's private key. Anyone who sees it can take everything in the wallet.\n"
          "Only do this to import the wallet into Phantom/Solflare yourself. Never paste it into a site, bot or chat.")
    if input("type SHOW to continue: ").strip() != "SHOW":
        raise SystemExit("cancelled")
    kp = keystore.load(path, passphrase())
    sys.stdout.write(f"{kp}\n")


def add_parser(sub) -> None:
    w = sub.add_parser("wallet", help="the bot wallet: new, import, address, balance, receive, send, export")
    w.add_argument("--config", help="TOML config (for [live] keystore / rpc_url)")
    w.add_argument("--path", help="keystore file (default from [live] keystore)")
    ws = w.add_subparsers(dest="wcmd", required=True)
    ws.add_parser("new", help="create a fresh encrypted wallet")
    ws.add_parser("import", help="import one account's private key")
    ws.add_parser("address", help="show the address")
    ws.add_parser("balance", help="SOL and token balances")
    r = ws.add_parser("receive", help="address, Solana Pay link, watch for deposits")
    r.add_argument("--amount")
    r.add_argument("--token", default="SOL")
    r.add_argument("--watch", action="store_true")
    s = ws.add_parser("send", help="send SOL or a token")
    s.add_argument("to")
    s.add_argument("amount", help="number or 'max'")
    s.add_argument("--token", default="SOL", help="SOL, USDC, USDT or a mint address")
    ws.add_parser("export", help="print the private key (to import into a wallet app)")


def run(cfg: Config, args) -> None:
    fn = {"new": _new, "import": _import, "address": _address, "balance": _balance,
          "receive": _receive, "send": _send, "export": _export}[args.wcmd]
    try:
        fn(cfg, args)
    except keystore.KeystoreError as e:
        raise SystemExit(str(e))
