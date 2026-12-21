"""MongoDB engine: the counterpart of Text2SQLBot for MongoDB (same surface, so the pipeline treats both alike).

Retrieval, RBAC filtering, the generate/repair loop and PII restoration work as for SQL. The model writes a
JSON aggregation query; pipeline/mongopolicy.py validates it; the validated structure is executed with a
server-side time limit, no disk use, and a capped result. Use a database user with only the `read` role.
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from bson.decimal128 import Decimal128
from bson.objectid import ObjectId
from pymongo.errors import PyMongoError

from pipeline.mongopolicy import DEFAULT_POLICY, MongoPolicy, MongoQuery, clean_mql, finalize, validate_query
from pipeline.retrieval import SchemaRetriever
from pipeline.sqlpolicy import UnsafeQuery
from rag_sql_chatbot import CANNOT_ANSWER, MAX_ROWS, QUERY_TIMEOUT_MS, SQLOutcome

CELL_CHARS = 500


def is_mongo_url(url: str | None) -> bool:
    return bool(url) and url.startswith(("mongodb://", "mongodb+srv://"))


def make_database(url: str, timeout_ms: int = QUERY_TIMEOUT_MS):
    """Connect and return the database named in the URL (or MONGODB_DATABASE)."""
    import pymongo
    from pymongo.uri_parser import parse_uri
    name = parse_uri(url).get("database") or os.environ.get("MONGODB_DATABASE")
    if not name:
        raise ValueError("Put the database name in the MongoDB URL (mongodb://host/dbname) or set MONGODB_DATABASE.")
    client = pymongo.MongoClient(url, serverSelectionTimeoutMS=5000, socketTimeoutMS=timeout_ms + 5000,
                                 appname="text2sql-chatbot", retryWrites=False)
    return client[name]


def mongo_error(exc: Exception) -> str:
    """Error class and server error name only: server messages can echo query text."""
    name = (getattr(exc, "details", None) or {}).get("codeName") if hasattr(exc, "details") else None
    return f"{type(exc).__name__}: {name}" if name else type(exc).__name__


def _cell(value) -> object:
    if isinstance(value, ObjectId):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal128):
        return str(value.to_decimal())
    if isinstance(value, (dict, list)):
        return json.dumps(value, default=lambda o: str(_cell(o)))[:CELL_CHARS]
    if isinstance(value, bytes):
        return value.hex()[:CELL_CHARS]
    return value


def flatten(docs: list[dict]) -> tuple[list[str], list[tuple]]:
    """Documents -> (columns, rows). Nested objects/arrays become compact JSON text in one cell."""
    columns: list[str] = []
    for doc in docs:
        columns += [k for k in doc if k not in columns]
    return columns, [tuple(_cell(doc.get(c)) for c in columns) for doc in docs]


class MongoEngine(SchemaRetriever):
    dialect = "mongodb"

    def __init__(self, db, embeddings, bundle_dir: str, top_k: int = 5, max_tables: int = 10, max_rows: int = MAX_ROWS,
                 max_retries: int = 2, policy: MongoPolicy = DEFAULT_POLICY, timeout_ms: int = QUERY_TIMEOUT_MS):
        self.db, self.max_rows, self.max_retries, self.policy, self.timeout_ms = db, max_rows, max_retries, policy, timeout_ms
        self._init_schema(embeddings, bundle_dir, top_k, max_tables)

    def ping(self) -> None:
        self.db.command("ping")

    def check_sql(self, text: str, allowed: set[str] | None = None) -> MongoQuery:
        """Validate and cap. (Named like the SQL engine's method so callers need not care which database it is.)"""
        names = set(self.table_names if allowed is None else allowed)
        return finalize(validate_query(text, names, self.policy), self.max_rows)

    def execute(self, query: MongoQuery):
        cursor = self.db[query.collection].aggregate(query.pipeline, maxTimeMS=self.timeout_ms, allowDiskUse=False,
                                                     comment="text2sql-chatbot")
        docs = list(cursor)
        truncated = len(docs) > self.max_rows
        columns, rows = flatten(docs[: self.max_rows])
        return columns, rows, truncated

    def make_restore(self, mapping: dict):
        """Put redacted values back into string values of the VALIDATED query (structure cannot change)."""
        def walk(node):
            if isinstance(node, dict):
                return {k: walk(v) for k, v in node.items()}
            if isinstance(node, list):
                return [walk(v) for v in node]
            if isinstance(node, str):
                for token, raw in mapping.items():
                    node = node.replace(token, raw)
            return node
        return (lambda q: MongoQuery(q.collection, walk(q.pipeline))) if mapping else (lambda q: q)

    def run_sql_loop(self, question: str, context: str, allowed, call, restore=lambda q: q,
                     sanitize=lambda s: s) -> SQLOutcome:
        """Generate a query, validate, run; on failure ask for a fix (up to max_retries)."""
        out = SQLOutcome()
        text = clean_mql(call("mql", {"context": context, "question": question}, 0))
        for attempt in range(self.max_retries + 1):
            out.attempts = attempt + 1
            if text.upper() == CANNOT_ANSWER:
                out.cannot_answer, out.error = True, ""
                return out
            out.sql = text
            try:
                out.columns, out.rows, out.truncated = self.execute(restore(self.check_sql(text, allowed)))
                out.error, out.code = "", ""
                return out
            except (UnsafeQuery, PyMongoError) as exc:
                out.error = sanitize(str(exc)[:200] if isinstance(exc, UnsafeQuery) else mongo_error(exc))
                out.code = "policy" if isinstance(exc, UnsafeQuery) else "database"
                if attempt == self.max_retries:
                    return out
                text = clean_mql(call("mql_repair", {"context": context, "question": question, "sql": text,
                                                     "error": out.error}, attempt + 1))
        return out
