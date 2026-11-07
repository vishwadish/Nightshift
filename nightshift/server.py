"""Minimal stdlib HTTP server: the console, a Server-Sent Events stream of the log, and session controls.

GET  /              the console (dashboard/console.html)
GET  /classic       the original terminal view (dashboard/index.html)
GET  /experiments   the side-by-side dry runs (tools/dryrun.sh), from GET /api/experiments (their logs on disk)
GET  /api/chains    the same rules on Ethereum, Base and BNB Chain (tools/chains.sh) against Solana, same hours
GET  /api/hindsight the newest hindsight report (markdown)
GET  /api/runs      the rule sets this session runs (one, or several with run --compare), with live numbers
GET  /events        SSE: full backlog, then every new event as it's written   (?run=<id> picks the rule set)
GET  /log.jsonl     the raw log                                                (?run=<id>)
POST /api/control   {"action": "stop" | "resume" | "flatten", "run"}: live sessions with a wallet only
POST /api/wallet/preview  {"to", "amount", "token"}: plan + simulate a send (wallet sessions only)
POST /api/wallet/send     {"to", "amount", "token", "passphrase", "confirm"}: sign and send
POST /api/pick      {"address", "mode": "check" | "buy", "run"} or {"address", "action": "remove", "run"}: your picks

Binds 127.0.0.1 only. Every request must carry a Host of 127.0.0.1/localhost (blocks DNS rebinding);
controls also need the per-session token embedded in the page and a matching Origin (blocks other
websites open in the same browser). Only the one console (nightshift/shell.py, http://127.0.0.1:8787) may show
a page inside its frame; nothing else can frame it (no clickjacking of its buttons). The buttons still talk to
this server with this server's token.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs

DASH_DIR = Path(__file__).resolve().parent.parent / "dashboard"
CONSOLE = DASH_DIR / "console.html"
CLASSIC = DASH_DIR / "index.html"
EXPERIMENTS = DASH_DIR / "experiments.html"
EXPERIMENT_LOGS = DASH_DIR.parent / "logs" / "dryrun"
STATUS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
          409: "Conflict", 413: "Payload Too Large", 500: "Internal Server Error"}
SHELL_PORT = 8787                     # the one console (nightshift/shell.py): the only page allowed to frame these
FRAMED_BY = f"http://127.0.0.1:{SHELL_PORT} http://localhost:{SHELL_PORT}"


def csp(frame_ancestors: str, frame_src: str = "") -> str:
    return ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            f"img-src 'self' data:; connect-src 'self'; {f'frame-src {frame_src}; ' if frame_src else ''}"
            f"frame-ancestors {frame_ancestors}; base-uri 'none'; form-action 'none'")


CSP = csp(FRAMED_BY)


def hindsight_report(exp_dir: Path) -> dict:
    """The newest hindsight report (the morning one in logs/dryrun, or one run by hand in logs/)."""
    found = sorted([*exp_dir.glob("hindsight-*.md"), *exp_dir.parent.glob("hindsight-*.md")],
                   key=lambda p: p.stat().st_mtime)
    if not found:
        return {"name": None, "markdown": ""}
    p = found[-1]
    return {"name": p.name, "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime)),
            "markdown": p.read_text(encoding="utf-8", errors="replace")[:200_000]}


@dataclass
class ServedRun:
    """One rule set the console can show. control_dir: where its engine looks for STOP / FLATTEN (None = no controls)."""
    id: str
    name: str
    logger: object
    control_dir: Path | None = None
    picks: object = None
    queues: set = field(default_factory=set)
    summary: dict = field(default_factory=lambda: {"start": None, "balance": None, "trades": 0, "wins": 0,
                                                   "open": {}, "mode": None, "last_poll": None, "finished": False,
                                                   "halted": None, "stopped": False})

    def track(self, e: dict) -> None:
        """Keep the run picker's numbers current without rescanning the log."""
        s, kind = self.summary, e.get("e")
        if kind == "start":
            s.update(start=e.get("first", e.get("balance")), balance=e.get("balance"), mode=e.get("mode"))
        elif kind == "equity":
            s.update(balance=e.get("balance"), trades=e.get("trades", s["trades"]), wins=e.get("wins", s["wins"]))
        elif kind in ("enter", "restore"):
            s["open"][e.get("id")] = [e.get("usd") or 0.0, 0.0]
        elif kind == "mark" and e.get("id") in s["open"]:
            s["open"][e["id"]][1] = e.get("pnl_pct") or 0.0
        elif kind == "scale" and e.get("id") in s["open"]:
            s["open"][e["id"]][0] *= 1 - (e.get("fraction") or 0.5)
        elif kind == "exit":
            s["open"].pop(e.get("id"), None)
        elif kind == "tick":
            s["last_poll"] = e.get("clock")
        elif kind == "morning":
            s["finished"] = True
        elif kind == "halt":
            if str(e.get("reason", "")).startswith("entries stopped"):
                s["stopped"] = True
            else:
                s["halted"] = e.get("reason")
        elif kind == "resume":
            s["stopped"] = False
            if e.get("account"):                  # the daily loss limit lifted at a new day
                s["halted"] = None
        elif kind == "episode":                   # risk.reset_on_halt: the stop ended a life, the lane carries on
            s["halted"] = None

    def public(self) -> dict:
        s = self.summary
        open_pnl = sum(usd * pnl / 100 for usd, pnl in s["open"].values())
        equity = s["balance"] + open_pnl if s["balance"] is not None else None
        return {"id": self.id, "name": self.name, "mode": s["mode"], "start": s["start"],
                "equity": round(equity, 2) if equity is not None else None,
                "pnl": round(equity - s["start"], 2) if equity is not None and s["start"] is not None else None,
                "trades": s["trades"], "wins": s["wins"], "open": len(s["open"]), "last_poll": s["last_poll"],
                "status": "finished" if s["finished"] else "halted" if s["halted"] else "entries stopped"
                if s["stopped"] else "running" if s["last_poll"] else "starting",
                "controls": self.control_dir is not None, "picks": self.picks is not None}


