"""Table documents loaded from the OKF bundle."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from okf_utils import iter_table_concepts


@dataclass
class TableDoc:
    name: str
    description: str
    tags: list
    body: str
    references: list      # tables this one has foreign keys to
    referenced_by: list   # tables with foreign keys to this one


def load_tables(bundle_dir: str) -> dict[str, TableDoc]:
    tables = {}
    for path, meta, body in iter_table_concepts(bundle_dir):
        name = str(meta.get("title") or path.stem)
        sql = next((meta[k] for k in ("sql", "mongo") if isinstance(meta.get(k), dict)), {})
        tables[name] = TableDoc(
            name=name,
            description=str(meta.get("description") or ""),
            tags=[str(t) for t in meta.get("tags") or []],
            body=body.strip(),
            references=[f["references_table"] for f in sql.get("foreign_keys") or []
                        if isinstance(f, dict) and f.get("references_table")],
            referenced_by=[r["table"] for r in sql.get("referenced_by") or []
                           if isinstance(r, dict) and r.get("table")],
        )
    if not tables:
        raise SystemExit(f"No table files found in '{bundle_dir}'. Run okf_generator.py first.")
    return tables


def schema_version(tables: dict[str, TableDoc]) -> str:
    """Changes whenever any table note changes, so cached answers die with the old schema."""
    digest = hashlib.sha1()
    for name in sorted(tables):
        digest.update(f"{name}\0{tables[name].body}\0".encode())
    return digest.hexdigest()[:10]
