"""JSONL audit log: one line per tool call. Values are never logged."""

import json
import threading
from datetime import datetime, timezone

OUTCOMES = ("ok", "denied", "rate_limited", "bad_request", "ua_error", "timeout")
MAX_LOGGED_IDS = 100
MAX_ID_CHARS = 256


class AuditLog:
    def __init__(self, path):
        self.path = path
        self._lock = threading.Lock()

    def record(self, tool, node_ids, outcome, n, ms):
        if outcome not in OUTCOMES:
            raise ValueError(f"unknown outcome {outcome!r}")
        ids = [str(x)[:MAX_ID_CHARS] for x in list(node_ids)[:MAX_LOGGED_IDS]]
        line = {
            "ts": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "tool": tool,
            "node_ids": ids,
            "outcome": outcome,
            "n": int(n),
            "ms": int(ms),
        }
        with self._lock, open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
