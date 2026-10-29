"""Encrypted wallet keystore.

The 64-byte Solana keypair is encrypted with AES-256-GCM under a key derived from your passphrase
with scrypt (N=2^17, r=8, p=1). The public address is stored in clear so `wallet address` and
`wallet balance` never need the passphrase. The file is created 0600 inside a 0700 directory and
is never overwritten.

Import accepts a single account's private key: the base58 string that Phantom, Solflare and
Backpack export, or a solana-keygen JSON array (inline or a file path). Seed phrases are refused
on purpose: a trading bot should get its own fresh wallet, never the recovery phrase of your main one.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import stat
from datetime import datetime, timezone
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from solders.keypair import Keypair

SCRYPT = {"n": 2 ** 17, "r": 8, "p": 1}
PASSPHRASE_ENV = "NIGHTSHIFT_WALLET_PASSPHRASE"


class KeystoreError(Exception):
    pass


def default_path(path: str | Path) -> Path:
    return Path(os.path.expanduser(str(path)))


def _kdf(passphrase: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=2 ** 28, dklen=32)


def check_passphrase(passphrase: str) -> None:
    if len(passphrase) < 12:
        raise KeystoreError("passphrase must be at least 12 characters")


def save(path: str | Path, kp: Keypair, passphrase: str, label: str = "nightshift hot wallet") -> str:
    path = default_path(path)
    if path.exists():
        raise KeystoreError(f"{path} already exists; refusing to overwrite a wallet file")
    check_passphrase(passphrase)
    address = str(kp.pubkey())
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    key = _kdf(passphrase, salt, **SCRYPT)
    ct = AESGCM(key).encrypt(nonce, bytes(kp), address.encode())   # address bound as associated data
    doc = {
        "version": 1, "label": label, "address": address,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "kdf": {"name": "scrypt", **SCRYPT, "salt": base64.b64encode(salt).decode()},
        "cipher": {"name": "aes-256-gcm", "nonce": base64.b64encode(nonce).decode(),
                   "ciphertext": base64.b64encode(ct).decode()},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, stat.S_IRWXU)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(doc, fh, indent=2)
    return address


def read_meta(path: str | Path) -> dict:
    path = default_path(path)
    if not path.exists():
        raise KeystoreError(f"no wallet at {path}; create one with `wallet new` or `wallet import`")
    mode = path.stat().st_mode & 0o777
    if mode & 0o077:
        raise KeystoreError(f"{path} is readable by other users (mode {mode:o}); run: chmod 600 {path}")
    return json.loads(path.read_text())


def address(path: str | Path) -> str:
    return read_meta(path)["address"]


def load(path: str | Path, passphrase: str) -> Keypair:
    doc = read_meta(path)
    k, c = doc["kdf"], doc["cipher"]
    key = _kdf(passphrase, base64.b64decode(k["salt"]), k["n"], k["r"], k["p"])
    try:
        raw = AESGCM(key).decrypt(base64.b64decode(c["nonce"]), base64.b64decode(c["ciphertext"]),
                                  doc["address"].encode())
    except Exception:
        raise KeystoreError("wrong passphrase (or the wallet file was modified)") from None
    kp = Keypair.from_bytes(raw)
    if str(kp.pubkey()) != doc["address"]:
        raise KeystoreError("decrypted key does not match the stored address")
    return kp


def parse_secret(text: str) -> Keypair:
    """Base58 private key (Phantom / Solflare / Backpack export) or solana-keygen JSON (inline or a path)."""
    text = text.strip()
    words = text.split()
    if len(words) >= 12 and all(w.isalpha() for w in words):
        raise KeystoreError("that looks like a seed phrase. Don't import a seed phrase: create a fresh bot "
                            "wallet with `wallet new`, or export a single account's private key instead")
    p = Path(os.path.expanduser(text))
    if len(text) < 300 and p.suffix == ".json" and p.is_file():
        text = p.read_text().strip()
    try:
        if text.startswith("["):
            return Keypair.from_bytes(bytes(json.loads(text)))
        return Keypair.from_base58_string(text)
    except Exception:
        raise KeystoreError("not a valid Solana private key (expected a base58 string or a 64-number JSON array)") from None
