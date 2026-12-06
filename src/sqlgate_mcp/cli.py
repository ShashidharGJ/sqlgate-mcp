"""sqlgate-mcp --url URL [--allow SCHEMA_OR_TABLE ...] [--max-rows 200] [--timeout 15] [--deny-select-star]
[--audit-log PATH] [--dialect NAME]

Runs the MCP server over stdio. The URL can also come from $SQLGATE_MCP_URL, which keeps credentials out
of the MCP client's config arguments.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from collections.abc import Mapping, Sequence

from . import __version__
from .config import DEFAULT_MAX_ROWS, DEFAULT_TIMEOUT, Settings, StartupError, split_allow

ENV_URL = "SQLGATE_MCP_URL"


def _positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return n


def _seconds(value: str) -> float:
    n = float(value)
    if n < 0:
        raise argparse.ArgumentTypeError("must be 0 (no timeout) or more")
    return n


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="sqlgate-mcp",
        description="MCP server: read-only SQL access to any SQLAlchemy database, every query checked by sqlgate.",
    )
    p.add_argument("--url", help=f"SQLAlchemy database URL. Defaults to ${ENV_URL}.")
    p.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="SCHEMA_OR_TABLE",
        help="Schema or table the model may query. Repeatable; comma-separated lists and globs "
        "(analytics.fct_*) work. Default: every table the database user can read.",
    )
    p.add_argument(
        "--max-rows",
        type=_positive_int,
        default=DEFAULT_MAX_ROWS,
        help=f"Most rows a query returns (default {DEFAULT_MAX_ROWS}).",
    )
    p.add_argument(
        "--timeout",
        type=_seconds,
        default=DEFAULT_TIMEOUT,
        help=f"Per-query timeout in seconds, 0 to disable (default {DEFAULT_TIMEOUT:g}).",
    )
    p.add_argument("--deny-select-star", action="store_true", help="Block SELECT * (forces explicit columns).")
    p.add_argument("--audit-log", metavar="PATH", help="Append one JSON line per tool call to this file.")
    p.add_argument("--dialect", help="sqlglot dialect, if the one derived from the URL is wrong (e.g. redshift).")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def parse_settings(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> Settings:
    parser = build_parser()
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    url = args.url or env.get(ENV_URL)
    if not url:
        parser.error(f"a database URL is required: pass --url or set {ENV_URL}")
    return Settings(
        url=url,
        allow=split_allow(args.allow),
        max_rows=args.max_rows,
        timeout=args.timeout,
        deny_select_star=args.deny_select_star,
        audit_log=args.audit_log,
        dialect=args.dialect,
    )


def main(argv: Sequence[str] | None = None) -> int:
    settings = parse_settings(argv)
    # stdout carries the MCP protocol, so every log line goes to stderr.
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(name)s: %(message)s")
    log = logging.getLogger("sqlgate_mcp")
    log.setLevel(logging.INFO)

    from .server import build_server  # imported late so --help and --version stay fast
    from .service import SqlGateService

    try:
        service = SqlGateService.from_settings(settings)
    except StartupError as e:
        print(f"sqlgate-mcp: {e}", file=sys.stderr)
        return 2
    for warning in service.db.warnings():
        log.warning(warning)
    if not service.allow:
        log.warning("no --allow given: the model can query every table the database user can read")
    log.info("serving %s", service.summary())
    build_server(service).run("stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
