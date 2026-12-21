# Several databases at once (`pipeline/registry.py`, `pipeline/orchestrator.py`)

One running chatbot can serve many databases, SQL and MongoDB mixed. Each database keeps its own engine, notes folder,
cache, session history and access rules. Nothing leaks between them: a question is answered from exactly one database.
Joins or questions that span two databases are not supported.

## Set up
1. List the databases (`config/databases.example.yaml` -> `config/databases.yaml`) with a name, a connection string
   (`url_env`: the name of an environment variable; literal `url` only for local use), a notes folder and a one-line description.
2. Write the notes for all of them: `python okf_generator.py --databases config/databases.yaml` (or `--only hr`).
3. Say who may use what (`config/rbac.multi.example.yaml`): role -> database -> table/collection patterns.
4. Run: `python rag_sql_chatbot.py --databases config/databases.yaml` (or `DATABASES_FILE=...`; the HTTP server reads the same variable).
   Chat commands: `/databases` (the ones you may use), `/use NAME`, `/use auto`.
5. Evals: items may carry `"database": "hr"`.

Single database setups are unchanged (`DATABASE_URL`).

## Which database answers a question
In order:
1. **Named by the caller** (`database` in the API, `--database` or `/use` in the CLI). Unknown names, names the caller may not use and malformed names all get the identical `forbidden` response, so databases cannot be enumerated.
2. **Only one visible** to the caller: that one.
3. **Follow-up** (short question, or pronouns such as "and for them?") in a session that already used a database: the same one.
4. **Best fit**: the question is scored against each visible database's notes. A clear winner (margin `DATABASE_ROUTE_MARGIN`, default 0.08, above `DATABASE_ROUTE_FLOOR`) is used.
5. **Tie-break**: the fast model picks from the close candidates by description. Its reply must be exactly one of those names, otherwise it is ignored.
6. **Ask**: status `clarify` with the candidate names ("Which database do you mean?"). Only databases the caller may use are ever offered.

Routing only ever considers databases the caller can see, and text in a question can never name or unlock a database: only the explicit parameter and the role rules do.

## Access control
Two levels: database, then table/collection. `roles: {analyst: {shop: [customers, orders], events: [page_views]}}`; database names may be patterns (`"*"` = all). A plain list means the **default database only**; with several databases and no default it applies to none, so adding a database never silently widens anyone's access. A database with no allowed tables for a caller does not exist for them.

## Isolation
- Prompts contain only the chosen database's schema notes. Cached answers are keyed by database + schema version + access scope, each database has its own cache, and session history and PII placeholders are kept per (user, session, database).
- Queries are validated against the chosen database's allowed tables only: SQL naming another database's table, `schema.table` qualifiers, or a MongoDB `$lookup` to another database's collection are rejected like any unknown name.
- Rate limits and daily token budgets are per user across all databases. Metrics record the database (`by_database` in `/stats`, `db_route` per request).

## HTTP API
`POST /v1/chat` takes an optional `database`; the response has `database` and, for `clarify`, `choices`. `GET /v1/databases` lists what the caller may use (name, kind, description). `/readyz` pings every database.

## Operations
- One read-only user per database; connection strings from a secret manager via `url_env`. In production, literal URLs containing a password are refused.
- Embeddings and models are shared, so adding a database costs one embedding pass over its notes at start-up (the question itself is embedded once for all databases).
- Cache, sessions and limits are in memory per process (see deployment.md).

## Limits
- No cross-database questions. If you need them, join in the data layer (a view, a warehouse) and expose that as one database.
- Routing quality depends on good descriptions and notes; check it with evals that name no database and compare `database` in the results.
- Keyword routing (no embeddings service) is weaker than embedding routing; use `EMBEDDING_PROVIDER` for many similar databases.
