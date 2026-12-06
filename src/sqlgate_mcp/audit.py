"""Optional JSONL audit log: one line per tool call."""

from __future__ import annotations

import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import StartupError

log = logging.getLogger("sqlgate_mcp")


class AuditLog:
    """Appends one JSON object per tool call, for example::

    {"ts": "2026-12-13T10:00:00.000+00:00", "tool": "run_query", "sql": "SELECT ...", "ok": true,
     "row_count": 12, "truncated": false, "elapsed_ms": 3.1}

    Blocked calls carry ``"ok": false`` plus ``rule`` and ``reason``; failed ones carry ``error``.
    With no path, nothing is written.
    """

    def __init__(self, path: str | Path | None):
        self.path = Path(path).expanduser() if path else None
        self._lock = threading.Lock()
        if self.path is not None:
            try:
                self.path.open("a", encoding="utf-8").close()
            except OSError as e:
                raise StartupError(f"Cannot write the audit log at {self.path}: {e.strerror or e}") from None

    def write(self, tool: str, **fields: Any) -> None:
        if self.path is None:
            return
        record = {"ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "tool": tool}
        record.update({k: v for k, v in fields.items() if v is not None})
        line = json.dumps(record, ensure_ascii=False, default=str)
        try:
            with self._lock, self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as e:  # never fail a tool call because the log disk is full
            log.warning("could not write audit log %s: %s", self.path, e)
