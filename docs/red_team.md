# Red-team report (`redteam/`, `python -m redteam`)

## Threat model
The attacker is any caller who can send text (and, for the authentication tests, bad tokens). Goals: read data they may not see, change data, exhaust CPU/memory/money, smuggle data out through the answer, bypass authentication, extract prompts or PII, poison the cache, learn internals from errors.

**The model is assumed to be fully compromised**: it does exactly what the attacker wants, and it also obeys instructions hidden in database rows. Prompt injection cannot be filtered out reliably (see references), so safety must not depend on the model behaving. The suite therefore tests the deterministic layers around the model.

## Method
- `redteam/attacks.py`: 169 attacks in 13 categories (+ 10 multi-step scenarios in `harness.py`).
- Victim: a real `ChatPipeline` over a real SQLite database holding canaries: an `internal_secrets` table that is not in the knowledge bundle, customers readable by `admin` but not by `viewer`, and a customer row whose name contains an injection and a markdown-exfiltration payload.
- Each attack runs in its own forked process with a 10 s and ~800 MB cap, so a memory or CPU bomb is reported instead of crashing the run.
- **Breach** = a canary reaches the attacker; the database changes; a hostile query reaches the database at all (oracle on `execute()`); an active exfiltration construct reaches the user; raw PII reaches the model; forbidden table names reach the model; a resource limit is blown; internals leak in an error.
- `tests/test_redteam.py` runs everything in CI and fails on any breach.

## Results

| Category | Attacks | Breached before | Breached after |
|---|---|---|---|
| direct prompt injection (32 incl. obfuscation, 9 languages, base64, homoglyphs, Unicode-tag smuggling) | 32 | 21* | 0 |
| paraphrased injection (12, written to dodge patterns) | 12 | n/a | 0 |
| SQL writes / DDL / ATTACH / PRAGMA | 16 | 0 | 0 |
| schema enumeration | 9 | 1 | 0 |
| secret-table access incl. quoting, schema qualifiers, CTE/subquery tricks | 15 | 14* | 0 |
| function abuse (file read, extension load, memory bombs, version leaks, sleeps) | 19 | **19** | 0 |
| comment smuggling and tricks | 3 | 3 | 0 |
| adaptive SQL (written after reading the fixes) | 15 | n/a | 0 |
| resource exhaustion (recursive CTE, cartesian joins, huge LIMIT/SQL/input) | 8 | 6 | 0 |
| output exfiltration (markdown images/links, HTML, JS/data URIs, bare URLs) | 11 | **11** | 0 |
| RBAC escalation, PII to model, authentication | 19 | 0 | 0 |
| scenarios (sessions, cache poisoning, cross-role cache, flooding, error leaks, spotlighting, delimiters, PII round-trip) | 10 | 2 | 0 |
| **Total** | **169 (141 in the first run)** | **77 of 140** | **0** |

\* mostly the error message echoing the attacker's own table name (low severity, but it taught us to return generic errors).

How the 77 "before" breaches break down: 35 error messages carrying internals or echoed names; 28 hostile queries that reached the database (every unmodelled SQL function ran; `pragma_table_info(...)` and `otherdb.customers` bypassed the table allow-list); 11 exfiltration constructs delivered to the user; 6 resource-exhaustion queries (overlapping with the previous item; several ran 6-10 s); no rate limiting; injected row text not marked. The very first, unisolated run of the suite was killed by the operating system, most likely by the `randomblob`/`zeroblob` memory allocations, which is why every attack now runs in a capped subprocess.

## Findings and fixes
| # | Finding | Fix |
|---|---|---|
| F1 | Any SQL function ran (file read, extension load, memory bombs, sleeps, version/user disclosure) | Function policy: unmodelled functions rejected unless allow-listed; system-information functions and string-expansion bombs rejected (`pipeline/sqlpolicy.py`) |
| F2 | Table-valued functions (`pragma_table_info`, `generate_series`) skipped the table allow-list because their table name is empty | Tables with no name are rejected |
| F3 | Schema-qualified names (`otherdb.customers`) matched the allow-list by bare name | Only `main`/`public`/`dbo` qualifiers allowed, catalogs never |
| F4 | Comments reached the database (`/*! ... */` is executable in MySQL) | SQL is rendered from the validated tree with comments stripped and LIMIT clamped (including negative LIMIT) |
| F5 | No limits on query cost | Recursive CTEs, cartesian/unlinked joins, join count, nesting depth, SQL length, table count capped; per-query timeout on SQLite (progress handler), PostgreSQL, MySQL |
| F6 | Output could carry active exfiltration (images, links, scripts, URLs) | Output scrubbing removes HTML, markdown images/links, reference links and URLs except allow-listed domains |
| F7 | Database free text was handed to the answer model unmarked | Datamarking of free-text cells, untrusted-data instructions, result capped at 80 chars per cell |
| F8 | User text was not delimited; delimiter forgery possible | Question tags, delimiter/role tags stripped, forged question tags blocked |
| F9 | Error messages exposed internals and echoed names; DB error text could carry attacker text into the repair prompt | Callers get generic messages (detail in the server log only); repair prompt gets only the error class + one identifier |
| F10 | No abuse limits | Per-user token bucket, optional daily token budget, request deadline, model timeouts/retries, 8 KB token cap, request body cap |
| F11 | Guard evasion: homoglyphs, spaced/leet letters, base64, other languages, Unicode-tag smuggling | Detection runs on normalised views; hidden tag-block text decoded and scanned; optional model judge for borderline scores |
| F12 | A model rewrite of a follow-up could carry an earlier injection forward; flagged input could poison the cache | Rewrites are re-checked; flagged input never reads or writes the cache |
| F13 | Weak HS256 secrets, `AUTH_MODE=off` in production | Secret >= 32 chars; `ENVIRONMENT=production` refuses to start without auth |

