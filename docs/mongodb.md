# MongoDB support (`mongo_engine.py`, `okf_mongo.py`, `pipeline/mongopolicy.py`)

The chatbot works with MongoDB as well as SQL databases. Everything around the database is shared (auth, RBAC, guards, cache, routing, metrics); what differs is the query language, the safety policy and schema discovery.

## Quick start
```bash
pip install -r requirements.txt
python create_sample_mongo.py --database-url mongodb://localhost:27017/sample_shop          # fake shop, document form
python okf_generator.py --database-url mongodb://localhost:27017/sample_shop --output okf_bundle_sample
python rag_sql_chatbot.py --database-url mongodb://localhost:27017/sample_shop --bundle okf_bundle_sample
python -m pipeline.evals evals/sample_eval_mongo.jsonl --database-url mongodb://localhost:27017/sample_shop --bundle okf_bundle_sample
```
The database name is the path of the URL (or `MONGODB_DATABASE`). `mongodb+srv://` (Atlas) URLs work the same way. The SQL and MongoDB sample sets give the same answers (60 customers, 45 cancelled orders, top product "Mechanical Keyboard"), which cross-checks the two backends.

## How it differs from SQL
| | SQL | MongoDB |
|---|---|---|
| Model writes | one `SELECT` | JSON `{"collection": "...", "pipeline": [...]}` (an aggregation pipeline, extended JSON: dates as `{"$date": "..."}`, ids as `{"$oid": "..."}`) |
| Policy | `pipeline/sqlpolicy.py` | `pipeline/mongopolicy.py` |
| Schema | read from the database | **inferred** from a sample of documents (`--sample-docs`, default 200 per collection) |
| Relationships | foreign keys | **inferred** references (see below); `$lookup` only along them |
| Access control | table allow-list | collection allow-list, including `$lookup`/`$unionWith` targets |

## Schema and relationship discovery (`okf_mongo.py`)
- Field paths with nested objects (3 levels) and arrays of objects (`items.sku`, flagged "use $unwind first"), observed types (`string|null`, `array<string>`), how often each field is present, up to 80 fields per collection, document count and indexes.
- **References are guessed**: a field like `customer_id`/`customerId` whose sampled values exist as `_id` in a collection named like `customer(s)` becomes an *inferred* reference (>= 80% match). MongoDB itself declares none. Review them; add the ones it missed under `## Notes`.
- Sampling can miss rare fields and mixed types; schemas drift. Re-run the generator after changes (reviewed text and notes are kept).
- Valid values of categorical fields are not copied into the files (privacy). Write them in `## Notes` ("status is one of shipped, cancelled"); it is the biggest accuracy lever for query generation.

## Query policy
Allowed stages: `$match $project $group $sort $limit $skip $count $unwind $addFields $set $unset $lookup $unionWith $sample $bucket $bucketAuto $sortByCount $replaceRoot $replaceWith $setWindowFields`. Everything else is rejected, in particular `$out`/`$merge` (writes), `$function`/`$accumulator`/`$where` (server-side JavaScript), `$currentOp`, `$collStats`, `$indexStats`, `$listSessions`, `$graphLookup`, `$facet`, `$redact`, `$geoNear`, Atlas `$search`.
- Expression, accumulator, query and window operators are an allow-list of pure-computation operators; unknown `$operators` are rejected. `$$variables` are limited to `ROOT`, `CURRENT`, `NOW`, `REMOVE` and your own lower-case names.
- Every collection touched (the base collection, `$lookup.from`, `$unionWith`) must be in the caller's allowed set, including inside nested pipelines. System collections and odd names are rejected.
- Limits: 4000 characters, 24 stages, 3 `$lookup`s (`MONGO_MAX_LOOKUPS`), nesting depth 16, regex length 100, arrays of at most 200 items, `$skip` <= 100000, `$sample` <= 1000, only exactly `{collection, pipeline}` at the top.
- Values that can carry code (`Code`, `DBRef`, binary) and non-finite numbers are rejected. (A test found that `bson.Code` is a `str` subclass and slipped through a first version; it is now rejected by exact type.)
- The validated structure is what runs, with the final stage forced to `$limit` (at most 200 rows + 1 to detect truncation), `maxTimeMS` (`SQL_TIMEOUT_MS`), `allowDiskUse=False`.
- Error text from the server is reduced to its error class and `codeName` before it reaches a model or a log line shown to callers.

## Database user
Use a dedicated user that can only read the documented collections. The `read` role covers the whole database; a custom role is tighter:
```javascript
db.createRole({role: "chatbotRead", roles: [], privileges: [
  {resource: {db: "app", collection: "customers"}, actions: ["find"]},
  {resource: {db: "app", collection: "orders"},    actions: ["find"]} ]})
db.createUser({user: "chatbot_ro", pwd: "...", roles: ["chatbotRead"]})
```
(Verify on your server version that `find` on each collection is enough for the aggregations you use, including `$lookup`.) Prefer a secondary/read replica.

## Limitations
- RBAC is collection-level. Field-level and document-level restrictions need database views or separate collections.
- No `$graphLookup`, `$facet`, geospatial, text/Atlas Search or vector search. Time-series and sharded-cluster specifics are untested.
- Accuracy depends on notes and on the model's MongoDB fluency; measure with `pipeline.evals` on your own questions (`gold_sql` holds the gold *query* JSON for MongoDB).
- **Testing status**: everything was tested against `mongomock` (an in-memory emulation), not a real MongoDB server. `mongomock` lacks `$unionWith` and some operators, so those are covered at policy level only. Run an integration test against a real instance (a disposable Docker `mongo` container is enough) before relying on it.

## Security testing
`tests/test_mongo.py` runs 47 hostile queries (writes, JavaScript, forbidden and system collections, admin stages, variables, oversized and deeply nested queries, extended-JSON code values) through the whole pipeline against a compromised model: none reached the database, no canary leaked, no collection was created or changed. It also runs 18 realistic analytics pipelines through the policy to check it does not reject legitimate work, and demonstrates that an unvalidated `$out` really would write.
