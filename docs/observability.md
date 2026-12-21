# Observability and evaluation (`pipeline/observability.py`, `pipeline/evals.py`)

## Per request (`Response.metrics`, one JSON line in `METRICS_FILE`, default `logs/requests.jsonl`)
| Field | Meaning |
|---|---|
| `total_ms` | request start -> response ready |
| `ttft_ms` | request start -> first token of the streamed **answer** from the model. Cache hits: equals `total_ms`. `null` when no model answer was streamed (blocked, error, empty result, cannot-answer) |
| `in_tokens`, `out_tokens` | summed over every model call. **Exact** when the provider returns usage (LangChain `usage_metadata`); otherwise estimated and `tokens_estimated=true` |
| `llm_calls[]` | per call: step, tier, provider, model, tokens, `estimated`, latency |
| `cost_usd` | tokens x price. `null` when a model has no price entry (never guessed); local Ollama = 0 |
| `cache_hit`, `tier`, `route_score` | caching and routing outcome |
| `schema_tokens_raw/sent` | prompt-compression effect |
| `sql_ok`, `retries`, `empty_result`, `grounded`, `flags` | online quality signals (valid SQL, retries needed, empty result, answer figures verified against rows, guardrail flags) |

Privacy: user ids are hashed; question text is **not** logged unless `LOG_QUESTIONS=true` (and is PII-redacted).

## Aggregates
`/stats` in the CLI or `pipeline.metrics.summary()`: request counts by status, **cache hit rate**, latency and TTFT p50/p95, token totals, cost, tier mix, quality rates, last eval.

## Pricing
`config/pricing.example.yaml` -> copy, fill in **current** prices, set `PRICING_FILE`. Built-in defaults for two OpenAI models are illustrative only.

## Offline evaluation
```bash
python -m pipeline.evals evals/sample_eval.jsonl --database-url sqlite:///sample_shop.db --bundle okf_bundle_sample
```
Dataset lines: `{"question", "gold_sql", "expect": [substrings]}`. Reports **execution accuracy** (generated vs gold result sets, order-insensitive), answer accuracy, SQL validity, groundedness, latency p50/p95, tokens, cost, plus a failure list. The summary is appended to `logs/evals.jsonl`. Evals bypass the cache.

## Trade-offs
- TTFT is measured on the model stream, but the answer is buffered until output guardrails pass, so the *user-visible* first byte is `total_ms`. Stream to the user only if you accept unvalidated text.
- Streamed calls report usage only for providers that include it in the stream; otherwise estimates are flagged.
- `grounded` is a numeric check (figures in the answer exist in the rows), not a full factuality judge. Add an LLM judge to `evals.py` if you need one.

## Additions
- `error_code` (`policy`, `database`, `timeout`, `internal`, `blocked`, `rate_limited`, ...) and `error_detail` are logged; callers see generic text.
- `rate_limited` is a request status and appears in `by_status`; `retry_after_s` is logged.
- With `ANSWER_MODE=auto`, single-value answers have `ttft_ms` equal to the time the exact answer was ready, with no model call.
- `python -m pipeline.bench` measures the structural latency effect with simulated model delays.

## Several databases
Each record carries `database` and `db_route` (`explicit`, `single`, `sticky`, `score`, `model`); `/stats` shows `by_database`. Clarification requests count as status `clarify`.
