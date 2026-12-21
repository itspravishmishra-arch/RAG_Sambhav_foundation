"""MongoDB schema discovery for the OKF generator.

MongoDB has no declared schema and no declared relationships, so both are INFERRED from a sample of
documents per collection: field paths (nested objects up to 3 levels, arrays of objects), observed types,
how often each field is present, indexes, and likely references (a field like customer_id whose values
exist as _id in a collection called customers). Inferred facts are marked as such; have a person review them.
"""

from __future__ import annotations

import re
from collections import Counter, OrderedDict
from datetime import datetime

from bson.decimal128 import Decimal128
from bson.int64 import Int64
from bson.objectid import ObjectId

MAX_FIELDS = 120
MAX_DEPTH = 3
_REF = re.compile(r"^(.+?)(?:_id|Id|_ID|ID)$")


def type_of(value) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, Int64)):
        return "int"
    for kind, name in ((float, "double"), (str, "string"), (datetime, "date"), (ObjectId, "objectId"),
                       (Decimal128, "decimal"), (dict, "object"), (bytes, "binary")):
        if isinstance(value, kind):
            return name
    return "null" if value is None else type(value).__name__.lower()


def _collect(doc: dict, prefix: str, depth: int, seen: dict, in_array: bool, doc_seen: set[str]) -> None:
    for key, value in doc.items():
        path = f"{prefix}{key}"
        entry = seen.setdefault(path, {"types": Counter(), "elems": Counter(), "in_array": in_array, "values": [], "docs": 0})
        if path not in doc_seen:
            doc_seen.add(path)
            entry["docs"] += 1
        entry["types"][type_of(value)] += 1
        if isinstance(value, dict) and depth < MAX_DEPTH:
            _collect(value, path + ".", depth + 1, seen, in_array, doc_seen)
        elif isinstance(value, list):
            for item in value[:5]:
                entry["elems"][type_of(item)] += 1
                if isinstance(item, dict) and depth < MAX_DEPTH:
                    _collect(item, path + ".", depth + 1, seen, True, doc_seen)
        elif len(entry["values"]) < 50 and value is not None and not isinstance(value, dict):
            entry["values"].append(value)


def _type_label(info: dict) -> str:
    types = [t for t, _ in info["types"].most_common()]
    label = "|".join(t if t != "list" else f"array<{'|'.join(e for e, _ in info['elems'].most_common(2)) or 'any'}>" for t in types)
    return label or "any"


def _candidates(stem: str, names: list[str]) -> list[str]:
    stem = re.sub(r"[^a-z]", "", stem.lower())
    forms = {stem, stem + "s", stem + "es", (stem[:-1] + "ies") if stem.endswith("y") else stem}
    return [n for n in names if re.sub(r"[^a-z]", "", n.lower()) in forms]


def introspect_mongo(db, sample_size: int = 200) -> dict[str, dict]:
    """Return {collection: info} in the same shape the SQL introspection produces."""
    names = sorted(n for n in db.list_collection_names() if not n.startswith("system."))
    out: dict[str, dict] = OrderedDict()
    for name in names:
        coll = db[name]
        docs = list(coll.aggregate([{"$sample": {"size": sample_size}}])) if coll.estimated_document_count() else []
        seen: dict[str, dict] = OrderedDict()
        for doc in docs:
            _collect(doc, "", 1, seen, False, set())
        n = max(len(docs), 1)
        paths = sorted(seen, key=lambda p: (p.count("."), -seen[p]["docs"], p))[:MAX_FIELDS]
        columns = []
        for path in sorted(paths, key=list(seen).index):
            e = seen[path]
            present = min(1.0, e["docs"] / n)
            note = []
            if present < 0.995:
                note.append(f"present in {round(100 * present)}% of sampled documents")
            if e["in_array"]:
                note.append("inside an array: use $unwind first")
            columns.append({"name": path, "type": _type_label(e), "nullable": present < 0.995 or "null" in e["types"],
                            "note": "; ".join(note)})
        try:
            indexes = [", ".join(k for k, _ in spec["key"].items()) if hasattr(spec["key"], "items") else str(spec["key"])
                       for spec in coll.index_information().values()]
        except Exception:  # noqa: BLE001  (some servers/mocks do not expose index details)
            indexes = []
        total = coll.estimated_document_count()
        out[name] = {"columns": columns, "primary_key": ["_id"], "foreign_keys": [], "referenced_by": [],
                     "_seen": seen,
                     "summary": f"About {total:,} documents (sampled {len(docs)}). Indexed: {'; '.join(indexes) or 'unknown'}."}

    # Inferred references: customer_id / customerId whose sampled values exist as _id in a matching collection.
    for name, info in out.items():
        for path, e in info["_seen"].items():
            m = _REF.match(path.split(".")[-1])
            if not m or path.split(".")[-1] in ("_id", "id") or e["in_array"] or not e["values"]:
                continue
            for target in _candidates(m.group(1), [n for n in names if n != name]):
                values = e["values"]
                try:
                    hit = db[target].count_documents({"_id": {"$in": values}})
                except Exception:  # noqa: BLE001
                    continue
                if hit >= 0.8 * len(set(map(str, values))):
                    info["foreign_keys"].append({"column": path, "references_table": target, "references_column": "_id"})
                    for col in info["columns"]:
                        if col["name"] == path:
                            col["note"] = (col["note"] + "; " if col["note"] else "") + "reference to " + f"{target}._id (inferred)"
                    break
    for name, info in out.items():
        for fk in info["foreign_keys"]:
            out[fk["references_table"]]["referenced_by"].append(
                {"table": name, "column": fk["column"], "references_column": "_id"})
    for info in out.values():
        info.pop("_seen")
    return out
