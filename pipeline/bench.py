"""Latency benchmark with SIMULATED model and embedding latencies (no API calls, no cost).

It cannot tell you how fast a provider is. It shows the structural savings of the design: model calls
and embedding round trips avoided, and where the remaining time goes. Run:
    python -m pipeline.bench [--requests 40] [--fast-ms 250] [--strong-ms 900] [--embed-ms 80]
"""

from __future__ import annotations

import argparse
import re
import statistics
import tempfile
import time
from pathlib import Path
from typing import ClassVar

from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.runnables import RunnableLambda

from create_sample_db import create_database
from okf_generator import build_bundle
from pipeline.config import PipelineConfig
from pipeline.orchestrator import ChatPipeline
from rag_sql_chatbot import make_engine

WORKLOAD = [   # (question, SQL the fake model writes)
    ("How many customers do we have?", "SELECT COUNT(*) AS customer_count FROM customers"),
    ("How many orders were cancelled?", "SELECT COUNT(*) AS cancelled_orders FROM orders WHERE status = 'cancelled'"),
    ("How many products do we sell?", "SELECT COUNT(*) AS product_count FROM products"),
    ("What is the average review rating?", "SELECT AVG(rating) AS avg_rating FROM reviews"),
    ("Customers by country please", "SELECT country, COUNT(*) AS n FROM customers GROUP BY country ORDER BY n DESC"),
    ("What are the top 5 products by revenue?", "SELECT p.name, SUM(oi.quantity * oi.unit_price) AS revenue FROM order_items oi JOIN products p "
                                                  "ON p.product_id = oi.product_id GROUP BY p.name ORDER BY revenue DESC LIMIT 5"),
    ("Compare the monthly revenue growth trend per category and explain the reasons",
     "SELECT c.name, strftime('%Y-%m', o.order_date) AS month, SUM(oi.quantity * oi.unit_price) AS revenue FROM orders o JOIN order_items oi "
     "ON oi.order_id = o.order_id JOIN products p ON p.product_id = oi.product_id JOIN categories c ON c.category_id = p.category_id GROUP BY 1, 2"),
]


class Sim:
    """Fake model: sleeps for its simulated latency and counts calls."""

    def __init__(self, ms: float):
        self.ms, self.calls = ms, 0
        self.llm = RunnableLambda(self._respond)

    def _respond(self, pv):
        self.calls += 1
        time.sleep(self.ms / 1000)
        t = pv.to_string()
        if "SQL query:" in t:
            q = re.search(r"<user_question>(.*?)</user_question>", t, re.S).group(1).strip()
            return next(sql for question, sql in WORKLOAD if question == q)
        if "Standalone question:" in t:
            return t.split("<user_question>")[1].split("</user_question>")[0]
        return "Here is a summary of the result."


class SlowEmbeddings(DeterministicFakeEmbedding):
    calls: ClassVar[int] = 0
    delay: ClassVar[float] = 0.0

    def embed_query(self, text):
        type(self).calls += 1
        time.sleep(self.delay)
        return super().embed_query(text)


def run(label: str, cfg: PipelineConfig, tiers: bool, n: int, ms: dict, victim) -> dict:
    url, bundle = victim
    strong, fast, emb = Sim(ms["strong"]), Sim(ms["fast"]), SlowEmbeddings(size=32)
    SlowEmbeddings.calls, SlowEmbeddings.delay = 0, ms["embed"] / 1000
    llms = {"strong": strong.llm, **({"fast": fast.llm} if tiers else {})}
    pipe = ChatPipeline.build(make_engine(url), str(bundle), emb, llms, {k: k for k in llms}, "sim", cfg)
    lat = []
    for i in range(n):
        question = WORKLOAD[(i * 3 + i // len(WORKLOAD)) % len(WORKLOAD)][0] if i % 4 else WORKLOAD[i % 2][0]   # repeats included
        t0 = time.perf_counter()
        r = pipe.handle(None, question, session=f"s{i}", limits=False)
        assert r.status == "ok", r.error
        lat.append((time.perf_counter() - t0) * 1000)
    lat.sort()
    return {"config": label, "p50_ms": round(statistics.median(lat)), "p95_ms": round(lat[int(.95 * (len(lat) - 1))]),
            "mean_ms": round(statistics.mean(lat)), "llm_calls_per_req": round((strong.calls + fast.calls) / n, 2),
            "embed_calls_per_req": round(SlowEmbeddings.calls / n, 2)}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(prog="python -m pipeline.bench")
    ap.add_argument("--requests", type=int, default=40)
    ap.add_argument("--fast-ms", type=float, default=250)
    ap.add_argument("--strong-ms", type=float, default=900)
    ap.add_argument("--embed-ms", type=float, default=80)
    a = ap.parse_args(argv)
    ms = {"fast": a.fast_ms, "strong": a.strong_ms, "embed": a.embed_ms}
    d = Path(tempfile.mkdtemp(prefix="bench-"))
    url = f"sqlite:///{d / 'shop.db'}"
    create_database(url)
    build_bundle(url, str(d / "bundle"), enrich=False)
    base = dict(auth_mode="off", metrics_file=None, rate_limit_per_min=0, rbac_file=str(d / "none"))
    w = (url, d / "bundle")
    rows = [
        run("baseline: one model, no cache, model-written answers", PipelineConfig(**base, cache_enabled=False, answer_mode="llm"), False, a.requests, ms, w),
        run("+ exact answers for single values (no model call)", PipelineConfig(**base, cache_enabled=False), False, a.requests, ms, w),
        run("+ fast/strong routing", PipelineConfig(**base, cache_enabled=False), True, a.requests, ms, w),
        run("+ semantic cache, separate embedding calls", PipelineConfig(**base, embedding_memo=False), True, a.requests, ms, w),
        run("+ shared embedding call (all optimisations)", PipelineConfig(**base), True, a.requests, ms, w),
    ]
    print(f"simulated latencies: fast {a.fast_ms:.0f} ms, strong {a.strong_ms:.0f} ms, embedding {a.embed_ms:.0f} ms; {a.requests} requests\n")
    print(f"{'configuration':<58}{'p50':>7}{'p95':>7}{'mean':>7}{'LLM/req':>9}{'emb/req':>9}")
    for r in rows:
        print(f"{r['config']:<58}{r['p50_ms']:>7}{r['p95_ms']:>7}{r['mean_ms']:>7}{r['llm_calls_per_req']:>9}{r['embed_calls_per_req']:>9}")
    return rows


if __name__ == "__main__":
    main()
