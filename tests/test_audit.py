import json

import pytest

from sqlgate_mcp.audit import AuditLog
from sqlgate_mcp.config import StartupError
from sqlgate_mcp.service import ToolCallError


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_audit_log_records_every_tool_call(make_service, tmp_path):
    log = tmp_path / "audit.jsonl"
    svc = make_service(audit_log=str(log), max_rows=10)

    svc.list_tables()
    svc.describe_table("orders")
    svc.run_query("SELECT id FROM customers")
    with pytest.raises(ToolCallError):
        svc.run_query("DROP TABLE customers")
    with pytest.raises(ToolCallError):
        svc.run_query("SELECT nope FROM customers")
    svc.check_sql("SELECT api_key FROM secrets")
    svc.sample_rows("products", n=2)

    lines = read(log)
    assert [rec["tool"] for rec in lines] == [
        "list_tables",
        "describe_table",
        "run_query",
        "run_query",
        "run_query",
        "check_sql",
        "sample_rows",
    ]
    assert all(rec["ts"].endswith("+00:00") for rec in lines)

    ok = lines[2]
    assert ok["ok"] is True and ok["sql"] == "SELECT id FROM customers"
    assert ok["row_count"] == 10 and ok["truncated"] is True and ok["elapsed_ms"] >= 0
    assert ok["executed_sql"] == "SELECT id FROM customers LIMIT 11"

    blocked = lines[3]
    assert blocked["ok"] is False and blocked["rule"] == "read_only" and "DROP" in blocked["reason"]
    assert "row_count" not in blocked

    failed = lines[4]
    assert failed["ok"] is False and "no such column" in failed["error"]

    assert lines[5] == {**lines[5], "ok": False, "rule": "table"}
    assert lines[6]["table"] == "products" and lines[6]["row_count"] == 2


def test_no_audit_log_by_default(service, tmp_path):
    service.run_query("SELECT 1")
    assert list(tmp_path.glob("*.jsonl")) == []


def test_unwritable_audit_log_fails_at_startup(tmp_path):
    with pytest.raises(StartupError, match="Cannot write the audit log"):
        AuditLog(tmp_path / "missing-dir" / "audit.jsonl")
