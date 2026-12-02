"""Rate limit and size limits for output values."""

import base64
import time
from collections import deque
from datetime import datetime, timezone


class RateLimiter:
    """Sliding 60-second window, one per process."""

    def __init__(self, per_minute, clock=time.monotonic):
        self.per_minute = per_minute
        self._clock = clock
        self._times = deque()

    def allow(self):
        now = self._clock()
        while self._times and now - self._times[0] >= 60.0:
            self._times.popleft()
        if len(self._times) >= self.per_minute:
            return False
        self._times.append(now)
        return True


def iso_utc(value):
    """Return a datetime as ISO 8601 UTC text. A naive datetime is taken as UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _cut(text, max_chars):
    if len(text) > max_chars:
        return text[:max_chars], True
    return text, False


def to_json(value, max_chars, max_items):
    """Convert a plain value to JSON data. Return (data, truncated)."""
    if value is None or isinstance(value, (bool, int, float)):
        return value, False
    if isinstance(value, str):
        return _cut(value, max_chars)
    if isinstance(value, datetime):
        return iso_utc(value), False
    if isinstance(value, (bytes, bytearray)):
        return _cut(base64.b64encode(bytes(value)).decode("ascii"), max_chars)
    if isinstance(value, (list, tuple)):
        truncated = len(value) > max_items
        out = []
        for item in value[:max_items]:
            data, cut = to_json(item, max_chars, max_items)
            out.append(data)
            truncated = truncated or cut
        return out, truncated
    if isinstance(value, dict):
        out, truncated = {}, False
        for key, item in value.items():
            data, cut = to_json(item, max_chars, max_items)
            out[str(key)] = data
            truncated = truncated or cut
        return out, truncated
    # Unknown structure (for example an ExtensionObject): type name and capped text.
    text, cut = _cut(str(value), max_chars)
    return {"type": type(value).__name__, "repr": text}, cut
