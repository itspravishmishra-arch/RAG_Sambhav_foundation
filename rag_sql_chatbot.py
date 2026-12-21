"""SQL engine (retrieval, validation, read-only execution) and the command-line chatbot.

The engine is stateless and RBAC-aware. Everything around it (auth, guardrails, cache, routing,
metrics) lives in pipeline/orchestrator.py.

Usage:
    python rag_sql_chatbot.py --database-url sqlite:///sample_shop.db --bundle okf_bundle_sample
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time
from dataclasses import dataclass, field

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import SQLAlchemyError

import providers
from okf_utils import load_env
from pipeline.guardrails import restore_pii
from pipeline.retrieval import SchemaRetriever
from pipeline.schema import TableDoc, load_tables, schema_version  # noqa: F401  (re-exported)
from pipeline.sqlpolicy import (DEFAULT_POLICY, SQLGLOT_DIALECTS, SQLPolicy, UnsafeQuery,  # noqa: F401
                                apply_row_limit, clean_sql, validate_sql)
from providers import ProviderError, explain_error

MAX_ROWS = 200
QUERY_TIMEOUT_MS = 15_000
CANNOT_ANSWER = "CANNOT_ANSWER"


_DEADLINES: dict[int, float] = {}


def make_engine(url: str, timeout_ms: int = QUERY_TIMEOUT_MS) -> Engine:
    """Engine that refuses writes and aborts slow queries, using whatever the database offers."""
    backend = make_url(url).get_backend_name()
    kwargs = {}
    if backend == "postgresql":
        kwargs["connect_args"] = {"options": f"-c statement_timeout={timeout_ms} -c default_transaction_read_only=on"}
    engine = create_engine(url, **kwargs)
    if backend == "sqlite":
        @event.listens_for(engine, "connect")
        def _sqlite_connect(conn, _):
            for pragma in ("query_only = ON", "trusted_schema = OFF"):
                conn.execute(f"PRAGMA {pragma}")
            # SQLite has no statement timeout: a progress handler aborts the query once its deadline passes.
            conn.set_progress_handler(lambda: int(time.monotonic() > _DEADLINES.get(id(conn), float("inf"))), 10_000)

        @event.listens_for(engine, "before_cursor_execute")
        def _arm(conn, cursor, statement, parameters, context, executemany):
            _DEADLINES[id(conn.connection.dbapi_connection)] = time.monotonic() + timeout_ms / 1000

        @event.listens_for(engine, "checkin")
        def _disarm(dbapi_conn, _):
            _DEADLINES.pop(id(dbapi_conn), None)
    elif backend in {"mysql", "mariadb"}:
        @event.listens_for(engine, "connect")
        def _mysql_connect(conn, _):
            cur = conn.cursor()
            cur.execute(f"SET SESSION MAX_EXECUTION_TIME={timeout_ms}")
            cur.execute("SET SESSION TRANSACTION READ ONLY")
            cur.close()
    return engine


def format_table(columns, rows, truncated: bool, max_rows: int) -> str:
    if not rows:
        return "(no rows returned)"
    lines = [" | ".join(columns)] + [" | ".join("NULL" if v is None else str(v) for v in r) for r in rows]
    if truncated:
        lines.append(f"... more rows exist; only the first {max_rows} are shown")
    return "\n".join(lines)


def short_error(exc: Exception) -> str:
    """One safe line. Database messages can echo attacker-controlled text (an identifier, a value),
    so only the error class and at most one identifier-like token are kept."""
    if isinstance(exc, UnsafeQuery):
        return str(exc)[:200]
    first = (str(getattr(exc, "orig", None) or exc).strip().splitlines() or ["unknown error"])[0]
    head, _, tail = first.partition(":")
    token = re.fullmatch(r"\s*([A-Za-z_][\w.]{0,40})\s*", tail)
    return (head.strip()[:80] + (f": {token.group(1)}" if token else "")).strip()


# -------------------------------------- the engine ------------------------------------------ #
@dataclass
class SQLOutcome:
    sql: str = ""
    columns: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    truncated: bool = False
    error: str = ""
    code: str = ""            # "" | policy | database
    attempts: int = 0
    cannot_answer: bool = False


class Text2SQLBot(SchemaRetriever):
    """Schema retrieval (RBAC-filtered), SQL validation, read-only execution, generate/repair loop."""

    def __init__(self, engine: Engine, embeddings, bundle_dir: str, top_k: int = 5, max_tables: int = 10,
                 max_rows: int = MAX_ROWS, max_retries: int = 2, policy: SQLPolicy = DEFAULT_POLICY):
        self.engine, self.policy = engine, policy
        self.max_rows, self.max_retries = max_rows, max_retries
        self.dialect = engine.dialect.name
        self.sqlglot_dialect = SQLGLOT_DIALECTS.get(self.dialect)
        self._init_schema(embeddings, bundle_dir, top_k, max_tables)

    def ping(self) -> None:
        with self.engine.connect() as conn:
            conn.execute(text("SELECT 1"))

    def make_restore(self, mapping: dict):
        """Function that puts redacted values back into the model's SQL (quoted literals only)."""
        return lambda sql: restore_pii(sql, mapping)

    def check_sql(self, sql: str, allowed: set[str] | None = None) -> str:
        names = {t.lower() for t in (self.table_names if allowed is None else allowed)}
        return apply_row_limit(validate_sql(sql, names, self.sqlglot_dialect, self.policy), self.max_rows, self.sqlglot_dialect)

    def execute(self, sql: str):
        statement = text(sql.replace(":", "\\:"))   # '10:30' must not look like a bind parameter
        with self.engine.connect() as conn:
            result = conn.execute(statement)
            columns, fetched = list(result.keys()), result.fetchmany(self.max_rows + 1)
        return columns, [tuple(r) for r in fetched[: self.max_rows]], len(fetched) > self.max_rows

    def run_sql_loop(self, question: str, context: str, allowed, call, restore=lambda s: s,
                     sanitize=lambda s: s) -> SQLOutcome:
        """Generate SQL, validate, run; on failure ask for a fix (up to max_retries).

        call(step, inputs, attempt) -> model text. `restore` puts redacted values back for execution
        only; the model and the returned outcome only ever see the redacted SQL.
        """
        out = SQLOutcome()
        sql = clean_sql(call("sql", {"dialect": self.dialect, "context": context, "question": question}, 0))
        for attempt in range(self.max_retries + 1):
            out.attempts = attempt + 1
            if sql.upper() == CANNOT_ANSWER:
                out.cannot_answer, out.error = True, ""
                return out
            out.sql = sql
            try:
                out.columns, out.rows, out.truncated = self.execute(self.check_sql(restore(sql), allowed))
                out.error, out.code = "", ""
                return out
            except (UnsafeQuery, SQLAlchemyError) as exc:
                out.error = sanitize(short_error(exc))
                out.code = "policy" if isinstance(exc, UnsafeQuery) else "database"
                if attempt == self.max_retries:
                    return out
                sql = clean_sql(call("repair", {"context": context, "question": question, "sql": sql,
                                                "error": out.error}, attempt + 1))
        return out


