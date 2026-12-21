"""Offline evaluation: run a labelled question set through the full pipeline and score it.

Dataset (JSONL), one object per line:
  {"question": "...", "gold_sql": "SELECT ... (or a MongoDB query)", "expect": ["substring", ...], "database": "name (optional)"}
Scores: execution accuracy (generated vs gold result sets, order-insensitive), answer
substring accuracy, SQL validity, groundedness, latency, tokens, cost.

Run: python -m pipeline.evals evals/sample_eval.jsonl --database-url sqlite:///sample_shop.db --bundle okf_bundle_sample
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path


def _norm(v):
    if isinstance(v, (float, Decimal)):
        return round(float(v), 4)
    return v.strip() if isinstance(v, str) else v


def result_set(rows) -> Counter:
    return Counter(tuple(_norm(v) for v in row) for row in rows)


def load_dataset(path: str) -> list[dict]:
    return [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]


def _pct(xs, p):
    return round(sorted(xs)[max(0, -(-p * len(xs) // 100) - 1)], 1) if xs else None


def run_eval(pipeline, items: list[dict], token: str | None = None, concurrency: int = 4, delay_s: float = 0.0) -> dict:
    def one(args):
        i, item = args
        if delay_s > 0 and i > 0:
            time.sleep(delay_s)
        resp = pipeline.handle(token, item["question"], session=f"eval-{i}", use_cache=False, limits=False, database=item.get("database"))
        row = {"question": item["question"], "status": resp.status, "sql": resp.sql, "error": resp.error,
               "latency_ms": resp.metrics.get("total_ms"), "in_tokens": resp.metrics.get("in_tokens", 0),
               "out_tokens": resp.metrics.get("out_tokens", 0), "cost_usd": resp.metrics.get("cost_usd"),
               "tier": resp.tier, "sql_valid": resp.status == "ok" and bool(resp.sql) and not resp.error,
               "grounded": not any(f.startswith("ungrounded") for f in resp.flags)}
        if "gold_sql" in item:
            try:
                eng = pipeline.engines.get(item.get("database") or resp.database or pipeline.default_db, pipeline.engine)
                gold = eng.execute(eng.check_sql(item["gold_sql"]))[1]
                row["exec_match"] = row["sql_valid"] and result_set(gold) == result_set(resp.rows)
            except Exception as exc:  # noqa: BLE001  (a broken gold query is a dataset bug: report it)
                row["exec_match"], row["error"] = False, f"gold SQL failed: {exc}"
        if item.get("expect"):
            haystack = (resp.answer + " " + " ".join(str(c) for r in resp.rows for c in r)).lower()
            row["answer_match"] = all(str(e).lower() in haystack for e in item["expect"])
        return row

    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        rows = list(pool.map(one, enumerate(items)))
    rate = lambda key: (round(sum(r[key] for r in rows if key in r) / n, 3)   # noqa: E731
                        if (n := sum(1 for r in rows if key in r)) else None)
    lat = [r["latency_ms"] for r in rows if r["latency_ms"] is not None]
    costs = [r["cost_usd"] for r in rows]
    summary = {
        "n": len(rows), "execution_accuracy": rate("exec_match"), "answer_accuracy": rate("answer_match"),
        "sql_valid_rate": rate("sql_valid"), "groundedness_rate": rate("grounded"),
        "latency_ms_p50": _pct(lat, 50), "latency_ms_p95": _pct(lat, 95),
        "tokens": sum(r["in_tokens"] + r["out_tokens"] for r in rows),
        "cost_usd": None if any(c is None for c in costs) else round(sum(costs), 6),
        "failures": [{"question": r["question"], "sql": r["sql"], "error": r["error"]}
                     for r in rows if r.get("exec_match") is False or r.get("answer_match") is False],
    }
    report = {"summary": summary, "items": rows}
    pipeline.metrics.record_eval(report)
    return report


def main(argv=None) -> None:
    import providers
    from okf_utils import load_env
    from pipeline.orchestrator import ChatPipeline
    load_env()
    p = argparse.ArgumentParser(prog="python -m pipeline.evals")
    p.add_argument("dataset")
    p.add_argument("--database-url", default=os.environ.get("DATABASE_URL"))
    p.add_argument("--databases", default=os.environ.get("DATABASES_FILE"), help="databases.yaml (items may name a database)")
    p.add_argument("--bundle", default="okf_bundle")
    p.add_argument("--token", default=os.environ.get("ACCESS_TOKEN"))
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--delay", type=float, default=0.0, help="seconds to pause between items (useful for free-tier rate limits)")
    p.add_argument("--out", help="write the full report as JSON")
    providers.add_cli_args(p)
    args = p.parse_args(argv)
    try:
        ai = providers.config_from_args(args, interactive=sys.stdin.isatty())
        pipe = (ChatPipeline.from_registry(args.databases, ai) if args.databases
                else ChatPipeline.from_settings(args.database_url, args.bundle, ai))
    except (providers.ProviderError, ValueError, FileNotFoundError) as err:
        raise SystemExit(str(err))
    report = run_eval(pipe, load_dataset(args.dataset), args.token, args.concurrency, args.delay)
    print(json.dumps(report["summary"], indent=2, default=str))
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()
