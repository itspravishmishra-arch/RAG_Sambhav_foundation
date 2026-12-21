import numpy as np
import pytest

from keyword_search import KeywordStore, tokenize
from langchain_core.documents import Document
from pipeline.cache import HashingEmbedder, MemoryBackend, SemanticCache
from pipeline.config import PipelineConfig
from pipeline.prompting import (build_context, compact_schema, compress_history, compress_result, estimate_tokens,
                                needs_rewrite, parse_columns)
from pipeline.routing import Router
from pipeline.schema import load_tables

VOCAB = {"customer", "order", "country", "product", "revenue"}


class Counting:
    def __init__(self):
        self.calls, self.inner = 0, HashingEmbedder()

    def embed_query(self, text):
        self.calls += 1
        return self.inner.embed_query(text)


def cos(a, b):
    a, b = np.array(a), np.array(b)
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))


# ------------------------------------------ semantic cache ------------------------------------------ #
def test_exact_repeat_needs_no_embedding_call():
    emb = Counting()
    c = SemanticCache(emb, vocab=VOCAB)
    c.put("How many customers do we have?", "s", {"a": 1})
    calls = emb.calls
    assert c.get("how many customers do we have", "s") == ({"a": 1}, 1.0)
    assert emb.calls == calls


def test_semantic_hit_respects_the_threshold():
    e = HashingEmbedder()
    q1, q2 = "How many customers do we have?", "What is the number of customers we have?"
    sim = cos(e.embed_query(q1), e.embed_query(q2))
    c = SemanticCache(e, threshold=sim - .01, vocab=VOCAB)
    c.put(q1, "s", {"a": 1})
    hit = c.get(q2, "s")
    assert hit and hit[1] == pytest.approx(sim, abs=1e-6)
    strict = SemanticCache(e, threshold=sim + .01, vocab=VOCAB)
    strict.put(q1, "s", {"a": 1})
    assert strict.get(q2, "s") is None


def test_different_values_or_negation_never_hit_even_when_embeddings_are_close():
    c = SemanticCache(HashingEmbedder(), threshold=-1, vocab=VOCAB)        # accept any similarity
    c.put("How many customers are in India?", "s", {"a": 1})
    assert c.get("How many customers are in Germany?", "s") is None
    assert c.get("How many customers are in India in 2025?", "s") is None
    c.put("customers who ordered", "s", {"a": 2})
    assert c.get("customers who never ordered", "s") is None
    assert c.get("how many customers are in india", "s")                   # same literals: hit


def test_scope_ttl_lru_and_outages():
    now = [0.0]
    c = SemanticCache(HashingEmbedder(), ttl_s=10, vocab=VOCAB, clock=lambda: now[0])
    c.put("How many customers do we have?", "scope-a", {"a": 1})
    assert c.get("How many customers do we have?", "scope-b") is None       # another access scope / schema version
    now[0] = 11
    assert c.get("How many customers do we have?", "scope-a") is None       # expired
    small = SemanticCache(HashingEmbedder(), vocab=VOCAB, backend=MemoryBackend(2), clock=lambda: now[0])
    for i, q in enumerate(["total revenue", "total orders", "total products"]):
        now[0] = 100 + i
        small.put(q, "s", {"i": i})
    assert len(small.backend.entries) == 2 and small.get("total revenue", "s") is None
    broken = type("E", (), {"embed_query": lambda self, t: (_ for _ in ()).throw(RuntimeError("down"))})()
    down = SemanticCache(broken)
    assert down.get("anything", "s") is None
    down.put("anything", "s", {})                                           # must not raise


def test_hit_rate():
    c = SemanticCache(HashingEmbedder(), vocab=VOCAB)
    c.put("total revenue", "s", {})
    c.get("total revenue", "s"), c.get("total orders", "s")
    assert c.hit_rate == 0.5


# ---------------------------------------------- routing ---------------------------------------------- #
def test_router_scores():
    r = Router(0.45)
    assert r.route("How many customers do we have?").tier == "fast"
    assert r.route("List products in the Books category").tier == "fast"
    assert r.route("Compare the monthly revenue growth trend per category and explain the reasons", 5).tier == "strong"
    assert r.route("What is the correlation between price and rating?").tier == "strong" or r.score("correlation", 1)[0] >= .3
    assert Router(0.45, enabled=False).route("How many customers?").reasons == ("routing-off",)


def test_router_tiebreak_only_in_the_uncertain_band():
    calls = []
    r = Router(0.45)
    uncertain = "What is the trend in orders"
    assert r.route(uncertain, classifier=lambda q: calls.append(q) or True).tier == "strong"
    assert r.route(uncertain, classifier=lambda q: False).tier == "fast"
    r.route("How many customers do we have?", classifier=lambda q: calls.append(q))
    assert len(calls) == 1                                                   # the clear case never calls the model