# ------------------------------------------ CLI --------------------------------------------- #
def print_response(resp, show_sql: bool, preview_rows: int = 10) -> None:
    if resp.status != "ok" and not resp.answer:
        print(f"\nBot: [{resp.status}] {resp.error}\n")
        return
    print(f"\nBot: {resp.answer}")
    if resp.status == "clarify":
        print("  (choose with /use NAME, then ask again)\n")
        return
    if show_sql and resp.sql:
        print(f"\n  Query: {resp.sql}")
    if resp.rows:
        table = format_table(resp.columns, resp.rows[:preview_rows], False, preview_rows)
        print("\n  " + table.replace("\n", "\n  "))
        if len(resp.rows) > preview_rows:
            print(f"  ... {len(resp.rows) - preview_rows} more rows not shown")
    m = resp.metrics
    cost = "n/a" if m.get("cost_usd") is None else f"${m['cost_usd']}"
    where = f"db={resp.database} | " if resp.database and resp.database != "default" else ""
    print(f"\n  [{where}{'cache hit' if resp.cache_hit else 'tier=' + (resp.tier or '-')} | {m.get('total_ms')} ms | "
          f"{m.get('in_tokens')}/{m.get('out_tokens')} tokens | cost {cost}"
          + (f" | flags: {', '.join(resp.flags)}" if resp.flags else "") + "]\n")


