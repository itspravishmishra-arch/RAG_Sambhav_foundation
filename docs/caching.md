# Semantic caching (`pipeline/cache.py`)

Skips retrieval, SQL generation, execution and the answer model when an equivalent question was answered recently.

## How it works
1. Key = the *standalone* question (follow-ups are rewritten first) + **scope**.
2. **Scope** = `schema_version : access_fingerprint`. Editing any table note, or a different role set, means a different scope, so cached answers never cross schema versions or permission boundaries.
3. Lookup order: exact normalized-text match (no embedding call) -> embed the query -> best cosine similarity among entries with the same scope, unexpired, and the same **literal signature**.
4. **Literal signature**: words that are neither intent words ("how many", "top") nor schema words (tables, columns, descriptions) - i.e. values like `india`, `2025`, plus negations. "Customers in India" and "customers in Germany" embed almost identically but have different signatures, so they never share an entry.
5. Only successful answers are stored (SQL valid, no prompt-leak flag). Entry = answer, SQL, rows, tables.

Embedder = the configured embeddings model; with `EMBEDDING_PROVIDER=none` a local hashing embedder is used (no API calls). An embedding outage is a cache miss, never an error.

## Configuration
| Variable | Default | Meaning |
|---|---|---|
| `CACHE_ENABLED` | `true` | master switch (`--no-cache` per CLI run, `use_cache=False` per call) |
| `CACHE_THRESHOLD` | `0.92` | minimum cosine similarity |
| `CACHE_TTL_S` | `300` | entry lifetime; bounds how stale data-backed answers can be |
| `CACHE_MAX_ENTRIES` | `1000` | LRU capacity |

## Trade-offs
- Higher threshold = fewer wrong hits, lower hit rate. The signature rule is deliberately conservative: a paraphrase using an unfamiliar word is a miss, never a wrong answer.
- Cached rows can be up to `CACHE_TTL_S` old. Lower the TTL for fast-changing data.
- RBAC is table-level, so entries are shared by users with the same access scope. If you add row-level security, add the user id to the scope.
- `MemoryBackend` is per-process. For several workers, implement the four-method backend interface (`get`, `add`, `best`, `drop`) over Redis or FAISS and pass it as `SemanticCache(backend=...)`. Not provided here.
- Each miss costs one embedding call (reused by `put`).

## Changes after red-teaming
- Flagged input (`suspicious:*`, `injection:*`) neither reads nor writes the cache, so a crafted question cannot plant an answer for others.
- Table search and the cache share one embedding call per question (`EMBEDDING_MEMO`, default on).

## Several databases
Every database has its own cache; the scope also contains the database name, so identical wording asked of two databases never shares an entry.
