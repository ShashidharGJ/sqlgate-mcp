"""Tool results. They are pydantic models so MCP clients also get an output schema."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, model_serializer


class _Result(BaseModel):
    @model_serializer(mode="wrap")
    def _drop_none(self, handler: Any) -> dict[str, Any]:
        # Optional fields that are unset are left out, which keeps results short for the model.
        return {k: v for k, v in handler(self).items() if v is not None}


class TableList(_Result):
    tables: list[str] = Field(description="Tables you can query, named as they should be written in SQL.")
    views: list[str] = Field(description="Views you can query.")


class ColumnInfo(_Result):
    name: str
    type: str
    nullable: bool
    default: str | None = None
    comment: str | None = None


class ForeignKey(_Result):
    columns: list[str]
    references: str = Field(description="The referenced table.")
    referenced_columns: list[str]


class TableInfo(_Result):
    table: str
    kind: Literal["table", "view"]
    columns: list[ColumnInfo]
    primary_key: list[str]
    foreign_keys: list[ForeignKey] = Field(description="Only keys that point at tables you can query.")
    comment: str | None = None


class QueryResult(_Result):
    columns: list[str]
    rows: list[list[Any]] = Field(description="One list of values per row, in column order.")
    row_count: int = Field(description="Rows returned (after the row limit).")
    truncated: bool = Field(description="True if the query had more rows than the server's row limit.")
    elapsed_ms: float
    note: str | None = None


class CheckResult(_Result):
    ok: bool
    rule: str | None = Field(None, description="The sqlgate rule that blocked the query.")
    reason: str | None = None
    hint: str | None = Field(None, description="How to change the query so it passes.")
    tables: list[str] = Field(default_factory=list, description="Tables the query reads (when ok).")
