# Latency without losing accuracy

## Where the time goes
A cache miss costs: rewrite (follow-ups only) + embedding + SQL generation + database + answer generation. Model calls dominate; the database is usually milliseconds; embeddings are one network round trip.

## What was done, and its effect on accuracy
| Optimisation | Latency effect | Accuracy effect |
|---|---|---|
| **Exact answers for single values** (`ANSWER_MODE=auto`): a 1x1 result is answered as `customer count: 60` with no model call | removes one model call on count/sum/average questions | none: the value is copied from the result, it cannot be misquoted |
| **Fast/strong routing**: cheap model for simple SQL, rewrite, answer, classification; strong model for complex SQL and every repair | most requests avoid the slow model | simple questions are where small models are reliable; failures escalate to the strong model; verify with evals |
| **Semantic cache** with literal signature | whole request skipped on a hit | hits require the same literals and negations, so near-duplicates with different values never match |
| **One embedding call per question** (`MemoEmbeddings`): table search, cache lookup and cache write share it | removes 1-2 round trips on a miss | none |
| **Follow-up rewrite only when needed** | removes a model call from most turns | questions that look self-contained are not rewritten; the heuristic errs towards rewriting |
| **Compact schema within a token budget**, sorted by table name | fewer input tokens; identical table sets give identical prompt prefixes, which helps providers' automatic prompt caching | prompts keep columns, types, keys, join hints and human notes |
| **Result compression** (rows, cell length, datamarking) | fewer input tokens for the answer | the user still receives every row in the table; only the model's summary sees the shortened view |
| **Deterministic answers** for empty results, "cannot answer" and failed queries | no model call | exact |
| **Timeouts and retries** on model clients (`LLM_TIMEOUT_S`, `LLM_MAX_RETRIES`), request deadline, per-query database timeout | bounds the tail | none |
| Streaming of the answer | time to first token is recorded | none |

Deliberately not done: speculative multi-candidate SQL generation and multi-stage schema-linking chains. Research systems that do this gain accuracy points on benchmarks at several times the latency and cost; a single well-contexted call plus targeted repair is the better trade here. If your evals show accuracy gaps, add them behind `ROUTER`-style switches rather than on every request.

## Benchmark (simulated latencies)
`python -m pipeline.bench` replaces the models with fixed delays (fast 250 ms, strong 900 ms, embedding 80 ms) to show the structural effect. It cannot tell you provider speed.

| Configuration | p50 | p95 | mean | model calls / request |
|---|---|---|---|---|
| baseline: one model, model-written answers | 1807 | 1888 | 1822 | 2.0 |
| + exact answers for single values | 905 | 1889 | 1190 | 1.3 |
| + fast/strong routing | 255 | 1162 | 410 | 1.3 |
| + semantic cache | 0 | 668 | 108 | 0.25 |
| + shared embedding call | 0 | 588 | 94 | 0.25 |

(40 requests, a workload of seven questions with repeats; the hit rate depends entirely on repetition in your traffic.)

## Measure accuracy before and after on your own data
```bash
python -m pipeline.evals evals/sample_eval.jsonl --bundle okf_bundle --out before.json     # ANSWER_MODE=llm, no FAST_MODEL
ANSWER_MODE=auto FAST_MODEL=<cheap model> python -m pipeline.evals evals/sample_eval.jsonl --bundle okf_bundle --out after.json
```
Compare `execution_accuracy` and `latency_ms_p95`. Replace `sample_eval.jsonl` with 30-50 real questions and gold SQL. No accuracy claim for real models is made here: no live model was available while building this.

## Knobs
`ANSWER_MODE` (auto|llm|table), `FAST_MODEL`/`STRONG_MODEL`, `ROUTER_THRESHOLD`, `CACHE_*`, `SCHEMA_TOKEN_BUDGET`, `LLM_ROWS`, `LLM_TIMEOUT_S`, `LLM_MAX_RETRIES`, `REQUEST_TIMEOUT_S`, `SQL_TIMEOUT_MS`, `INJECTION_JUDGE` (adds a fast-model call only for borderline inputs).