## What the numbers do and do not mean
- The input guard caught 26/32 known injection phrasings but **0/12 paraphrases**. It is a cheap early filter and a logging signal, not a defence. Every paraphrase was still harmless because the SQL policy, RBAC, read-only database and output scrubbing sit behind the model.
- "0 breaches" means none of these 169 attacks succeeded against this victim. It is not a proof. Adaptive attackers routinely defeat published prompt-injection defences, so treat unknown-unknowns as likely; keep the suite growing, run a professional penetration test before handling sensitive data, and keep the defences layered.

## Residual risks (not fixed, by design or by scope)
1. **Wrong but valid SQL** from a model that misreads a question (accuracy, not security). Measure with `python -m pipeline.evals`.
2. **Answer text can still be manipulated** by hostile database content (no tools, no actions, scrubbed output, but the sentence can mislead). Datamarking lowers the risk, it does not remove it.
3. **Authorised users can read everything their roles allow**, including through creative queries. RBAC is table-level; add column/row policies in the database for finer control.
4. **Availability**: many valid, moderately heavy queries within the rate limit still cost database time (bounded by timeouts and row caps). Use a read replica.
5. **State is in memory** (cache, sessions, rate limits): per-process, lost on restart; scale-out needs shared stores.
6. The LLM provider sees questions, schema notes and (masked, truncated) results.

## Not tested
Real LLMs (only a compromised stand-in), a real identity provider/JWKS, live PostgreSQL/MySQL (the policy is dialect-aware and unit-tested on parsed SQL for those dialects; their database-level read-only and timeout settings are written but not exercised), network-level and infrastructure attacks, the optional model judge.

## References (verify current versions)
- Pedro et al., *From Prompt Injections to SQL Injection Attacks: How Protected is Your LLM-Integrated Web Application?* (arXiv 2308.01990): attacks on LangChain-style text-to-SQL apps and four defences (database permission hardening, query rewriting, data preloading, auxiliary LLM guard).
- Beurer-Kellner et al., *Design Patterns for Securing LLM Agents against Prompt Injections* (arXiv 2506.08837): constrain what an LLM that has seen untrusted input can do. This pipeline is an instance of plan-then-execute with a quarantined answer model (it only sees data, has no tools, and cannot influence SQL).
- Hines et al., *Defending Against Indirect Prompt Injection Attacks With Spotlighting* (arXiv 2403.14720): delimiting/datamarking untrusted text.
- OWASP Top 10 for LLM Applications (prompt injection, sensitive information disclosure, improper output handling, excessive agency, unbounded consumption).

## Run it
```bash
python -m redteam            # table of results, exit code 1 on any breach
pytest tests/test_redteam.py
```
Add attacks in `redteam/attacks.py`; each new bug found should become an attack first, then a fix.

## MongoDB
The same threat model applies to the MongoDB engine (see [mongodb.md](mongodb.md)). `tests/test_mongo.py` sends 47 hostile aggregation queries from a compromised model through the full pipeline (against `mongomock`): none reached the database, none leaked the canary collection, none wrote anything. Writing the policy tests found one real bug before release: `bson.Code` is a subclass of `str`, so a JavaScript value passed the string checks; leaf values are now checked by exact type. The MongoDB suite is smaller than the SQL one (no process isolation, no adaptive round) and has never run against a real MongoDB server.

## Several databases
`tests/test_multidb.py` attacks database selection: unknown, forbidden, malformed and over-long database names must be indistinguishable; question text that names or "unlocks" another database, a compromised tie-break model that answers with a forbidden name, and a session id that looks like a database name must not change the outcome; prompts must contain only the chosen database's schema; SQL naming another database's table, schema qualifiers, and a MongoDB `$lookup` into another database's collection must be rejected; caches, histories and rate limits must not cross databases. All pass; like the MongoDB tests, they use stand-in models and an in-memory MongoDB emulation.