# ------------------------------------------- prompt compression ------------------------------------------- #
@pytest.fixture()
def tables(bundle):
    return load_tables(str(bundle))


def test_compact_schema_hides_unauthorized_fk_targets(tables):
    full = compact_schema(tables["orders"])
    assert "customer_id integer FK>customers.customer_id" in full and "order_id integer PK" in full
    hidden = compact_schema(tables["orders"], allowed={"orders"})
    assert "customers" not in hidden and "customer_id integer FK" in hidden


def test_context_is_much_smaller_than_the_raw_notes_and_respects_the_budget(tables):
    docs = list(tables.values())
    context, stats = build_context(docs, 10_000)
    assert stats["schema_tokens_sent"] < stats["schema_tokens_raw"] * 0.5 and stats["tables_sent"] == 6
    small, small_stats = build_context(docs, 120)
    assert 1 <= small_stats["tables_sent"] < 6 and estimate_tokens(small) <= 200


def test_notes_flow_into_the_compact_schema(tables):
    doc = tables["orders"]
    doc.body = doc.body.replace("_Add business notes here (valid values, units, gotchas). Text under this heading is "
                                "kept when the generator is re-run._", "status is one of pending, shipped")
    assert "notes: status is one of pending, shipped" in compact_schema(doc)
    assert "notes:" not in compact_schema(tables["customers"])             # placeholder text is dropped
    assert [c[0] for c in parse_columns(doc.body)][:2] == ["order_id", "customer_id"]


def test_history_compression():
    h = [(f"question {i}", f"First sentence {i}. Second sentence that is dropped. SELECT secret") for i in range(5)]
    out = compress_history(h, turns=2, max_chars=20)
    assert "question 3" in out and "question 4" in out and "question 2" not in out
    assert "Second sentence" not in out and "SELECT" not in out


def test_result_compression():
    rows = [(i, "x" * 200, 1.123456789) for i in range(50)]
    out = compress_result(["id", "txt", "val"], rows, max_rows=3, cell_chars=10)
    assert out.count("\n") == 4 and "(showing 3 of 50 rows)" in out and "x" * 11 not in out and "1.1235" in out
    assert compress_result(["a"], []) == "(no rows)"
    assert "[X]" in compress_result(["a"], [("secret",)], mask=lambda s: s.replace("secret", "[X]"))
    nested = '[{"month": "2026-04", "month_name": "Apr", "year": 2026, "planned_amount": 45000}]'
    cut = compress_result(["plan"], [(nested,)], cell_chars=80, spotlight=False)
    assert "4500…" not in cut and cut.endswith("planned_amount\": …")


@pytest.mark.parametrize("q,expected", [("and in India?", True), ("What about Germany", True), ("how many of them shipped", True),
                                        ("How many customers do we have?", False), ("Total revenue by category per month", False)])
def test_needs_rewrite(q, expected):
    assert needs_rewrite(q) is expected


# ------------------------------------------- keyword search ------------------------------------------- #
def test_tokenize_plurals_and_snake_case():
    assert tokenize("Customers' order_items, categories") == ["customer", "order", "item", "category"]


def test_keyword_ranking_filter_and_fallback():
    docs = [Document(page_content=t, metadata={"table": n}) for n, t in
            [("customers", "customer name country email"), ("orders", "order date status customer"),
             ("products", "product name price stock")]]
    s = KeywordStore()
    s.add_documents(docs)
    assert s.similarity_search("customers by country", k=1)[0].metadata["table"] == "customers"
    assert s.similarity_search("price of products", k=1)[0].metadata["table"] == "products"
    only = s.similarity_search("customers", k=3, filter=lambda d: d.metadata["table"] != "customers")
    assert "customers" not in [d.metadata["table"] for d in only]
    assert len(s.similarity_search("zzz qqq", k=2)) == 2                    # nothing matches: still returns something


# ------------------------------------------------ config ------------------------------------------------ #
def test_config_from_env(monkeypatch):
    for k, v in {"AUTH_MODE": "off", "CACHE_THRESHOLD": "0.8", "CACHE_TTL_S": "60", "DEV_ROLES": "a, b",
                 "METRICS_FILE": "off", "CACHE_ENABLED": "false", "PII_MODE": "block"}.items():
        monkeypatch.setenv(k, v)
    c = PipelineConfig.from_env(llm_rows=5)
    assert (c.auth_mode, c.cache_threshold, c.cache_ttl_s, c.dev_roles, c.metrics_file, c.cache_enabled, c.pii_mode, c.llm_rows) == \
           ("off", 0.8, 60, ("a", "b"), None, False, "block", 5)
    assert PipelineConfig().auth_mode == "jwt"                               # secure by default
