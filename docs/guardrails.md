# Guardrails and jailbreak defense (`pipeline/guardrails.py`)

## Before the model (`InputGuard`)
1. Normalize: Unicode NFKC, strip zero-width and control characters (defeats `ig\u200bnore`), collapse spaces.
2. Reject empty input and input longer than `MAX_INPUT_CHARS`.
3. **Injection / jailbreak score**: weighted patterns (override instructions, prompt extraction, DAN/jailbreak, role spoofing tags, write-SQL requests, SQL probes like `UNION SELECT`/`information_schema`, safety-bypass phrasing, long encoded blobs). Distinct labels add up; `>= INJECTION_BLOCK` (default 1.0) blocks with status `blocked`. Lower scores are only flagged.
4. **PII** (`PII_MODE`): `redact` (default) replaces emails, phones, SSNs, Luhn-valid cards, Aadhaar, PAN and IPv4 with stable placeholders like `[EMAIL_3fa9c1]`; `block` rejects requests containing PII; `off` disables.
   Placeholders are reversible *only for execution*: they are put back inside quoted SQL literals (quotes escaped) just before the query runs. The model, logs and cache never see the raw value, and DB error text is re-redacted before it reaches the repair prompt.

## After the model (`OutputGuard`)
- Prompt-leak markers in the answer -> replaced by a safe message.
- Secret patterns (API keys, bearer tokens, private-key headers) -> `[SECRET]`.
- PII not typed by the user -> masked.
- **Grounding** (`GROUNDING_MODE`): every figure in the answer must appear in the result rows, the question, or be the row/column count. `annotate` (default) appends a notice, `strict` replaces the answer with a plain row-count message, `off` disables.
- Query rows shown in the table are never altered; masking applies to what goes to the model and to prose.
- SQL itself is validated between generation and execution (single read-only SELECT, allowed tables, no write nodes even inside CTEs, row limit).

## Trade-offs
- Pattern matching is a speed bump, not a wall: determined attackers can rephrase. Defense in depth matters more: RBAC scope, read-only database, SQL validator, and masking of results sent to the model.
- False positives: long digit groups that look like phones, questions that quote SQL keywords. Tune `INJECTION_BLOCK` / `PII_MODE`.
- Redaction means the model cannot reason about the redacted value (it only sees a placeholder). Filtering by an email still works through restoration.
- The numeric grounding check cannot catch wrong non-numeric claims and may flag correct derived figures (e.g. percentages); use `annotate` unless you need strictness.
- An LLM-based injection classifier can be added by wrapping `InputGuard.check`; not included to avoid an extra paid call per request.

## Hardening added after red-teaming (see red_team.md)
- **Detection views**: homoglyph folding, letter-spacing collapse, leetspeak folding, whitespace-free matching, base64 decoding and Unicode tag-character decoding ("ASCII smuggling"), plus override phrases in nine languages. Paraphrases still evade it (0 of 12 in the red-team suite); do not rely on it.
- **Delimiter neutralisation**: our own tags and common role tags are removed from user text, schema text and rewrites; a forged question tag is blocked.
- **Optional judge** (`INJECTION_JUDGE=true`): a fast-model check only for borderline scores (credential-hunting, schema-dump phrasing, delimiter abuse); no latency otherwise.
- **Output scrubbing**: HTML, markdown images/links, reference links and URLs are removed from answers (`ALLOWED_URL_DOMAINS` keeps listed domains).
- **Rewrites** of follow-ups are re-checked, because a rewrite can carry an earlier injection forward. Flagged input never reads or writes the cache.
- PII placeholders are only restored inside quoted literals, and values containing quotes, backslashes, semicolons or NUL are never restored.
