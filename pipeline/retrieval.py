"""Schema retrieval shared by every database engine (SQL and MongoDB): which documents (tables or
collections) are relevant to a question, filtered by what the caller may see."""

from __future__ import annotations

import re

from langchain_core.documents import Document
from langchain_core.vectorstores import InMemoryVectorStore

from keyword_search import KeywordStore, tokenize
from pipeline.prompting import parse_columns
from pipeline.schema import load_tables, schema_version


_PLACEHOLDER = re.compile(r"_Add business notes here.*?_", re.S)    # boilerplate present in every file: not a signal


class SchemaRetriever:
    def _init_schema(self, embeddings, bundle_dir: str, top_k: int, max_tables: int) -> None:
        self.top_k, self.max_tables = top_k, max_tables
        self.tables = load_tables(bundle_dir)
        self.table_names = list(self.tables)
        self.schema_version = schema_version(self.tables)
        self._table_tokens = {n: set(tokenize(n)) for n in self.tables}
        self._field_tokens = {
            n: set(tokenize(" ".join(d.tags)) + [t for col, _, _ in parse_columns(d.body) for t in tokenize(col)])
            for n, d in self.tables.items()
        }
        self.store = KeywordStore() if embeddings is None else InMemoryVectorStore(embeddings)
        self.store.add_documents([
            Document(page_content=f"{d.name}\n{d.description}\nTags: {', '.join(d.tags)}\n{_PLACEHOLDER.sub('', d.body)}"[:6000],
                     metadata={"table": d.name}) for d in self.tables.values()])

    def vocab(self) -> set[str]:
        """Schema words (names, columns, descriptions); the semantic cache treats everything else as a value."""
        words = set()
        for d in self.tables.values():
            words.update(tokenize(d.name) + tokenize(d.description) + tokenize(" ".join(d.tags)))
            for name, _, _ in parse_columns(d.body):
                words.update(tokenize(name))
        return words

    def _rerank(self, question: str, hits: list[tuple[Document, float]]) -> list[str]:
        """Two-stage schema reranker: rebalance Stage-1 recall with collection-name and field overlap."""
        if len(hits) <= 1:
            return [d.metadata["table"] for d, _ in hits]
        q_tokens = set(tokenize(question))
        if not q_tokens:
            return [d.metadata["table"] for d, _ in hits[:self.top_k]]
        max_raw = max((max(0.0, float(s)) for _, s in hits), default=0.0)
        scored = []
        for idx, (doc, raw) in enumerate(hits):
            name = doc.metadata["table"]
            s1 = (max(0.0, float(raw)) / max_raw) if max_raw > 0 else 0.0
            t_tokens = self._table_tokens.get(name) or set(tokenize(name))
            overlap = len(q_tokens & t_tokens)
            name_score = (0.7 * (overlap / len(t_tokens)) + 0.3 * (overlap / len(q_tokens))) if (t_tokens and overlap) else 0.0
            f_tokens = self._field_tokens.get(name, set())
            field_score = (len(q_tokens & f_tokens) / len(q_tokens)) if f_tokens else 0.0
            total = 0.50 * s1 + 0.40 * name_score + 0.10 * field_score
            scored.append((total, -idx, name))
        scored.sort(reverse=True)
        ordered = []
        for _, _, name in scored:
            if name not in ordered:
                ordered.append(name)
            if len(ordered) >= self.top_k:
                break
        return ordered

    def retrieve(self, question: str, allowed: set[str] | None = None) -> list[str]:
        """Best-matching documents (two-stage recall + schema rerank), then FK neighbours.
        Unauthorized ones are filtered out BEFORE scoring and can never come back through FK expansion."""
        ok = (lambda n: True) if allowed is None else (lambda n: n in allowed)
        keep = lambda d: ok(d.metadata["table"])
        pool_k = min(len(self.tables), max(self.top_k * 4, 25))
        if hasattr(self.store, "similarity_search_with_score"):
            raw_hits = self.store.similarity_search_with_score(question, k=pool_k, filter=keep)
        else:
            raw_hits = [(d, 1.0 - i * 0.01) for i, d in enumerate(self.store.similarity_search(question, k=pool_k, filter=keep))]
        filtered = [(d, s) for d, s in raw_hits if ok(d.metadata["table"])]
        ordered = self._rerank(question, filtered)
        seeds = list(ordered)
        for group in ([t for s in seeds for t in self.tables[s].references],
                      [t for s in seeds for t in self.tables[s].referenced_by]):
            for name in group:
                if len(ordered) >= self.max_tables:
                    return ordered
                if name in self.tables and ok(name) and name not in ordered:
                    ordered.append(name)
        return ordered

    def best_score(self, question: str, allowed: set[str] | None = None) -> float:
        """How well the question fits this database (0..1-ish), among the documents the caller may see."""
        keep = (lambda d: True) if allowed is None else (lambda d: d.metadata["table"] in allowed)
        if hasattr(self.store, "best_score"):
            return self.store.best_score(question, keep)
        hits = self.store.similarity_search_with_score(question, k=1, filter=keep)
        return max(0.0, float(hits[0][1])) if hits else 0.0
