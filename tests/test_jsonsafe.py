import datetime as dt
import enum
import ipaddress
import json
import uuid
from decimal import Decimal

import pytest

from sqlgate_mcp.jsonsafe import MAX_TEXT_CHARS, to_jsonable


class Color(enum.Enum):
    RED = "red"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (True, True),
        (42, 42),
        (2**53 - 1, 2**53 - 1),
        (2**63, str(2**63)),
        (-(2**60), str(-(2**60))),
        (1.5, 1.5),
        (float("nan"), "NaN"),
        (float("inf"), "Infinity"),
        (float("-inf"), "-Infinity"),
        (Decimal("12"), 12),
        (Decimal("12.50"), 12.5),
        (Decimal("0.1"), 0.1),
        (Decimal("12345678901234567.891"), "12345678901234567.891"),
        (Decimal("NaN"), "NaN"),
        (dt.date(2026, 12, 13), "2026-12-13"),
        (dt.datetime(2026, 12, 13, 9, 30, 0), "2026-12-13T09:30:00"),
        (dt.datetime(2026, 12, 13, 9, 30, tzinfo=dt.timezone.utc), "2026-12-13T09:30:00+00:00"),
        (dt.time(9, 30), "09:30:00"),
        (dt.timedelta(days=1, hours=2), "1 day, 2:00:00"),
        (b"\x00\xff", "0x00ff"),
        (bytearray(b"ab"), "0x6162"),
        (memoryview(b"ab"), "0x6162"),
        (uuid.UUID("12345678-1234-5678-1234-567812345678"), "12345678-1234-5678-1234-567812345678"),
        (ipaddress.ip_address("10.0.0.1"), "10.0.0.1"),
        (Color.RED, "red"),
        ([1, Decimal("2.5"), dt.date(2026, 1, 1)], [1, 2.5, "2026-01-01"]),
        ((1, 2), [1, 2]),
        ({"a": {"b": Decimal("1.25")}, 3: None}, {"a": {"b": 1.25}, "3": None}),
    ],
)
def test_to_jsonable(value, expected):
    assert to_jsonable(value) == expected


def test_results_are_strict_json():
    row = [Decimal("1.1"), dt.datetime(2026, 1, 1), b"x", uuid.uuid4(), float("nan"), {"k": [1, 2]}]
    text = json.dumps([to_jsonable(v) for v in row], allow_nan=False)
    assert json.loads(text)[0] == 1.1


def test_long_text_and_bytes_are_cut():
    text = to_jsonable("x" * (MAX_TEXT_CHARS + 10))
    assert text.startswith("x" * MAX_TEXT_CHARS)
    assert text.endswith(f"[truncated, {MAX_TEXT_CHARS + 10} characters in total]")
    blob = to_jsonable(b"\x01" * 1000)
    assert blob.startswith("0x0101") and blob.endswith("[truncated, 1000 bytes in total]")


def test_set_and_unknown_types():
    assert sorted(to_jsonable({3, 1})) == [1, 3]

    class Thing:
        def __str__(self):
            return "thing"

    assert to_jsonable(Thing()) == "thing"
