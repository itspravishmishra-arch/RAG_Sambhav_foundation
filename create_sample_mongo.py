"""Fill a MongoDB database with the same fake online shop as create_sample_db.py, in document form:
orders embed their line items, products carry their category name, references are ObjectIds.

    python create_sample_mongo.py --database-url mongodb://localhost:27017/sample_shop [--force]
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime

from bson import ObjectId

from create_sample_db import build_rows

NAMES = ["customers", "products", "orders", "reviews"]


def seed(db, force: bool = False) -> dict[str, int]:
    """Create and fill the sample collections. Returns {collection: document_count}."""
    existing = set(db.list_collection_names()) & set(NAMES)
    if existing and not force:
        raise SystemExit(f"These collections already exist: {', '.join(sorted(existing))}.\n"
                         "Use --force to delete and recreate them (this erases their data).")
    for name in NAMES:
        db.drop_collection(name)
    rows = build_rows()
    day = lambda s: datetime.fromisoformat(s)                                  # noqa: E731
    category = {c["category_id"]: c["name"] for c in rows["categories"]}
    cid = {c["customer_id"]: ObjectId() for c in rows["customers"]}
    pid = {p["product_id"]: ObjectId() for p in rows["products"]}
    items = defaultdict(list)
    for it in rows["order_items"]:
        items[it["order_id"]].append({"product_id": pid[it["product_id"]], "quantity": it["quantity"], "unit_price": float(it["unit_price"])})
    docs = {
        "customers": [{"_id": cid[c["customer_id"]], "full_name": c["full_name"], "email": c["email"], "city": c["city"],
                       "country": c["country"], "signup_date": day(c["signup_date"])} for c in rows["customers"]],
        "products": [{"_id": pid[p["product_id"]], "name": p["name"], "category": category[p["category_id"]],
                      "unit_price": float(p["unit_price"]), "stock_quantity": p["stock_quantity"]} for p in rows["products"]],
        "orders": [{"_id": ObjectId(), "order_number": o["order_id"], "customer_id": cid[o["customer_id"]],
                    "order_date": day(o["order_date"]), "status": o["status"], "items": items[o["order_id"]]} for o in rows["orders"]],
        "reviews": [{"_id": ObjectId(), "product_id": pid[r["product_id"]], "customer_id": cid[r["customer_id"]], "rating": r["rating"],
                     "comment": r["comment"], "created_at": day(r["created_at"])} for r in rows["reviews"]],
    }
    for name, documents in docs.items():
        db[name].insert_many(documents)
    db.orders.create_index("customer_id")
    db.reviews.create_index("product_id")
    return {name: len(documents) for name, documents in docs.items()}


def main() -> None:
    from mongo_engine import make_database
    parser = argparse.ArgumentParser(description="Create a sample shop database in MongoDB.")
    parser.add_argument("--database-url", default="mongodb://localhost:27017/sample_shop")
    parser.add_argument("--force", action="store_true", help="Drop and recreate the sample collections if they exist")
    args = parser.parse_args()
    for name, count in seed(make_database(args.database_url), args.force).items():
        print(f"  {name}: {count} documents")


if __name__ == "__main__":
    main()
