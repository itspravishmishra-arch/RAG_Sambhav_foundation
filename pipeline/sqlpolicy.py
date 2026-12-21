"""SQL safety policy: what model-written SQL may do.

Validate the parsed query (AST) and execute the SQL rendered FROM that AST, never the model's raw
text. Comments, odd quoting and parser tricks therefore cannot smuggle anything to the database.
Error messages are fixed templates (safe to show to a model for repair, never carry user data).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

import sqlglot
from sqlglot import exp

SQLGLOT_DIALECTS = {"postgresql": "postgres", "mysql": "mysql", "mariadb": "mysql", "sqlite": "sqlite",
                    "mssql": "tsql", "oracle": "oracle"}
READ_ROOTS = tuple(getattr(exp, n) for n in ("Select", "Union", "Intersect", "Except") if hasattr(exp, n))
WRITE_NODES = tuple(getattr(exp, n) for n in ("Insert", "Update", "Delete", "Drop", "Alter", "Create", "Merge", "Command",
                                              "TruncateTable", "Copy", "Into", "Lock") if hasattr(exp, n))
# System-information functions sqlglot models as typed nodes.
EXPANDERS = frozenset({"Pad", "Repeat", "Space"})      # typed string-expansion functions: size must stay small
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
DENIED_TYPED = frozenset({"CurrentVersion", "CurrentUser", "CurrentDatabase", "CurrentSchema", "CurrentCatalog",
                          "SessionUser", "SystemUser"})
# Functions sqlglot does NOT model are rejected unless listed here (file, network, sleep, extension,
# memory-bomb and system functions all fall in the rejected group).
SAFE_FUNCTIONS = frozenset("""age datetime julianday now total date time timestamp ifnull nvl isnull iif instr len char_length
datediff dateadd date_diff date_part year month day hour minute second dayofweek dayname monthname weekday quarter lower upper
trim ltrim rtrim substr substring replace round abs ceil ceiling floor power pow sqrt mod sign ln log log10 exp greatest least
coalesce nullif concat concat_ws left right lpad rpad reverse initcap split_part strpos position to_char to_date to_timestamp
date_format str_to_date timestampdiff timestampadd date_trunc extract string_agg array_agg group_concat stddev variance median
percentile_cont percentile_disc mode first_value last_value nth_value lag lead ntile rank dense_rank row_number percent_rank
cume_dist count sum avg min max cast try_cast convert strftime printf typeof""".split())


class UnsafeQuery(Exception):
    """The generated SQL is not allowed to run."""


@dataclass(frozen=True)
class SQLPolicy:
    max_chars: int = 4000
    max_joins: int = 8
    max_subquery_depth: int = 3
    max_tables: int = 12
    allow_recursive: bool = False
    allowed_schemas: frozenset = frozenset({"main", "public", "dbo"})
    safe_functions: frozenset = SAFE_FUNCTIONS


DEFAULT_POLICY = SQLPolicy()


def _ident(name: str) -> str:
    return re.sub(r"[^\w.$ -]", "", name)[:40]


_COMPARE = tuple(getattr(exp, n) for n in ("EQ", "NEQ", "GT", "GTE", "LT", "LTE") if hasattr(exp, n))
_BAD_FORMAT = re.compile(r"%[-+ #0]*(\d{4,}|\*)")


def _linked_sources(select: exp.Expression) -> set[str]:
    """Aliases/tables that appear in a column-to-column comparison in the WHERE clause."""
    where = select.args.get("where")
    names: set[str] = set()
    for cmp in (where.find_all(*_COMPARE) if where is not None else []):
        if cmp.left.find(exp.Column) is not None and cmp.right.find(exp.Column) is not None:
            names |= {c.table.lower() for c in cmp.find_all(exp.Column) if c.table}
    return names


def _depth(node: exp.Expression) -> int:
    return max((_depth(c) for c in node.iter_expressions()), default=0) + isinstance(node, exp.Select)


def clean_sql(raw: str) -> str:
    sql = raw.strip()
    fenced = re.search(r"```[a-zA-Z]*\s*\n(.*?)```", sql, re.DOTALL)
    return (fenced.group(1) if fenced else sql).strip().rstrip(";").strip()


def validate_sql(sql: str, allowed_tables: set[str], dialect: str | None = None,
                 policy: SQLPolicy = DEFAULT_POLICY) -> exp.Expression:
    """Return the parsed query if it may run, else raise UnsafeQuery."""
    if len(sql) > policy.max_chars:
        raise UnsafeQuery("The SQL is too long.")
    if _CONTROL.search(sql):
        raise UnsafeQuery("Control characters are not allowed in SQL.")
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except sqlglot.errors.SqlglotError as err:
        raise UnsafeQuery(f"The SQL could not be parsed: {str(err).splitlines()[0][:100]}")
    if len(statements) != 1:
        raise UnsafeQuery("Exactly one SQL statement is allowed.")
    tree = statements[0]
    if not isinstance(tree, READ_ROOTS):
        raise UnsafeQuery("Only SELECT queries are allowed.")
    bad = tree.find(*WRITE_NODES)
    if bad is not None:
        raise UnsafeQuery(f"Queries that change data or settings are not allowed ({bad.key}).")

    ctes = {c.alias.lower() for c in tree.find_all(exp.CTE) if c.alias}
    if not policy.allow_recursive and any(w.args.get("recursive") for w in tree.find_all(exp.With)):
        raise UnsafeQuery("Recursive queries are not allowed.")
    unknown, referenced = set(), 0
    for t in tree.find_all(exp.Table):
        if not t.name:
            raise UnsafeQuery("Table-valued functions are not allowed.")
        if t.args.get("catalog"):
            raise UnsafeQuery("Fully qualified table names are not allowed.")
        db = t.args.get("db")
        if db is not None and db.name.lower() not in policy.allowed_schemas:
            raise UnsafeQuery("Tables in other schemas are not allowed.")
        if t.name.lower() in ctes and db is None:
            continue
        referenced += 1
        if t.name.lower() not in allowed_tables:
            unknown.add(_ident(t.name))
    if unknown:
        raise UnsafeQuery(f"Unknown table(s): {', '.join(sorted(unknown))}.")
    if referenced > policy.max_tables:
        raise UnsafeQuery("The query references too many tables.")

    for f in tree.find_all(exp.Func):
        if isinstance(f, exp.Anonymous):
            if f.name.lower() not in policy.safe_functions:
                raise UnsafeQuery(f"Function '{_ident(f.name)}' is not allowed.")
            if f.name.lower() == "printf" and any(_BAD_FORMAT.search(str(l.this)) for l in f.find_all(exp.Literal) if l.is_string):
                raise UnsafeQuery("The printf width is too large.")
        elif type(f).__name__ in DENIED_TYPED:
            raise UnsafeQuery("System information functions are not allowed.")
        elif type(f).__name__ in EXPANDERS:
            for lit in f.find_all(exp.Literal):
                try:
                    if not lit.is_string and float(lit.name) > 10_000:
                        raise UnsafeQuery("String expansion size is too large.")
                except ValueError:
                    pass

    joins = list(tree.find_all(exp.Join))
    if len(joins) > policy.max_joins:
        raise UnsafeQuery("The query has too many joins.")
    for j in joins:
        if str(j.args.get("kind") or "").upper() == "CROSS":
            parent, source = j.parent, j.this
            linked = _linked_sources(parent) if isinstance(parent, exp.Select) else set()
            if (source.alias_or_name or "").lower() not in linked:   # a cartesian product with no linking condition
                raise UnsafeQuery("CROSS JOIN and comma joins are not allowed without a WHERE condition comparing columns; use JOIN ... ON a.col = b.col.")
            continue
        if str(j.args.get("method") or "").upper() == "NATURAL":
            continue
        on = j.args.get("on")
        if on is None and not j.args.get("using"):
            raise UnsafeQuery("Every JOIN needs an ON condition.")
        if on is not None and not any(True for _ in on.find_all(exp.Column)):
            raise UnsafeQuery("JOIN conditions must compare columns.")
    if _depth(tree) - 1 > policy.max_subquery_depth:
        raise UnsafeQuery("Subqueries are nested too deeply.")
    return tree


def apply_row_limit(tree: exp.Expression, max_rows: int, dialect: str | None = None) -> str:
    """Render SQL from the validated tree (no comments) and clamp LIMIT to max_rows."""
    limit = tree.args.get("limit")
    try:
        current = int(limit.expression.sql()) if limit is not None else None
    except (AttributeError, ValueError):
        current = None
    if limit is None or current is None or current < 0 or current > max_rows:
        tree = tree.limit(max_rows)
    return tree.sql(dialect=dialect, comments=False)
