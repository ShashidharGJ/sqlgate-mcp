import pytest
import sqlglot

from sqlgate_mcp.cli import main, parse_settings
from sqlgate_mcp.config import SQLGLOT_DIALECTS, StartupError, normalize_allow, split_allow, sqlglot_dialect
from sqlgate_mcp.db import Database


# ---- dialect mapping -------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("backend", "dialect"),
    [
        ("postgresql", "postgres"),
        ("mssql", "tsql"),
        ("mysql", "mysql"),
        ("mariadb", "mysql"),
        ("sqlite", "sqlite"),
        ("duckdb", "duckdb"),
        ("snowflake", "snowflake"),
        ("bigquery", "bigquery"),
        ("awsathena", "athena"),
    ],
)
def test_dialect_mapping(backend, dialect):
    assert sqlglot_dialect(backend) == dialect


def test_every_mapped_dialect_exists_in_sqlglot():
    for name in SQLGLOT_DIALECTS.values():
        sqlglot.Dialect.get_or_raise(name)


def test_dialect_override_and_unknown_backend():
    assert sqlglot_dialect("postgresql", "redshift") == "redshift"
    with pytest.raises(StartupError, match="--dialect"):
        sqlglot_dialect("somethingdb")
    with pytest.raises(StartupError, match="Unknown sqlglot dialect"):
        sqlglot_dialect("postgresql", "not-a-dialect")


def test_dialect_from_url(db_path):
    assert Database(f"sqlite:///{db_path}").dialect == "sqlite"
    assert Database(f"sqlite+pysqlite:///{db_path}").dialect == "sqlite"


# ---- allowlist -------------------------------------------------------------------------------
def test_split_allow():
    assert split_allow(["customers,orders", " products ", "", "a.b"]) == ("customers", "orders", "products", "a.b")


def test_normalize_allow_qualifies_bare_tables_with_the_default_schema():
    schemas = ["public", "analytics", "mart_eu"]
    entries = ["orders", "analytics", "public.users", "fct_*", "mart_*", "Analytics"]
    assert normalize_allow(entries, "public", schemas) == (
        "public.orders",
        "analytics",
        "public.users",
        "public.fct_*",
        "mart_*",
        "Analytics",
    )


def test_normalize_allow_leaves_schemaless_databases_alone():
    assert normalize_allow(["orders", "c*"], None, []) == ("orders", "c*")


# ---- CLI -------------------------------------------------------------------------------------
def test_cli_defaults():
    s = parse_settings(["--url", "sqlite:///x.db"], environ={})
    assert s.url == "sqlite:///x.db"
    assert (s.allow, s.max_rows, s.timeout, s.deny_select_star, s.audit_log, s.dialect) == (
        (),
        200,
        15.0,
        False,
        None,
        None,
    )


def test_cli_all_flags():
    s = parse_settings(
        [
            "--url",
            "postgresql://u@h/db",
            "--allow",
            "public",
            "--allow",
            "analytics.orders,analytics.users",
            "--max-rows",
            "50",
            "--timeout",
            "2.5",
            "--deny-select-star",
            "--audit-log",
            "/tmp/a.jsonl",
            "--dialect",
            "redshift",
        ],
        environ={},
    )
    assert s.allow == ("public", "analytics.orders", "analytics.users")
    assert (s.max_rows, s.timeout, s.deny_select_star, s.audit_log, s.dialect) == (
        50,
        2.5,
        True,
        "/tmp/a.jsonl",
        "redshift",
    )


def test_cli_url_from_env_and_flag_wins():
    assert parse_settings([], environ={"SQLGATE_MCP_URL": "sqlite:///env.db"}).url == "sqlite:///env.db"
    assert parse_settings(["--url", "sqlite:///flag.db"], environ={"SQLGATE_MCP_URL": "sqlite:///env.db"}).url == (
        "sqlite:///flag.db"
    )


@pytest.mark.parametrize(
    "argv", [[], ["--url", "sqlite:///x.db", "--max-rows", "0"], ["--url", "sqlite:///x.db", "--timeout", "-1"]]
)
def test_cli_rejects_bad_input(argv, capsys):
    with pytest.raises(SystemExit) as e:
        parse_settings(argv, environ={})
    assert e.value.code == 2
    if not argv:
        assert "SQLGATE_MCP_URL" in capsys.readouterr().err


def test_main_reports_startup_errors_without_a_traceback(tmp_path, capsys):
    assert main(["--url", f"sqlite:///{tmp_path / 'missing.db'}"]) == 2
    err = capsys.readouterr().err
    assert "SQLite database file not found" in err and "Traceback" not in err


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("not a url", "Not a valid SQLAlchemy database URL"),
        ("sqlite://", "needs a SQLite database file"),
        ("nosuchdb://u@h/db", "Could not create a database engine"),
    ],
)
def test_bad_urls(url, message):
    with pytest.raises(StartupError, match=message):
        Database(url, dialect="postgres")


def test_password_is_hidden_in_messages():
    with pytest.raises(StartupError) as e:
        Database("nosuchdb://user:hunter2@host/db", dialect="postgres")
    assert "hunter2" not in str(e.value)
