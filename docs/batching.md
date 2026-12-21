# Asynchronous batching (`pipeline/batch.py`)

For work nobody is waiting on: bulk summaries, bulk embeddings (ingestion), offline jobs.

## Architecture
`JobStore` (SQLite, durable) -> `Worker` -> `Backend`
- **JobStore**: `submit`, `claim` (queued -> running), `finish`, `fail` (requeue until `max_attempts`, then `failed`), `recover` (running -> queued after a crash).
- **Worker**: claims `batch_size` jobs, runs the backend, records per-job results, retries failures with backoff. A backend crash requeues the whole batch.
- **LocalBackend**: asyncio, bounded concurrency (`--concurrency`), optional rate cap (`--rate` req/s), any LangChain provider.
- **OpenAIBatchBackend**: OpenAI Batch API. Uploads JSONL (`custom_id`, `/v1/chat/completions` or `/v1/embeddings`), polls until the batch finishes (completion window `24h`), parses the output file per job. Cheaper than real-time calls and higher rate limits, but asynchronous: finishes within the window, not in seconds. Verify current pricing and limits with the provider.

Job kinds: `llm` (payload `prompt`), `embed` (payload `texts`).

## Usage
```bash
python -m pipeline.batch submit --kind llm --file docs.txt --template "Summarise in 3 bullets: {text}"
python -m pipeline.batch run --concurrency 8 --rate 5            # or: --backend openai-batch
python -m pipeline.batch status
python -m pipeline.batch results --out summaries.jsonl
```
`--db` (default `logs/jobs.db`) selects the queue. `run --forever` keeps polling.

## Trade-offs
- At-least-once delivery: a crash after a provider call but before `finish` repeats that job. Keep jobs idempotent.
- The multi-step chat pipeline cannot use a provider batch API (each step depends on the previous one). Offline evals (`pipeline/evals.py`) therefore run the real pipeline with thread concurrency; use the batch backends for single-prompt workloads.
- `openai-batch` needs `LLM_PROVIDER=openai` without a custom base URL. It is tested against a fake client only, not the live service.
- SQLite is fine for one machine; use a real queue (SQS, Redis, Postgres `SKIP LOCKED`) for several workers.
