"""Tiny BM25 keyword search, used for table search when no embeddings service is chosen."""

from __future__ import annotations

import math
import re
from collections import Counter

_WORD = re.compile(r"[a-z0-9]+")
# Function words carry no schema meaning: left in, they make every database look equally relevant.
STOP = frozenset("""a an the is are was were be been of in on at to for and or what which who whom how do does did by with from this
that it its as each per all any me my our we you your i can show tell give list find get many much some there have has had than then
into out up about""".split())


def tokenize(text: str) -> list[str]:
    out = []
    for w in _WORD.findall(text.lower()):
        if w in STOP:
            continue
        if len(w) > 4 and w.endswith("ies"):
            w = w[:-3] + "y"
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


class KeywordStore:
    """Same two methods the pipeline uses on a vector store: add_documents, similarity_search."""

    def __init__(self, k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.docs, self.tf, self.df = [], [], Counter()

    def add_documents(self, documents):
        for doc in documents:
            tokens = tokenize(doc.page_content) + tokenize(doc.metadata.get("table", "")) * 2
            self.docs.append(doc)
            self.tf.append(Counter(tokens))
            self.df.update(set(tokens))

    def _scores(self, query: str, filter=None):
        n = len(self.docs)
        avg = sum(sum(t.values()) for t in self.tf) / max(n, 1)
        q = set(tokenize(query))
        scored = []
        for doc, tf in zip(self.docs, self.tf):
            if filter and not filter(doc):
                continue
            length = sum(tf.values())
            s = sum(math.log(1 + (n - self.df[t] + .5) / (self.df[t] + .5))
                    * tf[t] * (self.k1 + 1) / (tf[t] + self.k1 * (1 - self.b + self.b * length / avg))
                    for t in q if t in tf)
            scored.append((s, doc))
        return scored, q

    def similarity_search_with_score(self, query: str, k: int = 4, filter=None, **_):
        scored, _q = self._scores(query, filter)
        hits = [(d, float(s)) for s, d in sorted(scored, key=lambda x: -x[0]) if s > 0][:k]
        return hits or [(d, 0.0) for _, d in scored][:k]

    def similarity_search(self, query: str, k: int = 4, filter=None, **_):
        return [d for d, _ in self.similarity_search_with_score(query, k=k, filter=filter)]

    def best_score(self, query: str, filter=None) -> float:
        """Best BM25 score as a fraction of the best possible score for these query words (0..1)."""
        scored, q = self._scores(query, filter)
        ceiling = sum(math.log(1 + (len(self.docs) - self.df[t] + .5) / (self.df[t] + .5)) * (self.k1 + 1) for t in q if t in self.df)
        return max((s for s, _ in scored), default=0.0) / ceiling if ceiling else 0.0
