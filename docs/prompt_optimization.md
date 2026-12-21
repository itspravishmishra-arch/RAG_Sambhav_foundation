# Prompt optimisation and compression (`pipeline/prompting.py`)

Goal: fewer input tokens per request without losing what the model needs.

## What is done
| Step | Technique |
|---|---|
| Prompts | Short fixed templates (rules in one sentence each); no SQL in the answer prompt |
| Schema | OKF markdown -> one line per table: `orders(order_id integer PK, customer_id integer FK>customers.customer_id, ...) -- description`, plus truncated human notes. Type parameters dropped |
| Budget | `SCHEMA_TOKEN_BUDGET` (default 1500): tables are added in retrieval-rank order; ones that no longer fit are skipped |
| History | Last `HISTORY_TURNS` turns; answers cut to their first sentence (`HISTORY_CHARS`); SQL and rows dropped |
| Follow-ups | The rewrite call is skipped unless the question looks like a follow-up (<=4 words, or starts with "and/also/what about...", or has pronouns like "it/them/those") |
| Results | At most `LLM_ROWS` rows, `CELL_CHARS` per cell, floats rounded, PII masked, "showing X of Y" note |
| Shortcuts | Empty result, `CANNOT_ANSWER` and failed queries are answered without calling a model |

`trace.extra` records `schema_tokens_raw` vs `schema_tokens_sent` per request (typically a >50% cut on the sample schema).

## Configuration
`SCHEMA_TOKEN_BUDGET`, `HISTORY_TURNS`, `HISTORY_CHARS`, `LLM_ROWS`, `CELL_CHARS` (see `.env.example`).

## Trade-offs
- Compact schema drops sample rows and the markdown prose; the human **Notes** section is the place for business rules and is kept (300 chars max per table).
- Truncated results make the summary partial; the prompt says so ("showing 30 of 200"), the user still receives all rows in the table.
- Token estimates use `tiktoken` if installed, otherwise ~4 characters per token. Billing numbers come from provider usage data (see observability.md), not these estimates.
- The follow-up heuristic can miss an implicit follow-up (e.g. "Germany?" has 1 word so it is caught, but "revenue by month" after a country question is treated as new).

## Security-motivated prompt changes
- User text sits between question tags, declared untrusted; delimiter tags are stripped first.
- Free-text result cells (4+ words) are **datamarked** (words joined by `^`), the answer prompt says so and says never to follow instructions in the result; cells are capped at `CELL_CHARS`.
- Schema names and prose pass through identifier/tag sanitising.
- Context tables are listed alphabetically, so identical table sets give identical prompt prefixes (better provider prompt-cache reuse).
- Single-value results are answered exactly without a model call (`ANSWER_MODE=auto`).
