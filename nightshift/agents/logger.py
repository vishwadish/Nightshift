"""Agent 5: LOGGER. Writes every decision. No trade without a reason.

The log *is* the event stream: the dashboard, the SSE server and the morning report all
read the same JSONL lines. Each line gets a sequential number ("line #23").
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Callable


class Logger:
    name = "logger"

    def __init__(self, path: str | Path | None = None):
        self.line = 0
        self.events: list[dict] = []
        self.subscribers: list[Callable[[dict], None]] = []
        self._fh = None
        self.path = Path(path) if path else None
        self._flushed = time.monotonic()
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self._fh = open(path, "w", encoding="utf-8")

    def write(self, event: dict) -> dict:
        if event.get("e") not in ("tick", "mark", "market"):   # telemetry, not decisions
            self.line += 1
            event["line"] = self.line
        self.events.append(event)
        if self._fh:
            self._fh.write(json.dumps(event, separators=(",", ":")) + "\n")
            # decisions that matter go to disk at once; everything else within 5 s (other tools read these files)
            if event.get("e") in ("start", "enter", "scale", "exit", "equity", "halt", "pause", "wallet", "restore", "health",
                                  "feed", "morning", "pick") or time.monotonic() - self._flushed > 5:
                self._fh.flush()
                self._flushed = time.monotonic()
        for fn in self.subscribers:
            fn(event)
        return event

    def close(self) -> None:
        if self._fh:
            self._fh.flush()
            self._fh.close()
            self._fh = None
