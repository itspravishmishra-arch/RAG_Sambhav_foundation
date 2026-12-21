# Dynamic model routing (`pipeline/routing.py`)

Sends easy questions to a cheap/fast model and hard ones to a strong model.

## How it works
- A rule-based complexity score (no extra model call) in `[0, 1]`: weighted keyword rules (comparison, time-series, statistics, reasoning, cohort/rank, negation, subquery, forecast), question length, number of retrieved tables, minus a bonus for short "how many / list / show" patterns.
- `score >= ROUTER_THRESHOLD` -> **strong**, else **fast**.
- Optional tie-break (`ROUTER_LLM=true`): inside +/-0.15 of the threshold the fast model labels the question SIMPLE or COMPLEX (one short call).
- **Escalation**: repair attempts after a failed query always use the strong model.
- **Always fast**: follow-up rewriting, the answer summary, the classifier.
- Which model does the SQL is reported per request (`tier`) and aggregated in `/stats`.

## Configuration
| Variable | Meaning |
|---|---|
| `CHAT_MODEL` / `STRONG_MODEL` | strong model (`STRONG_MODEL` wins) |
| `FAST_MODEL` | fast model. OpenAI default preset: `gpt-4o-mini`. Any other provider: set it explicitly |
| `ROUTER_THRESHOLD` | default `0.45` |
| `ROUTER_LLM` | `true` enables the tie-break |

Routing is off (everything uses the strong model) when no fast model is configured or both names are equal. Both tiers use the same provider, key and base URL.

## Trade-offs
- Heuristics misroute some questions: a fast-model failure costs one retry on the strong model, a needless strong call costs money. Tune the threshold against `python -m pipeline.evals` results (execution accuracy per tier).
- Rules are English-centric; extend `_RULES` for other languages.
- Mixing providers per tier is not supported (one `LLM_PROVIDER`).