class Hub:
    def __init__(self, logger, port: int, control_dir: Path | None = None, wallet=None, picks=None,
                 runs: list[ServedRun] | None = None):
        self.runs = runs or [ServedRun("main", "", logger, control_dir, picks)]
        self.by_id = {r.id: r for r in self.runs}
        self.port = port
        self.wallet = wallet                  # ConsoleWallet for sends (None = no sending from the console)
        self.exp_dir = EXPERIMENT_LOGS
        self.token = secrets.token_urlsafe(24)
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        for run in self.runs:
            for e in run.logger.events:       # a replayed log arrives complete
                run.track(e)
            run.logger.subscribers.append(lambda e, run=run: self.publish(run, e))

    def run_for(self, run_id) -> ServedRun:
        return self.by_id.get(str(run_id or ""), self.runs[0])

    def publish(self, run: ServedRun, event: dict) -> None:
        run.track(event)
        data = json.dumps(event, separators=(",", ":"))
        for q in list(run.queues):
            try:
                q.put_nowait(data)
            except asyncio.QueueFull:
                pass

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = (await reader.readline()).decode("latin-1").split()
            headers = {}
            while True:
                h = await reader.readline()
                if h in (b"\r\n", b"\n", b""):
                    break
                k, _, v = h.decode("latin-1").partition(":")
                headers[k.strip().lower()] = v.strip()
            method = line[0] if line else "GET"
            path, _, qs = (line[1] if len(line) > 1 else "/").partition("?")
            query = {k: v[0] for k, v in parse_qs(qs).items()}
            if headers.get("host") not in self.hosts:
                self._send(writer, 403, "text/plain", b"forbidden host")
            elif path == "/events":
                await self._sse(writer, self.run_for(query.get("run")))
            elif path in ("/", "/index.html", "/console"):
                self._page(writer, CONSOLE, console=True)
            elif path == "/classic":
                self._page(writer, CLASSIC, console=False)
            elif path == "/experiments":
                self._page(writer, EXPERIMENTS, console=True)
            elif path == "/api/experiments":       # in a worker thread: this loop also trades
                from .experiments import summarize
                self._json(writer, 200, await asyncio.to_thread(summarize, self.exp_dir))
            elif path == "/api/chains":
                from .experiments import chains
                self._json(writer, 200, chains(self.exp_dir.parent / "chains", self.exp_dir))
            elif path == "/api/hindsight":
                self._json(writer, 200, hindsight_report(self.exp_dir))
            elif path == "/api/runs":     # embed: this console can be shown inside the one console (shell.py)
                self._json(writer, 200, {"runs": [r.public() for r in self.runs], "embed": True})
            elif path == "/log.jsonl":
                body = "\n".join(json.dumps(e) for e in self.run_for(query.get("run")).logger.events).encode()
                self._send(writer, 200, "application/x-ndjson", body)
            elif path == "/api/control":
                await self._control(method, headers, reader, writer)
            elif path in ("/api/wallet/preview", "/api/wallet/send"):
                await self._wallet(path, method, headers, reader, writer)
            elif path == "/api/pick":
                await self._pick(method, headers, reader, writer)
            else:
                self._send(writer, 404, "text/plain", b"not found")
            await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            try:
                writer.close()
            except Exception:
                pass

    def _page(self, writer, page: Path, console: bool) -> None:
        meta = ""
        if console:
            controls = any(r.control_dir for r in self.runs)
            picks = any(r.picks is not None for r in self.runs)
            gated = controls or self.wallet or picks
            meta = (f'<meta name="ns-token" content="{self.token if gated else ""}">'
                    f'<meta name="ns-controls" content="{"on" if controls else "off"}">'
                    f'<meta name="ns-send" content="{"on" if self.wallet else "off"}">'
                    f'<meta name="ns-picks" content="{"on" if picks else "off"}">')
        # head left open: the page's own <title>, icon and styles belong in it; the parser closes it at
        # the first body element (otherwise the icon sits in <body> and browsers ask for /favicon.ico)
        head = ('<!doctype html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
                f'{meta}').encode()
        # framed by the one console only: CSP frame-ancestors says who; X-Frame-Options can't name another port
        extra = {"Content-Security-Policy": CSP, "X-Frame-Options": None} if console else {}
        self._send(writer, 200, "text/html; charset=utf-8", head + page.read_bytes() + b"</body></html>", extra)

    async def _authorized_body(self, method: str, headers: dict, reader, writer, enabled, what: str):
        """Shared gate for every state-changing endpoint. Returns the JSON body, or None after replying.

        enabled: a bool, or a function of the body (a check that depends on which run the request is for)."""
        if method != "POST":
            self._send(writer, 405, "text/plain", b"POST only")
            return None
        if enabled is False:
            self._json(writer, 409, {"error": f"{what} only available in a live dry-run or real session"})
            return None
        if headers.get("origin", "") not in {f"http://{h}" for h in self.hosts}:
            self._json(writer, 403, {"error": "bad origin"})
            return None
        if not hmac.compare_digest(headers.get("x-ns-token", ""), self.token):
            self._json(writer, 403, {"error": "bad token"})
            return None
        n = int(headers.get("content-length") or 0)
        if n > 4096:
            self._json(writer, 413, {"error": "too large"})
            return None
        try:
            body = json.loads((await reader.readexactly(n)).decode() or "{}")
            if not isinstance(body, dict):
                raise ValueError
        except (ValueError, asyncio.IncompleteReadError):
            self._json(writer, 400, {"error": "bad json"})
            return None
        if not (enabled(body) if callable(enabled) else enabled):
            self._json(writer, 409, {"error": f"{what} only available in a live dry-run or real session"})
            return None
        return body

    async def _wallet(self, path: str, method: str, headers: dict, reader, writer) -> None:
        body = await self._authorized_body(method, headers, reader, writer, self.wallet is not None, "sending is")
        if body is None:
            return
        from .chain.keystore import KeystoreError
        from .chain.rpc import RpcError
        from .chain.transfer import SendError
        to, amount, token = str(body.get("to", "")), str(body.get("amount", "")), str(body.get("token", "SOL"))
        try:
            if path.endswith("preview"):
                return self._json(writer, 200, await self.wallet.preview(to, amount, token))
            res = await self.wallet.send(to, amount, token, str(body.get("passphrase", "")), str(body.get("confirm", "")))
        except (SendError, KeystoreError, RpcError, ValueError) as e:
            return self._json(writer, 400, {"error": str(e)})
        except Exception as e:
            return self._json(writer, 500, {"error": f"send failed: {type(e).__name__}: {e}"})
        for run in self.runs:                 # one wallet behind every run: each run's log records the send
            run.logger.write({"e": "send", "t": None, "clock": time.strftime("%H:%M:%S"), "to": res["to"],
                              "amount": res["amount"], "symbol": res["symbol"], "sig": res["signature"],
                              "reason": f"you sent {res['amount']:g} {res['symbol']} to {res['to'][:4]}…{res['to'][-4:]}"})
        self._json(writer, 200, res)

    async def _control(self, method: str, headers: dict, reader, writer) -> None:
        body = await self._authorized_body(method, headers, reader, writer, any(r.control_dir for r in self.runs) and (
            lambda b: self.run_for(b.get("run")).control_dir is not None), "controls are")
        if body is None:
            return
        run = self.run_for(body.get("run"))
        action = body.get("action")
        d = run.control_dir
        d.mkdir(parents=True, exist_ok=True)
        if action == "stop":
            (d / "STOP").touch()
        elif action == "resume":
            (d / "STOP").unlink(missing_ok=True)
        elif action == "flatten":
            (d / "FLATTEN").touch()
        else:
            return self._json(writer, 400, {"error": "unknown action"})
        run.logger.write({"e": "control", "t": None, "clock": time.strftime("%H:%M:%S"), "action": action,
                          "reason": {"stop": "you pressed Stop new entries", "resume": "you pressed Resume entries",
                                     "flatten": "you pressed Sell everything"}[action]})
        self._json(writer, 200, {"ok": True, "action": action, "run": run.id})

    async def _pick(self, method: str, headers: dict, reader, writer) -> None:
        body = await self._authorized_body(method, headers, reader, writer, any(r.picks is not None for r in self.runs)
                                           and (lambda b: self.run_for(b.get("run")).picks is not None), "picks are")
        if body is None:
            return
        from .picks import MODES, parse_address
        run = self.run_for(body.get("run"))
        mint = parse_address(str(body.get("address", "")))
        if mint is None:
            return self._json(writer, 400, {"error": "no Solana token address in that (paste the contract address, "
                                                     "or a DexScreener / pump.fun link to it)"})
        clock = time.strftime("%H:%M:%S")
        if body.get("action") == "remove":
            if not run.picks.remove(mint):
                return self._json(writer, 400, {"error": "not in your picks"})
            run.logger.write({"e": "pick", "t": None, "clock": clock, "mint": mint, "status": "removed",
                              "reason": "you removed it", "checks": []})
            return self._json(writer, 200, {"ok": True, "mint": mint})
        mode = body.get("mode")
        if mode not in MODES:
            return self._json(writer, 400, {"error": "mode must be check or buy"})
        if len(run.picks.items) >= 20 and mint not in run.picks.items:
            return self._json(writer, 409, {"error": "20 picks already: remove one first"})
        run.picks.add(mint, mode)
        run.logger.write({"e": "pick", "t": None, "clock": clock, "mint": mint, "mode": mode, "status": "waiting",
                          "reason": "added: checking it at the next poll", "checks": []})
        self._json(writer, 200, {"ok": True, "mint": mint, "mode": mode, "run": run.id})

    def _json(self, writer, code: int, obj: dict) -> None:
        self._send(writer, code, "application/json", json.dumps(obj).encode())

    @staticmethod
    def _send(writer, code: int, ctype: str, body: bytes, extra: dict | None = None) -> None:
        hdrs = {"Content-Type": ctype, "Content-Length": str(len(body)), "Cache-Control": "no-store",
                "Connection": "close", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer", **(extra or {})}
        writer.write(f"HTTP/1.1 {code} {STATUS[code]}\r\n".encode()
                     + "".join(f"{k}: {v}\r\n" for k, v in hdrs.items() if v is not None).encode() + b"\r\n" + body)

    async def _sse(self, writer, run: ServedRun) -> None:
        q: asyncio.Queue = asyncio.Queue(maxsize=50_000)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\n"
                     b"X-Content-Type-Options: nosniff\r\nConnection: keep-alive\r\n\r\n")
        backlog = [json.dumps(e, separators=(",", ":")) for e in run.logger.events]
        run.queues.add(q)
        try:
            for i in range(0, len(backlog), 500):      # batched per 500 events, draining between batches: a long
                writer.write(f"event: batch\ndata: [{','.join(backlog[i:i + 500])}]\n\n".encode())
                await writer.drain()                   # backlog must never hold up every other request (2 Nov)
            while True:
                try:
                    data = await asyncio.wait_for(q.get(), timeout=15)
                    writer.write(f"data: {data}\n\n".encode())
                except asyncio.TimeoutError:
                    writer.write(b": ping\n\n")
                await writer.drain()
        finally:
            run.queues.discard(q)


async def serve(logger, host: str = "127.0.0.1", port: int = 8787, control_dir: Path | None = None, wallet=None,
                picks=None, runs: list[ServedRun] | None = None):
    hub = Hub(logger, port, control_dir, wallet, picks, runs)
    server = await asyncio.start_server(hub.handle, host, port)
    print(f"console → http://{host}:{port}")
    return server
