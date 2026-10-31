"""What a post on the channel's public page really says, and whether it's a first call.

The existing parser (feeds/telegram.py) reads a reply's quoted original as if it were the reply, so a reply to an old call would look like a new
mention of its contract. So the quote comes out first, and the same parser reads what's left.
"""
from __future__ import annotations

import re
from datetime import datetime

from ..calls import ADDR, SKIP, is_pubkey
from ..feeds.telegram import parse_page

_QUOTE = re.compile(r'<a class="tgme_widget_message_reply.*?</a>', re.S)
_EDITED = re.compile(r'edited\s*(?:&nbsp;)?\s*<a class="tgme_widget_message_date"')
_NUM = re.compile(r'data-post="[A-Za-z0-9_]+/(\d+)"')
_EVM = re.compile(r"(?<![0-9a-zA-Z])0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")
_RESULT = re.compile(r"(?i)(?<![a-z0-9$])(x\s?\d+(?:\.\d+)?\+?|\d+(?:\.\d+)?\s?x|\+\d{2,}\s?%)(?![a-z0-9])")
_CLAIM = re.compile(r"(?i)\b(did|hit|hits|made|makes|done|called|cooked|printed|ran|pumped|gave|booked|secured|sent|from|achievement)\b")
_RECAP = re.compile(r"(?i)\b(recap|summary|top calls|results|winners|achievement unlocked)\b")
_URL = re.compile(r"https?://\S+")


def when(text: str) -> float | None:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def parse_posts(page: str) -> list[dict]:
    """t.me/s/<channel> HTML -> posts, oldest first: id, URL, time, what the post itself says, its contracts, and whether it's a reply or was edited."""
    flags = {}
    for chunk in page.split('class="tgme_widget_message_wrap')[1:]:
        m = _NUM.search(chunk)
        if m:
            flags[int(m.group(1))] = {"reply": "tgme_widget_message_reply" in chunk, "edited": bool(_EDITED.search(chunk)), "forwarded": "tgme_widget_message_forwarded_from" in chunk}
    out = []
    for p in parse_page(_QUOTE.sub("", page)):
        p.update(flags.get(p["num"], {}), t=when(p["time"]))
        out.append(p)
    return out


def malformed(text: str) -> list[str]:
    """Things that look like a Solana address and aren't one: wrong length once decoded, or a typo."""
    return [a for a in ADDR.findall(_URL.sub(" ", text)) if a not in SKIP and not is_pubkey(a)]


def triage(p: dict, known, first_seen: float, edit_grace: float = 600.0) -> tuple[str, list[str]]:
    """(what this post is, the contracts that are new calls). The order and every outcome are in the pre-registration. Whatever's kept out still has
    its contracts marked as called, by the caller: a later post of one of them isn't a first mention."""
    text, cas = p.get("text") or "", list(p.get("cas") or [])
    bare = _URL.sub(" ", text)
    result, claim = bool(_RESULT.search(bare)), bool(_CLAIM.search(bare))
    if not cas:
        if _EVM.search(text):
            return "evm_only", []
        return ("result_only" if result or _RECAP.search(bare) else "no_contract"), []
    late = p.get("t") is None or first_seen - p["t"] > edit_grace
    if p.get("edited") and (result or late):
        return "edited_claim", []
    if _RECAP.search(bare) or (result and claim) or (len(cas) >= 3 and result):
        return "retrospective", []
    new = [a for a in cas if a not in known]
    return ("call", new) if new else ("duplicate", [])
