# AuthN / AuthZ (`pipeline/auth.py`)

## Authentication: OAuth2 bearer tokens (JWT)
`JWTAuthenticator` validates signature, `exp`, `iss`, `aud`, `sub` (all required) and extracts roles. It fails closed: missing issuer/audience/key is a startup error.

| Variable | Meaning |
|---|---|
| `AUTH_MODE` | `jwt` (default) or `off` (local development only; prints a warning) |
| `AUTH_ISSUER`, `AUTH_AUDIENCE` | required in `jwt` mode |
| `AUTH_JWKS_URL` **or** `AUTH_PUBLIC_KEY` **or** `AUTH_SECRET` | exactly one: identity-provider JWKS (RS256/ES256), a static PEM public key, or an HS256 shared secret |
| `AUTH_ALGORITHMS` | optional allow-list; `none` and key/algorithm mismatches (HS* with a public key) are rejected at startup |
| `AUTH_ROLES_CLAIM` | claim holding roles; dotted paths like `realm_access.roles` work; list or space/comma string |

CLI: `--token` or `ACCESS_TOKEN`. Opaque tokens (introspection) are not implemented: put an `introspect` call behind the same `authenticate(token) -> Principal` interface.

## Authorization: RBAC (`config/rbac.yaml`)
roles -> table patterns (`fnmatch`). Deny by default; several roles = union; a `!pattern` deny from any role wins. No matching role -> `403 forbidden`.

## Where the allowed-table set is enforced
1. **Retrieval pre-filter** - unauthorized tables are excluded *before* similarity scoring (vector and keyword stores).
2. **FK expansion** - neighbours are added only if allowed.
3. **Prompt rendering** - FK targets that are not allowed are hidden (`FK` instead of `FK>secret.id`).
4. **SQL validation** - generated SQL may only reference allowed tables (also catches a model or attacker naming a forbidden table).
5. **Semantic cache scope** - includes a fingerprint of the allowed set; roles never share cached answers.
6. **Database** - read-only connection; use a read-only DB user with the same table grants.

## Limits (be aware)
- Table-level only. Column- and row-level security must be added in the database (views, row policies) or by extending `RBACPolicy` and the cache scope.
- Free-text **Notes** in an OKF file may mention other tables; keep notes about one table only.
- JWT revocation is by expiry: keep `exp` short. JWKS keys are cached by PyJWT.
- Roles from the token are trusted once the signature checks out; the issuer must be trusted.

## Additional enforcement added after red-teaming (see red_team.md)
7. **SQL policy** (`pipeline/sqlpolicy.py`): single read-only SELECT; function allow-list (unmodelled functions rejected, system-information and string-expansion functions rejected); no table-valued functions; no qualified names outside `main`/`public`/`dbo`; no recursion; every join linked by a column condition; limits on joins, tables, nesting depth and length; comments stripped; the database receives SQL rendered from the validated tree.
8. **Abuse limits**: per-user token bucket (`RATE_LIMIT_PER_MIN`, `RATE_LIMIT_BURST`), optional `USER_DAILY_TOKENS`, `REQUEST_TIMEOUT_S`, `SQL_TIMEOUT_MS`, 8 KB token cap, `AUTH_SECRET` >= 32 characters.
9. **Error hygiene**: callers see generic messages; `error_code` and `error_detail` go to the metrics log (`EXPOSE_ERRORS=true` only for development).
10. **Production guard**: `ENVIRONMENT=production` refuses `AUTH_MODE=off`.

## MongoDB
Access is enforced per collection: retrieval pre-filter, FK-neighbour filter, schema rendering, and the query policy, which also checks every `$lookup.from` and `$unionWith` target (including in nested pipelines). Field- and document-level access are not modelled; see [mongodb.md](mongodb.md).

## Several databases
Access is two-level (database, then table/collection) and a database a caller has no access to does not exist for them: unknown, forbidden and malformed database names return the same response, routing and clarification only consider visible databases, and the list endpoint shows only those. Plain role lists apply to the default database only. See [multi_database.md](multi_database.md).
