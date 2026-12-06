"""Turn database values into JSON that any MCP client can parse without losing meaning."""

from __future__ import annotations

import datetime as dt
import decimal
import enum
import ipaddress
import math
import uuid
from typing import Any

MAX_SAFE_INT = 2**53 - 1  # beyond this, JavaScript clients silently round integers
MAX_TEXT_CHARS = 4000  # one huge text cell should not flood the model's context
MAX_BYTES = 256


def _clip(text: str) -> str:
    if len(text) <= MAX_TEXT_CHARS:
        return text
    return f"{text[:MAX_TEXT_CHARS]}... [truncated, {len(text)} characters in total]"


def _number(n: int) -> int | str:
    return n if -MAX_SAFE_INT <= n <= MAX_SAFE_INT else str(n)


def _decimal(d: decimal.Decimal) -> int | float | str:
    if not d.is_finite():
        return str(d)
    if d == d.to_integral_value():
        return _number(int(d))
    f = float(d)
    return f if decimal.Decimal(repr(f)) == d else str(d)  # keep exact values exact


def to_jsonable(value: Any) -> Any:
    """Convert one value from a DB-API row into a JSON-safe value.

    - Decimals become numbers when that is lossless, otherwise strings ("12345678901234567.891").
    - Integers outside +/-2**53 become strings; NaN and infinity become "NaN", "Infinity", "-Infinity".
    - Dates, times and timestamps become ISO 8601 strings; intervals become strings like "1 day, 2:00:00".
    - Bytes become "0x..." hex (first 256 bytes); UUIDs and IP addresses become strings.
    - Lists, tuples, sets and dicts (Postgres arrays and JSON) are converted recursively.
    - Text longer than 4,000 characters is cut, with the original length noted.
    """
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return _number(value)
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "Infinity" if value > 0 else "-Infinity"
        return value
    if isinstance(value, str):
        return _clip(value)
    if isinstance(value, decimal.Decimal):
        return _decimal(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        text = "0x" + raw[:MAX_BYTES].hex()
        return text if len(raw) <= MAX_BYTES else f"{text}... [truncated, {len(raw)} bytes in total]"
    if isinstance(value, enum.Enum):
        return to_jsonable(value.value)
    if isinstance(value, (uuid.UUID, ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return str(value)
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in value]
    return _clip(str(value))
