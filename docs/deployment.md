# Deployment checklist

**Run it**
```bash
pip install -r requirements-server.txt
ENVIRONMENT=production AUTH_MODE=jwt uvicorn server:create_app --factory --host 0.0.0.0 --port 8000
# or: docker build -t text2sql-chatbot . && docker run --env-file .env -p 8000:8000 text2sql-chatbot
```
Endpoints: `POST /v1/chat`, `GET /healthz`, `GET /readyz`, `GET /v1/stats` (admin role). Status codes: 401 (`WWW-Authenticate`), 403, 400 (blocked input), 422 (bad request), 429 (`Retry-After`), 504 (timeout), 413 (body too large). The Dockerfile and CI workflow are written but were not built or run here.

**Before go-live**
1. **Identity**: set `AUTH_MODE=jwt`, `AUTH_ISSUER`, `AUTH_AUDIENCE` and `AUTH_JWKS_URL`; map identity-provider groups to `roles` (or set `AUTH_ROLES_CLAIM`); keep token lifetimes short. `ENVIRONMENT=production` refuses to start with auth off.
2. **Database**: a dedicated read-only role with `SELECT` on exactly the tables in the bundle. PostgreSQL example:
   ```sql
   CREATE ROLE chatbot_ro LOGIN PASSWORD '...';
   GRANT CONNECT ON DATABASE app TO chatbot_ro; GRANT USAGE ON SCHEMA public TO chatbot_ro;
   GRANT SELECT ON customers, orders, order_items, products, categories, reviews TO chatbot_ro;
   ALTER ROLE chatbot_ro SET statement_timeout = '15s'; ALTER ROLE chatbot_ro SET default_transaction_read_only = on;
   ```
   Prefer a read replica. The application also enforces read-only and timeouts, but the database role is the real boundary.
3. **Authorization**: write `config/rbac.yaml` for your roles; add column/row policies in the database if tables mix sensitivity levels.
4. **Secrets**: provider and database credentials from a secret manager, not committed files. `.env` is for development.
5. **Notes review**: have a domain owner review `okf_bundle/` (descriptions, `## Notes`), mark files `human-reviewed`, commit them.
6. **Evaluation gate**: 30-50 real questions with gold SQL in an eval file; run `python -m pipeline.evals` on every model, prompt or notes change and block regressions.
7. **Security gate**: `python -m redteam` and `pytest` in CI (workflow included); add every incident as a new attack. Commission an independent penetration test.
8. **Network**: TLS at the proxy; egress allow-list to the model provider only; the API itself needs no inbound access except from your gateway. Put `/v1/stats` behind the gateway too.
9. **Data handling**: confirm the provider's data-use and retention terms (free tiers often allow training use); decide whether question text may be logged (`LOG_QUESTIONS`, default off); define log retention; PII is masked before the model and before logs.
10. **Operations**: ship `logs/requests.jsonl` to your log system and alert on: rising `blocked`/`rate_limited`/`error` rates, cache hit-rate collapse, p95 latency, cost per day, `exfil-scrubbed`/`ungrounded`/`injection:*` flags.
11. **Scale-out**: the semantic cache, sessions and rate limits are in memory. Run one replica or sticky sessions, or implement the cache backend interface (`pipeline/cache.py`) and shared limiter on Redis. Restarts clear them.
12. **UI**: render answers and rows as plain text (escape HTML). The server scrubs prose, but table cells are data.

**Not provided**: a front end, user management, shared state stores, key rotation tooling, compliance certification (SOC 2, GDPR assessments are your responsibility).

## MongoDB
Use `DATABASE_URL=mongodb://...` (or `mongodb+srv://`), a user limited to `find` on the documented collections (example in [mongodb.md](mongodb.md)), and a read replica where possible. Server-side `maxTimeMS` is set from `SQL_TIMEOUT_MS`. Run an integration test against a real instance first: the tests here use `mongomock`.

## Several databases
Give each database its own read-only user and notes folder, keep every connection string in the environment (`url_env`), and review `config/rbac.yaml` whenever a database is added: plain role lists apply to the default database only. See [multi_database.md](multi_database.md).
