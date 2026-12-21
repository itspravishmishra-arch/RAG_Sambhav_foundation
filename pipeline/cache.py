"""Semantic cache: reuse a past answer when a new question means the same thing.

A hit needs ALL of: same scope (schema version + access fingerprint), not expired,
same literal signature (values/numbers/negations), and cosine similarity >= threshold.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from dataclasses import dataclass

import numpy as np
from collections import OrderedDict

from langchain_core.embeddings import Embeddings

from keyword_search import tokenize

# Words that carry intent, not data. Anything else outside the schema vocabulary is treated as a
# literal (a value like "india" or "2025") that must match exactly for a cache hit.
_INTENT = set("""how many much number count total sum average avg mean top list show give find what which who whom
when where why per each by all the of in for to me my our we us i have has had do does did is are was were be been
there with from on at and or a an can you please get tell most least highest lowest best worst last first between
than more less over under also only just""".split())
_NEGATIONS = {"not", "no", "never", "without", "except", "excluding", "exclude", "none", "nor", "neither",
              "isn", "aren", "don", "doesn", "haven", "hasn", "didn", "t"}


class MemoEmbeddings(Embeddings):
    """Embeds each query text once. Table search and the semantic cache both embed the same question;
    sharing one call removes a network round trip from every cache miss."""

    def __init__(self, inner, size: int = 512):
        self.inner, self.size, self._memo, self._lock = inner, size, OrderedDict(), threading.Lock()

    def embed_query(self, text: str) -> list[float]:
        with self._lock:
            if text in self._memo:
                self._memo.move_to_end(text)
                return list(self._memo[text])
        vec = self.inner.embed_query(text)
        with self._lock:
            self._memo[text] = list(vec)
            while len(self._memo) > self.size:
                self._memo.popitem(last=False)
        return list(vec)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self.inner.embed_documents(texts)


class HashingEmbedder:
    """Offline stand-in for an embeddings service (hashed unigram + bigram vectors)."""

    def __init__(self, dim: int = 512):
        self.dim = dim

    def embed_query(self, text: str) -> list[float]:
        toks = re.findall(r"[a-z0-9]+", text.lower())
        v = np.zeros(self.dim)
        for t in toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:])]:
            h = int.from_bytes(hashlib.blake2b(t.encode(), digest_size=8).digest(), "big")
            v[h % self.dim] += 1 if (h >> 63) else -1
        return v.tolist()


@dataclass
class Entry:
    key: str
    scope: str
    sig: frozenset
    vec: np.ndarray
    payload: dict
    created: float
    last_used: float
    hits: int = 0


class MemoryBackend:
    """Brute-force in-memory store with LRU eviction. A Redis/FAISS adapter implements the same
    four methods (get, add, best, drop)."""

    def __init__(self, max_entries: int = 1000):
        self.entries: dict[str, Entry] = {}
        self.max = max_entries

    def get(self, key):
        return self.entries.get(key)

    def add(self, entry: Entry):
        self.entries[entry.key] = entry
        while len(self.entries) > self.max:
            self.entries.pop(min(self.entries.values(), key=lambda e: e.last_used).key)

    def best(self, vec, scope, sig, min_created):
        cand = [e for e in self.entries.values() if e.scope == scope and e.sig == sig and e.created >= min_created]
        if not cand:
            return None
        sims = np.stack([e.vec for e in cand]) @ vec
        i = int(sims.argmax())
        return float(sims[i]), cand[i]

    def drop(self, key):
        self.entries.pop(key, None)


class SemanticCache:
    def __init__(self, embedder, threshold=0.92, ttl_s=300, vocab=frozenset(), backend=None, clock=time.time):
        self.embedder, self.threshold, self.ttl = embedder, threshold, ttl_s
        self.vocab, self.backend, self.clock = frozenset(vocab), backend or MemoryBackend(), clock
        self.lookups = self.hits = 0
        self._lock, self._memo = threading.Lock(), {}

    # -- helpers ---------------------------------------------------------------------------
    def signature(self, query: str) -> frozenset:
        sig = set()
        for tok in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", query.lower()):
            if tok in _NEGATIONS:
                sig.add("not")
            elif tok not in _INTENT and not set(tokenize(tok)) <= self.vocab and tok not in self.vocab:
                sig.add(tok)
        return frozenset(sig)

    def _key(self, query: str, scope: str) -> str:
        return hashlib.sha1((scope + "\0" + " ".join(re.findall(r"\w+", query.lower()))).encode()).hexdigest()

    def _embed(self, query: str) -> np.ndarray:
        v = np.asarray(self.embedder.embed_query(query), dtype=float)
        n = np.linalg.norm(v)
        return v / n if n else v

    # -- API -------------------------------------------------------------------------------
    def get(self, query: str, scope: str):
        """Return (payload, similarity) or None."""
        key, now = self._key(query, scope), self.clock()
        with self._lock:
            self.lookups += 1
            entry = self.backend.get(key)
            if entry and now - entry.created <= self.ttl:        # exact repeat: no embedding call needed
                return self._hit(entry, 1.0, now)
            if entry:
                self.backend.drop(key)
        try:
            vec = self._embed(query)
        except Exception:
            return None                                          # embedding outage = miss, never an error
        with self._lock:
            if len(self._memo) > 256:
                self._memo.clear()
            self._memo[key] = vec
            found = self.backend.best(vec, scope, self.signature(query), now - self.ttl)
            if found and found[0] >= self.threshold:
                return self._hit(found[1], found[0], now)
        return None

    def _hit(self, entry: Entry, score: float, now: float):
        entry.hits += 1
        entry.last_used = now
        self.hits += 1
        return entry.payload, score

    def put(self, query: str, scope: str, payload: dict) -> None:
        key, now = self._key(query, scope), self.clock()
        vec = self._memo.pop(key, None)
        if vec is None:
            try:
                vec = self._embed(query)
            except Exception:
                return
        with self._lock:
            self.backend.add(Entry(key, scope, self.signature(query), vec, payload, now, now))

    @property
    def hit_rate(self) -> float:
        return self.hits / self.lookups if self.lookups else 0.0