def main() -> None:
    load_env()
    parser = argparse.ArgumentParser(description="Chat with your database in plain English.")
    parser.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    parser.add_argument("--bundle", default="okf_bundle", help="Folder made by okf_generator.py")
    parser.add_argument("--databases", default=os.environ.get("DATABASES_FILE"),
                        help="config/databases.yaml: serve several databases at once (instead of --database-url)")
    parser.add_argument("--database", default=None, help="Start the chat on this database (several-database mode)")
    providers.add_cli_args(parser)
    parser.add_argument("--list-models", action="store_true", help="Show usable models for this provider, then exit")
    parser.add_argument("--token", default=os.environ.get("ACCESS_TOKEN"), help="OAuth2 access token (JWT)")
    parser.add_argument("--session", default="cli")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument("--max-tables", type=int, default=10)
    parser.add_argument("--max-rows", type=int, default=MAX_ROWS)
    parser.add_argument("--hide-sql", action="store_true")
    args = parser.parse_args()

    try:
        ai = providers.config_from_args(args, need_model=not args.list_models,
                                        need_embeddings=not args.list_models, interactive=sys.stdin.isatty())
        if args.list_models:
            print(providers.model_list_text(ai))
            return
        if not args.database_url and not args.databases:
            raise SystemExit("Set DATABASE_URL (or DATABASES_FILE) in .env or the environment, or pass --database-url / --databases.")
        from pipeline.orchestrator import ChatPipeline
        print("\n".join(ai.summary()))
        if providers.privacy_note(ai):
            print(f"NOTE: {providers.privacy_note(ai)}")
        print("Starting up (reading the table notes)...")
        sizes = dict(top_k=args.top_k, max_tables=args.max_tables, max_rows=args.max_rows)
        pipe = (ChatPipeline.from_registry(args.databases, ai, **sizes) if args.databases
                else ChatPipeline.from_settings(args.database_url, args.bundle, ai, **sizes))
    except (ProviderError, ValueError, FileNotFoundError) as err:
        raise SystemExit(str(err))
    except Exception as exc:  # bad key, unknown model, Ollama not running...
        hint = explain_error(ai.provider, str(exc))
        raise SystemExit(f"Could not start: {short_error(exc)}" + (f"\nHint: {hint}" if hint else ""))
    many = len(pipe.engines) > 1
    print(f"Ready: {sum(len(e.tables) for e in pipe.engines.values())} tables/collections in {len(pipe.engines)} database(s). "
          f"Commands: /reset  /stats  " + ("/databases  /use NAME|auto  " if many else "") + "exit\n")
    current = args.database

    while True:
        try:
            question = input("You: ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not question:
            continue
        if question.lower() in {"exit", "quit"}:
            break
        if question == "/reset":
            pipe.sessions.clear()
            print("Conversation cleared.\n")
        elif question == "/stats":
            print(pipe.metrics.report() + "\n")
        elif question == "/databases" and many:
            try:
                for d in pipe.accessible_databases(args.token):
                    print(f"  {d['name']} ({d['kind']}): {d['description']}" + ("   <- current" if d["name"] == current else ""))
            except Exception as exc:  # noqa: BLE001
                print(f"  {short_error(exc)}")
            print()
        elif question.startswith("/use") and many:
            name = question[4:].strip()
            current = None if name in {"", "auto"} else name
            print(f"Database: {current or 'chosen automatically from each question'}\n")
        else:
            print_response(pipe.handle(args.token, question, args.session, use_cache=not args.no_cache, database=current),
                           show_sql=not args.hide_sql)


if __name__ == "__main__":
    main()
