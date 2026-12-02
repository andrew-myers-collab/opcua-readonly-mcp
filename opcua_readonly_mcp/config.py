"""Load and check the JSON config file (static checks only)."""

import json
from dataclasses import dataclass, field

LIMIT_KEYS = ("rate_per_minute", "max_nodes_per_read", "max_browse_results",
              "max_string_chars", "max_array_items", "timeout_s")

DEFAULTS = {
    "security": None,
    "deny": [],
    "rate_per_minute": 60,
    "max_nodes_per_read": 50,
    "max_browse_results": 200,
    "max_string_chars": 4096,
    "max_array_items": 1000,
    "timeout_s": 5,
    "audit_log": "audit.log",
}
REQUIRED = ("endpoint", "roots", "allow")
KNOWN = set(REQUIRED) | set(DEFAULTS)


class ConfigError(Exception):
    """A config problem. `code` is CFG001..CFG005."""

    def __init__(self, code, message):
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass
class Settings:
    endpoint: str
    roots: list
    allow: list
    deny: list = field(default_factory=list)
    security: str | None = None
    rate_per_minute: int = 60
    max_nodes_per_read: int = 50
    max_browse_results: int = 200
    max_string_chars: int = 4096
    max_array_items: int = 1000
    timeout_s: int = 5
    audit_log: str = "audit.log"


def _str_list(data, key):
    value = data[key]
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ConfigError("CFG002", f"'{key}' must be a list of non-empty strings")
    return list(value)


def from_dict(data):
    """Check a parsed config dict and return Settings."""
    if not isinstance(data, dict):
        raise ConfigError("CFG001", "config must be a JSON object")
    unknown = sorted(set(data) - KNOWN)
    if unknown:
        raise ConfigError("CFG001", f"unknown key(s): {', '.join(unknown)}")
    missing = [k for k in REQUIRED if k not in data]
    if missing:
        raise ConfigError("CFG001", f"missing key(s): {', '.join(missing)}")
    merged = {**DEFAULTS, **data}
    for key in LIMIT_KEYS:
        v = merged[key]
        if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
            raise ConfigError("CFG004", f"'{key}' must be a positive integer")
    if not isinstance(merged["endpoint"], str) or not merged["endpoint"].startswith("opc.tcp://"):
        raise ConfigError("CFG002", "'endpoint' must start with opc.tcp://")
    if merged["security"] is not None and not isinstance(merged["security"], str):
        raise ConfigError("CFG002", "'security' must be null or a string")
    if not isinstance(merged["audit_log"], str) or not merged["audit_log"]:
        raise ConfigError("CFG002", "'audit_log' must be a file path")
    return Settings(
        endpoint=merged["endpoint"],
        roots=_str_list(merged, "roots"),
        allow=_str_list(merged, "allow"),
        deny=_str_list(merged, "deny"),
        security=merged["security"],
        audit_log=merged["audit_log"],
        **{k: merged[k] for k in LIMIT_KEYS},
    )


def load(path):
    """Read a config file and return Settings."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as exc:
        raise ConfigError("CFG001", f"cannot read config: {exc}") from None
    return from_dict(data)
