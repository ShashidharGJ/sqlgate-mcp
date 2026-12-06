"""The tools as plain Python. ``server.py`` exposes them over MCP; tests call them directly."""

from __future__ import annotations

import difflib
import threading
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError
from sqlgate import Policy, Verdict, check, enforce_limit
from sqlglot import exp

from .audit import AuditLog
from .config import Settings, StartupError, normalize_allow
from .db import Database, QueryFailed, Relation, TableMeta, error_message
from .models import CheckResult, ColumnInfo, ForeignKey, QueryResult, TableInfo, TableList

SAMPLE_MAX_ROWS = 20
OVERVIEW_MAX_TABLES = 100

HINTS = {
    "parse": "Fix the SQL so it is valid {dialect} syntax, then try again.",
    "statements": "Send exactly one SELECT statement per call, with nothing after it.",
    "read_only": "The server is read-only. Rewrite it as a single SELECT; WITH, joins, subqueries and UNION are fine.",
    "table": "Query only tables returned by list_tables, using the names it gives.",
    "system": "System catalogs are blocked. Use list_tables and describe_table to explore the schema instead.",
    "function": "Remove that function. Functions that read files, reach the network, sleep or change server "
    "state are blocked.",
    "star": "List the columns you need instead of *. describe_table shows the column names.",
}


class ToolCallError(ToolError):
    """A failure the model can act on. The message says what happened and how to fix it.

    ``kind`` is one of: blocked (sqlgate refused the SQL), not_found (unknown or disallowed table),
    database (the database rejected the query) or timeout. ``rule`` is the sqlgate rule when blocked.
    """

    def __init__(self, message: str, *, kind: str, rule: str = ""):
        super().__init__(message)
        self.kind = kind
        self.rule = rule


