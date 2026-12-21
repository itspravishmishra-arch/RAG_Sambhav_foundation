# Pipeline architecture

A question travels through the stages below. Each stage is a separate module and fails closed: a rejected request never reaches the model or the database. **Design rule: the model is untrusted.** Everything that matters for security (authentication, table access, SQL policy, output scrubbing, limits) happens outside the model. See [docs/red_team.md](docs/red_team.md).

```mermaid
flowchart TD
    U[Request + OAuth2 token] --> A[1 AuthN: JWT validation]
    A -->|invalid| X1[401]
    A --> L[2 Abuse limits: rate, daily token budget]
    L -->|exceeded| X4[429]
    L --> R[3 RBAC: allowed tables for the roles]
    R -->|no access| X2[403]
    R --> G[4 Input guard: normalise, injection score, delimiter strip, PII placeholders<br/>optional judge for borderline]
    G -->|blocked| X3[400]
    G --> DB[5 Which database: named, only one visible, sticky, best fit, model tie-break, or ask]
    DB --> Q[5b Follow-up rewrite - fast model, only if needed; rewrite re-checked]
    Q --> C{6 Semantic cache<br/>scope = schema + access<br/>flagged input skips it}
    C -->|hit| OUT
    C -->|miss| RT[7 Retrieval: RBAC pre-filter + FK expansion]
    RT --> RO[8 Router: fast or strong]
    RO --> P[9 Prompt build: compact sanitised schema, delimited question]
    P --> S[10 SQL loop: model writes SQL -> restore PII in literals -> SQL policy -> run read-only with timeout<br/>on error: strong model repairs with a sanitised error]
    S --> AN[11 Answer: exact for single values, else fast model on datamarked, masked result]
    AN --> OG[12 Output guard: scrub HTML/links/URLs, secrets, PII, check figures]
    OG --> W[13 Cache write]
    W --> OUT[Response: generic errors only]
    X1 & X2 & X3 & X4 & OUT --> M[(Metrics: latency, TTFT, tokens, cost, cache, flags, error_code)]
```

```
token -> authN -> limits -> RBAC -> input guard -> rewrite? -> cache --hit--> response
                                                                 |miss
 retrieval(RBAC) -> router -> prompt -> model SQL -> SQL policy -> read-only run (timeout)
        ^                                    ^____ repair (strong) ____|
 answer (exact | fast model) -> output guard -> cache put -> response         all paths -> metrics
```

One pipeline can serve several databases: stage 5 below picks one (named by the caller, the only one visible, the previous one for follow-ups, best fit, a constrained model tie-break, or a question back to the user), and everything after it uses that database's own notes, cache, history and access rules ([docs/multi_database.md](docs/multi_database.md)).

Each database can be SQL or MongoDB: the engine behind stages 7 and 10 is chosen by the connection URL (`mongo_engine.py`, [docs/mongodb.md](docs/mongodb.md)); every other stage is shared.

## Walkthrough
1. **AuthN** (`auth.py`) - bearer JWT: signature, `exp`, `iss`, `aud`, `sub`; algorithm allow-list; size cap. Failure: `unauthorized`.
2. **Abuse limits** (`ratelimit.py`) - per-user token bucket and optional daily token budget. Failure: `rate_limited` (HTTP 429 with `Retry-After`).
3. **RBAC** - roles -> set of allowed tables, carried through every later stage. Empty set: `forbidden`.
4. **Input guard** (`guardrails.py`) - NFKC normalisation, invisible-character and Unicode-tag handling, injection scoring over normalised views (homoglyphs, spacing, leetspeak, base64, nine languages), our delimiter tags stripped, PII replaced by stable placeholders. Borderline scores can go to a fast-model judge (`INJECTION_JUDGE`). Blocked input never reaches a model.
5. **Rewrite** - for follow-ups only, the fast model produces a standalone question from compressed history; the result is guard-checked again.
6. **Semantic cache** (`cache.py`) - key = standalone question; scope = schema version + access fingerprint; a hit needs similarity >= threshold and identical literals. Flagged input skips the cache entirely.
7. **Retrieval** (`rag_sql_chatbot.py`) - embedding or keyword search with the RBAC filter applied before scoring, then FK neighbours, also filtered. The question is embedded once for search and cache.
8. **Routing** (`routing.py`) - complexity score picks the fast or strong model for SQL generation.
9. **Prompt build** (`prompting.py`) - one-line-per-table schema with sanitised identifiers inside a token budget, FK targets outside the allowed set hidden, user text between question tags.
10. **SQL loop** - model SQL -> PII restored inside quoted literals only -> **SQL policy** (`sqlpolicy.py`: one read-only SELECT, allowed tables and functions, linked joins, no recursion, size and depth limits) -> SQL rendered from the validated tree without comments and with a clamped LIMIT -> run on a read-only connection with a timeout. Failures return to the strong model with the error class only (up to two repairs).
11. **Answer** - empty and "cannot answer" results use fixed text; single values are answered exactly without a model call; everything else goes to the fast model with rows compressed, PII-masked and free text datamarked.
12. **Output guard** - removes HTML, markdown images/links, URLs, secrets and PII the user did not type; checks that figures exist in the data.
13. **Cache write + metrics** - clean, successful answers are cached. Every request emits one metrics record; callers only ever see generic error messages.

## Where things live
| Concern | Code | Doc |
|---|---|---|
| Cache | `pipeline/cache.py` | [docs/caching.md](docs/caching.md) |
| Routing | `pipeline/routing.py` | [docs/routing.md](docs/routing.md) |
| Prompt optimisation and spotlighting | `pipeline/prompting.py` | [docs/prompt_optimization.md](docs/prompt_optimization.md) |
| Batching | `pipeline/batch.py` | [docs/batching.md](docs/batching.md) |
| Observability, evals | `pipeline/observability.py`, `pipeline/evals.py` | [docs/observability.md](docs/observability.md) |
| AuthN/AuthZ, abuse limits | `pipeline/auth.py`, `pipeline/ratelimit.py`, `config/rbac.yaml` | [docs/security_rbac.md](docs/security_rbac.md) |
| SQL policy | `pipeline/sqlpolicy.py` | [docs/security_rbac.md](docs/security_rbac.md) |
| Guardrails | `pipeline/guardrails.py` | [docs/guardrails.md](docs/guardrails.md) |
| Red team | `redteam/` | [docs/red_team.md](docs/red_team.md) |
| Latency | `pipeline/bench.py` | [docs/latency.md](docs/latency.md) |
| HTTP service, deployment | `server.py`, `Dockerfile` | [docs/deployment.md](docs/deployment.md) |
| Orchestration | `pipeline/orchestrator.py` | this file |

## Run it
```bash
pip install -r requirements.txt && cp .env.example .env          # set provider + key; AUTH_MODE=off for local use
python create_sample_db.py && python okf_generator.py --output okf_bundle_sample
python rag_sql_chatbot.py --bundle okf_bundle_sample              # chat; /stats shows metrics
python -m redteam                                                 # attack suite (exit 1 on any breach)
python -m pipeline.bench                                          # simulated latency ablation
pytest                                                            # offline test suite incl. red team
pip install -r requirements-server.txt && uvicorn server:create_app --factory   # HTTP API
```