class SqlGateService:
    def __init__(
        self,
        db: Database,
        *,
        allow: tuple[str, ...] = (),
        max_rows: int = 200,
        deny_select_star: bool = False,
        audit: AuditLog | None = None,
    ):
        self.db = db
        self.max_rows = max_rows
        self.audit = audit or AuditLog(None)
        self.default_schema = db.introspector.default_schema()
        schemas = [s for s in db.introspector.schemas() if s]
        self.allow = normalize_allow(allow, self.default_schema, schemas)
        self.policy = Policy(
            dialect=db.dialect,
            allowed=self.allow,
            default_schema=self.default_schema,
            max_statements=1,
            deny_select_star=deny_select_star,
            max_limit=max_rows,
        )
        self._lock = threading.Lock()
        self._cache: list[Relation] | None = None

    @classmethod
    def from_settings(cls, settings: Settings) -> SqlGateService:
        db = Database(settings.url, timeout=settings.timeout, dialect=settings.dialect)
        db.ping()
        audit = AuditLog(settings.audit_log)
        try:
            return cls(
                db,
                allow=settings.allow,
                max_rows=settings.max_rows,
                deny_select_star=settings.deny_select_star,
                audit=audit,
            )
        except Exception as e:  # noqa: BLE001 - introspection can fail in driver-specific ways
            raise StartupError(f"Could not read the schema of {db.safe_url}: {error_message(e)}") from None

    # --- text for the model and the operator -------------------------------------------------------
    def instructions(self) -> str:
        d = self.db.dialect
        star = " SELECT * is not allowed: list the columns." if self.policy.deny_select_star else ""
        return (
            f"Read-only SQL access to a {d} database, guarded by sqlgate. Explore with list_tables (or the "
            "schema://overview resource) and describe_table, look at real values with sample_rows, then answer "
            f"with run_query. Write {d} SQL. Each query must be a single SELECT on tables from list_tables and "
            f"returns at most {self.max_rows} rows.{star} If a query is blocked, the error names the rule and "
            "how to fix it: change the query and try again."
        )

    def summary(self) -> str:
        allow = ", ".join(self.allow) if self.allow else "every table the database user can read"
        return (
            f"{self.db.safe_url} ({self.db.dialect}): {len(self._relations())} tables/views visible "
            f"(allow: {allow}); max_rows={self.max_rows}, timeout={self.db.timeout:g}s; "
            f"read-only layer: {self.db.read_only_mechanism}"
        )

    # --- helpers -----------------------------------------------------------------------------------
    def _schema_may_match(self, schema: str | None) -> bool:
        """Skip introspecting schemas no allowlist entry could match (saves time on big warehouses)."""
        if not self.allow or schema is None:
            return True
        low = schema.lower()
        return any(any(c in e for c in "*?[") or low in e.lower().split(".") for e in self.allow)

    def _probe(self, rel: Relation) -> str:
        return exp.select("1").from_(exp.table_(rel.name, db=rel.schema, quoted=True)).sql(dialect=self.db.dialect)

    def _relations(self, refresh: bool = False) -> list[Relation]:
        """Tables and views the policy allows, judged by sqlgate itself (so the rules can't drift)."""
        with self._lock:
            if self._cache is None or refresh:
                try:
                    found = [
                        rel
                        for schema in self.db.introspector.schemas()
                        if self._schema_may_match(schema)
                        for rel in self.db.introspector.relations(schema)
                        if check(self._probe(rel), self.policy).ok
                    ]
                except Exception as e:  # noqa: BLE001
                    raise ToolCallError(f"Could not list tables: {error_message(e)}", kind="database") from None
                self._cache = sorted(found, key=lambda r: r.qualified.lower())
            return self._cache

    def _resolve(self, table: str) -> Relation:
        wanted = "".join(ch for ch in table.strip() if ch not in '"`[]').lower()
        rels: list[Relation] = []
        for refresh in (False, True):
            rels = self._relations(refresh=refresh)
            exact = [r for r in rels if r.qualified.lower() == wanted]
            if exact:
                return exact[0]
            if "." not in wanted:
                same = [r for r in rels if r.name.lower() == wanted]
                default = [r for r in same if (r.schema or "").lower() == (self.default_schema or "").lower()]
                if len(same) == 1 or len(default) == 1:
                    return same[0] if len(same) == 1 else default[0]
                if same:
                    names = ", ".join(r.qualified for r in same)
                    raise ToolCallError(
                        f"Table `{table}` is ambiguous: {names}. Use the schema-qualified name.", kind="not_found"
                    )
        by_lower = {r.qualified.lower(): r.qualified for r in rels}
        close = difflib.get_close_matches(wanted, list(by_lower), n=3, cutoff=0.6)
        guess = f" Did you mean: {', '.join(by_lower[c] for c in close)}?" if close else ""
        raise ToolCallError(
            f"Table `{table}` is not available: it doesn't exist or isn't allowed on this server.{guess} "
            "Call list_tables to see the tables you can use.",
            kind="not_found",
        )

    def _describe(self, rel: Relation) -> TableMeta:
        try:
            return self.db.introspector.describe(rel)
        except Exception as e:  # noqa: BLE001
            raise ToolCallError(
                f"Could not read the definition of `{rel.qualified}`: {error_message(e)}", kind="database"
            ) from None

    def _hint(self, rule: str) -> str:
        return HINTS.get(rule, "Rewrite the query and try again.").format(dialect=self.db.dialect)

    def _blocked(self, v: Verdict) -> ToolCallError:
        msg = f"Query blocked by sqlgate (rule: {v.rule}): {v.reason}\nHow to fix: {self._hint(v.rule)}"
        return ToolCallError(msg, kind="blocked", rule=v.rule)

    def _failed(self, e: QueryFailed) -> ToolCallError:
        if e.timeout:
            return ToolCallError(
                f"Query timed out after {self.db.timeout:g}s and was cancelled.\nHow to fix: make it cheaper: "
                "filter on indexed columns, aggregate in SQL, or narrow the date range.",
                kind="timeout",
            )
        return ToolCallError(
            f"The database rejected the query: {e}\nHow to fix: check table and column names with describe_table "
            f"and use {self.db.dialect} syntax.",
            kind="database",
        )

    def _with_limit(self, sql: str, n: int) -> str:
        try:
            return enforce_limit(sql, n, self.db.dialect)
        except Exception:  # noqa: BLE001 - e.g. a bare VALUES list; the fetch below still caps the rows
            return sql

    def _run(self, tool: str, sql: str, *, max_rows: int, **audit: Any) -> QueryResult:
        verdict = check(sql, self.policy)
        if not verdict.ok:
            self.audit.write(tool, **audit, sql=sql, ok=False, rule=verdict.rule, reason=verdict.reason)
            raise self._blocked(verdict)
        # Ask for one row more than we return: if it arrives, the result was truncated.
        to_run = self._with_limit(sql, max_rows + 1)
        try:
            out = self.db.execute(to_run, max_rows)
        except QueryFailed as e:
            self.audit.write(tool, **audit, sql=sql, ok=False, error=str(e), timeout=e.timeout or None)
            raise self._failed(e) from None
        self.audit.write(
            tool,
            **audit,
            sql=sql,
            executed_sql=to_run if to_run != sql else None,
            ok=True,
            row_count=len(out.rows),
            truncated=out.truncated,
            elapsed_ms=out.elapsed_ms,
        )
        note = None
        if out.truncated:
            note = (
                f"Only the first {max_rows} rows are shown; the query matched more. Aggregate or filter in SQL, "
                "or use ORDER BY with LIMIT, to get the rows that matter."
            )
        return QueryResult(
            columns=out.columns,
            rows=out.rows,
            row_count=len(out.rows),
            truncated=out.truncated,
            elapsed_ms=out.elapsed_ms,
            note=note,
        )

    def _table_info(self, meta: TableMeta) -> TableInfo:
        visible = {r.qualified.lower() for r in self._relations()}
        return TableInfo(
            table=meta.relation.qualified,
            kind="view" if meta.relation.kind == "view" else "table",
            columns=[
                ColumnInfo(name=c.name, type=c.type, nullable=c.nullable, default=c.default, comment=c.comment)
                for c in meta.columns
            ],
            primary_key=meta.primary_key,
            foreign_keys=[
                ForeignKey(
                    columns=fk.columns, references=fk.referred.qualified, referenced_columns=fk.referred_columns
                )
                for fk in meta.foreign_keys
                if fk.referred.qualified.lower() in visible
            ],
            comment=meta.comment,
        )

    # --- tools -------------------------------------------------------------------------------------
    def list_tables(self) -> TableList:
        rels = self._relations(refresh=True)
        self.audit.write("list_tables", ok=True, count=len(rels))
        return TableList(
            tables=[r.qualified for r in rels if r.kind == "table"],
            views=[r.qualified for r in rels if r.kind == "view"],
        )

    def describe_table(self, table: str) -> TableInfo:
        try:
            rel = self._resolve(table)
            info = self._table_info(self._describe(rel))
        except ToolCallError as e:
            self.audit.write("describe_table", table=table, ok=False, error=str(e))
            raise
        self.audit.write("describe_table", table=rel.qualified, ok=True)
        return info

    def sample_rows(self, table: str, n: int = 5) -> QueryResult:
        limit = max(1, min(int(n), SAMPLE_MAX_ROWS, self.max_rows))
        try:
            rel = self._resolve(table)
            meta = self._describe(rel)
        except ToolCallError as e:
            self.audit.write("sample_rows", table=table, ok=False, error=str(e))
            raise
        # Explicit columns, so sampling still works when SELECT * is denied. Identifiers are quoted the
        # way the SQLAlchemy dialect quotes them (only when needed), which keeps case-folding databases
        # such as Snowflake and Oracle working; enforce_limit then writes LIMIT / TOP / FETCH FIRST.
        quote = self.db.engine.dialect.identifier_preparer
        cols = ", ".join(quote.quote(c.name) for c in meta.columns) or "*"
        source = (
            quote.quote(rel.name)
            if rel.schema is None
            else f"{quote.quote_schema(rel.schema)}.{quote.quote(rel.name)}"
        )
        sql = self._with_limit(f"SELECT {cols} FROM {source}", limit)
        result = self._run("sample_rows", sql, max_rows=limit, table=rel.qualified)
        if n > limit:
            result.note = f"n was capped at {limit}."
        return result

    def check_sql(self, sql: str) -> CheckResult:
        v = check(sql, self.policy)
        self.audit.write("check_sql", sql=sql, ok=v.ok, rule=v.rule or None, reason=v.reason or None)
        if v.ok:
            return CheckResult(ok=True, tables=v.tables)
        return CheckResult(ok=False, rule=v.rule, reason=v.reason, hint=self._hint(v.rule))

    def run_query(self, sql: str) -> QueryResult:
        return self._run("run_query", sql, max_rows=self.max_rows)

    def schema_overview(self) -> str:
        rels = self._relations(refresh=True)
        d = self.db.dialect
        lines = [
            f"# Database schema ({d})",
            "",
            f"{len(rels)} tables and views you can query. Write {d} SQL; each query returns at most "
            f"{self.max_rows} rows.",
            "",
        ]
        if not rels:
            lines.append("No tables are visible. Check the server's --allow list and the database user's grants.")
        visible = {r.qualified.lower() for r in rels}
        for rel in rels[:OVERVIEW_MAX_TABLES]:
            lines.append(f"## {rel.qualified}" + (" (view)" if rel.kind == "view" else ""))
            try:
                meta = self._describe(rel)
            except ToolCallError:
                lines += ["(could not read the columns)", ""]
                continue
            if meta.comment:
                lines.append(meta.comment)
            pk = set(meta.primary_key)
            refs = {
                col: f"{fk.referred.qualified}.{ref}"
                for fk in meta.foreign_keys
                if fk.referred.qualified.lower() in visible
                for col, ref in zip(fk.columns, fk.referred_columns)
            }
            for c in meta.columns:
                notes = ["primary key"] if c.name in pk else ([] if c.nullable else ["not null"])
                if c.name in refs:
                    notes.append(f"references {refs[c.name]}")
                if c.comment:
                    notes.append(c.comment)
                lines.append(f"- {c.name} {c.type}" + (f" ({', '.join(notes)})" if notes else ""))
            lines.append("")
        if len(rels) > OVERVIEW_MAX_TABLES:
            lines.append(f"...and {len(rels) - OVERVIEW_MAX_TABLES} more. Use list_tables and describe_table.")
        return "\n".join(lines).rstrip() + "\n"
