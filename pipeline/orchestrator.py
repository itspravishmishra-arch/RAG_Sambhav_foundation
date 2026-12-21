"""End-to-end request pipeline (see pipeline.md for the data-flow diagram).

authN -> rate limit -> RBAC scope -> input guard -> standalone question -> semantic cache -> retrieval
(RBAC filtered) -> routing -> compact prompt -> SQL generate/validate/run/repair -> answer (streamed,
fast model, or exact template for single values) -> output guard -> cache write -> metrics.

Callers see generic error messages; the detail goes to the metrics log (error_code, error_detail).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, replace

from langchain_core.output_parsers import StrOutputParser

import providers
from pipeline.auth import AuthError, RBACPolicy, build_auth, build_rbac, fingerprint
from pipeline.cache import HashingEmbedder, MemoEmbeddings, SemanticCache
from pipeline.config import PipelineConfig
from pipeline.guardrails import InputGuard, OutputGuard, redact_pii, restore_pii
from pipeline.observability import Metrics, Pricing, Trace
from pipeline.prompting import (PROMPTS, build_context, compress_history, compress_result, needs_rewrite,
                                scalar_answer)
from pipeline.ratelimit import RateLimiter
from pipeline.registry import NAME_RE, DatabaseSpec, load_specs
from pipeline.sqlpolicy import SQLPolicy
from pipeline.routing import Router
from mongo_engine import MongoEngine, is_mongo_url, make_database
from pipeline.mongopolicy import MongoPolicy
from rag_sql_chatbot import Text2SQLBot, make_engine, short_error


@dataclass
class Response:
    status: str = "error"          # ok | clarify | error | unauthorized | forbidden | blocked | rate_limited
    answer: str = ""
    sql: str = ""
    columns: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    tables: list = field(default_factory=list)
    truncated: bool = False
    cache_hit: bool = False
    tier: str = ""
    request_id: str = ""
    flags: list = field(default_factory=list)
    error: str = ""
    error_code: str = ""
    database: str = ""                  # which database answered
    choices: list = field(default_factory=list)   # status "clarify": the databases the user may pick from
    metrics: dict = field(default_factory=dict)


PUBLIC_ERRORS = {
    "policy": "The generated query was rejected by the security policy. Please rephrase your question.",
    "database": "The query could not be completed. Please rephrase your question.",
    "timeout": "The request took too long. Please try again.",
    "internal": "Something went wrong. Quote the request id when reporting it.",
    "unauthorized": "Authentication failed.",
    "forbidden": "Access denied.",
    "blocked": "The request was blocked by the input policy.",
    "rate_limited": "Too many requests. Please retry shortly.",
}


class NeedsDatabase(Exception):
    """The question fits several accessible databases equally: ask the user which one they mean."""

    def __init__(self, choices: list[str]):
        super().__init__("database choice needed")
        self.choices = choices


class LLMGateway:
    """Chooses the model per step, attaches tracing, and times the first streamed token."""

    def __init__(self, llms: dict, models: dict, provider: str):
        self.llms, self.models, self.provider, self._chains = llms, models, provider, {}

    def _chain(self, step: str, tier: str):
        tier = tier if tier in self.llms else "strong"
        if (step, tier) not in self._chains:
            self._chains[step, tier] = PROMPTS[step] | self.llms[tier] | StrOutputParser()
        return self._chains[step, tier], tier

    def call(self, trace: Trace, step: str, tier: str, inputs: dict) -> str:
        chain, tier = self._chain(step, tier)
        return chain.invoke(inputs, config=trace.lc_config(step, tier, self.models.get(tier, "")))

    def stream(self, trace: Trace, step: str, tier: str, inputs: dict) -> str:
        chain, tier = self._chain(step, tier)
        parts = []
        for chunk in chain.stream(inputs, config=trace.lc_config(step, tier, self.models.get(tier, ""))):
            if chunk and not parts:
                trace.first_token()
            parts.append(chunk)
        return "".join(parts)


class SessionStore:
    """Per (user, session) chat history and PII placeholder map. In-memory; swap for Redis if scaled out."""

    def __init__(self, max_turns: int = 10):
        self.max_turns, self._hist, self._map, self._db, self._lock = max_turns, {}, {}, {}, threading.Lock()

    def history(self, user, session):
        with self._lock:
            return list(self._hist.get((user, session), []))

    def merge_mapping(self, user, session, mapping: dict) -> dict:
        with self._lock:
            merged = self._map.setdefault((user, session), {})
            merged.update(mapping)
            return dict(merged)

    def add(self, user, session, question: str, answer: str) -> None:
        with self._lock:
            self._hist.setdefault((user, session), []).append((question, answer))
            del self._hist[user, session][: -self.max_turns]

    def database(self, user, session):
        with self._lock:
            return self._db.get((user, session))

    def set_database(self, user, session, name: str) -> None:
        with self._lock:
            self._db[(user, session)] = name

    def clear(self) -> None:
        with self._lock:
            self._hist.clear(), self._map.clear(), self._db.clear()


class ChatPipeline:
    def __init__(self, engines: dict, gateway: LLMGateway, cfg: PipelineConfig, auth, rbac, input_guard: InputGuard,
                 output_guard: OutputGuard, caches: dict, router: Router, metrics: Metrics,
                 descriptions: dict | None = None, default_db: str | None = None):
        self.engines, self.caches, self.descriptions = engines, caches, descriptions or {}
        self.default_db = default_db if default_db in engines else next(iter(engines))
        self.gateway, self.cfg, self.auth, self.rbac = gateway, cfg, auth, rbac
        self.input_guard, self.output_guard, self.router, self.metrics = input_guard, output_guard, router, metrics
        self.sessions = SessionStore()
        self.limiter = RateLimiter(cfg.rate_limit_per_min, cfg.rate_limit_burst, cfg.user_daily_tokens)

    @property
    def engine(self):
        """The default database's engine (the only one in single-database use)."""
        return self.engines[self.default_db]

    @property
    def cache(self):
        return self.caches[self.default_db]

    # ----------------------------------- construction ----------------------------------- #
    @staticmethod
    def _make_engine(handle, bundle_dir, embeddings, cfg, top_k, max_tables, max_rows, max_retries):
        if hasattr(handle, "list_collection_names"):                                  # a MongoDB database
            return MongoEngine(handle, embeddings, bundle_dir, top_k, max_tables, max_rows, max_retries,
                               MongoPolicy(max_lookups=cfg.mongo_max_lookups), cfg.sql_timeout_ms)
        policy = SQLPolicy(max_joins=cfg.sql_max_joins, max_subquery_depth=cfg.sql_max_depth,
                           allow_recursive=cfg.sql_allow_recursive)
        return Text2SQLBot(handle, embeddings, bundle_dir, top_k, max_tables, max_rows, max_retries, policy)

    @classmethod
    def build_multi(cls, databases: dict, embeddings, llms: dict, models: dict, provider: str,
                    cfg: PipelineConfig | None = None, *, auth=None, rbac=None, default: str | None = None, top_k=5,
                    max_tables=10, max_rows=200, max_retries=2) -> "ChatPipeline":
        """databases: {name: (database handle, notes folder, description)}. Each gets its own engine, notes, cache."""
        cfg = cfg or PipelineConfig.from_env()
        if embeddings is not None and cfg.embedding_memo:
            embeddings = MemoEmbeddings(embeddings)            # one embedding call per question, shared by all databases
        engines, caches = {}, {}
        for name, (handle, bundle_dir, _description) in databases.items():
            engines[name] = cls._make_engine(handle, bundle_dir, embeddings, cfg, top_k, max_tables, max_rows, max_retries)
            caches[name] = (SemanticCache(embeddings or HashingEmbedder(), cfg.cache_threshold, cfg.cache_ttl_s, engines[name].vocab())
                            if cfg.cache_enabled else None)
        rbac = rbac or build_rbac(cfg)
        if len(databases) > 1 and rbac.default_database is None:
            rbac.default_database = default or RBACPolicy.NONE   # plain role lists must never silently span databases
        return cls(engines, LLMGateway(llms, models, provider), cfg, auth or build_auth(cfg), rbac,
                   InputGuard(cfg.max_input_chars, cfg.injection_block, cfg.pii_mode),
                   OutputGuard(cfg.grounding_mode, cfg.pii_mode, allowed_domains=cfg.allowed_url_domains), caches,
                   Router(cfg.router_threshold, enabled="fast" in llms),
                   Metrics(cfg.metrics_file, Pricing.from_file(cfg.pricing_file), cfg.log_questions),
                   {n: d for n, (_, _, d) in databases.items()}, default)

    @classmethod
    def build(cls, db_engine, bundle_dir, embeddings, llms: dict, models: dict, provider: str,
              cfg: PipelineConfig | None = None, *, auth=None, rbac=None, top_k=5, max_tables=10,
              max_rows=200, max_retries=2) -> "ChatPipeline":
        """One database (the common case)."""
        return cls.build_multi({"default": (db_engine, bundle_dir, "")}, embeddings, llms, models, provider, cfg, auth=auth,
                               rbac=rbac, top_k=top_k, max_tables=max_tables, max_rows=max_rows, max_retries=max_retries)

    @staticmethod
    def _models(ai: providers.AIConfig):
        fast, strong = providers.tier_models(ai)
        llms, models = {"strong": providers.make_llm(replace(ai, model=strong))}, {"strong": strong}
        if fast:
            llms["fast"], models["fast"] = providers.make_llm(replace(ai, model=fast)), fast
        return llms, models

    @classmethod
    def from_settings(cls, database_url: str, bundle_dir: str, ai: providers.AIConfig,
                      cfg: PipelineConfig | None = None, **engine_kw) -> "ChatPipeline":
        cfg = cfg or PipelineConfig.from_env()
        llms, models = cls._models(ai)
        database = (make_database if is_mongo_url(database_url) else make_engine)(database_url, cfg.sql_timeout_ms)
        return cls.build(database, bundle_dir, providers.make_embeddings(ai), llms, models, ai.provider, cfg, **engine_kw)

    @classmethod
    def from_specs(cls, specs: list[DatabaseSpec], default: str | None, ai: providers.AIConfig,
                   cfg: PipelineConfig | None = None, **engine_kw) -> "ChatPipeline":
        """Several databases from a validated registry."""
        cfg = cfg or PipelineConfig.from_env()
        llms, models = cls._models(ai)
        databases = {sp.name: ((make_database if sp.kind == "mongodb" else make_engine)(sp.url, cfg.sql_timeout_ms), sp.bundle, sp.description)
                     for sp in specs}
        return cls.build_multi(databases, providers.make_embeddings(ai), llms, models, ai.provider, cfg, default=default, **engine_kw)

    @classmethod
    def from_registry(cls, path: str, ai: providers.AIConfig, cfg: PipelineConfig | None = None, **engine_kw) -> "ChatPipeline":
        cfg = cfg or PipelineConfig.from_env()
        specs, default = load_specs(path, production=cfg.environment.lower() == "production")
        return cls.from_specs(specs, default, ai, cfg, **engine_kw)

    # -------------------------------------- databases -------------------------------------- #
    def _access(self, principal) -> dict[str, set[str]]:
        """{database: tables the principal may see}. A database with nothing visible does not exist for them."""
        access = {n: self.rbac.allowed_tables(principal, e.table_names, n) for n, e in self.engines.items()}
        return {n: a for n, a in access.items() if a}

    def accessible_databases(self, token: str | None) -> list[dict]:
        principal = self.auth.authenticate(token)
        return [{"name": n, "description": self.descriptions.get(n, ""), "kind": "mongodb" if hasattr(self.engines[n], "db") else "sql"}
                for n in self._access(principal)]

    def _choose_database(self, trace, principal, question: str, requested, session: str, access: dict) -> str:
        if requested is not None:
            # unknown, forbidden and malformed names are indistinguishable to the caller (no enumeration)
            if not isinstance(requested, str) or not NAME_RE.fullmatch(requested) or requested not in access:
                trace.extra["error_detail"] = "database not available"
                raise AuthError("Database not available.", "forbidden")
            trace.extra["db_route"] = "explicit"
            return requested
        if len(access) == 1:
            trace.extra["db_route"] = "single"
            return next(iter(access))
        sticky = self.sessions.database(principal.sub, session)
        if sticky in access and needs_rewrite(question):          # a follow-up stays with the previous database
            trace.extra["db_route"] = "sticky"
            return sticky
        scores = {n: self.engines[n].best_score(question, access[n]) for n in access}
        ranked = sorted(scores.items(), key=lambda kv: -kv[1])
        (best, top), second = ranked[0], ranked[1][1]
        if top >= self.cfg.database_route_floor and top - second >= self.cfg.database_route_margin:
            trace.extra["db_route"] = "score"
            return best
        close = [n for n, sc in ranked if top - sc < self.cfg.database_route_margin] if top >= self.cfg.database_route_floor else [n for n, _ in ranked]
        pick = self._pick_with_model(trace, question, close)
        if pick:
            trace.extra["db_route"] = "model"
            return pick
        raise NeedsDatabase(sorted(close if len(close) > 1 else access))

    def _pick_with_model(self, trace, question: str, names: list[str]) -> str | None:
        """Let the fast model break a tie. Its answer must be exactly one of the accessible names, or it is ignored."""
        listing = "\n".join(f"{n}: {self.descriptions.get(n) or n}" for n in names)
        try:
            answer = self.gateway.call(trace, "dbselect", "fast", {"databases": listing, "question": question})
        except Exception:  # noqa: BLE001  (a model outage means we ask the user instead)
            return None
        answer = answer.strip().strip(".\"'` ").lower()
        return answer if answer in names else None

    # ------------------------------------- request -------------------------------------- #
    def handle(self, token: str | None, question: str, session: str = "default", *, use_cache: bool = True,
               limits: bool = True, database: str | None = None) -> Response:
        trace, resp = Trace(self.gateway.provider), Response()
        resp.request_id = trace.id
        try:
            principal = self.auth.authenticate(token)                                     # 1 authN
            trace.user = principal.sub
            if limits:                                                                    # 2 abuse limits
                ok, wait = self.limiter.allow(principal.sub)
                if not ok or self.limiter.over_budget(principal.sub):
                    trace.extra["retry_after_s"] = round(wait, 1)
                    return self._fail(trace, resp, "rate_limited", "rate_limited")
            access = self._access(principal)                                              # 3 RBAC scope per database
            if not access:
                raise AuthError("Your roles do not grant access to any data.", "forbidden")
            judge = (lambda q: self._judge(trace, q)) if self.cfg.injection_judge else None
            verdict = self.input_guard.check(question, judge)                             # 4 input guard
            trace.flags += verdict.reasons
            if not verdict.ok:
                trace.extra["error_detail"] = ", ".join(verdict.reasons)
                return self._fail(trace, resp, "blocked", "blocked")
            trace.question = verdict.text
            suspicious = any(r.startswith(("suspicious:", "injection:")) for r in verdict.reasons)
            db = self._choose_database(trace, principal, verdict.text, database, session, access)   # 5 which database
            engine, allowed, cache = self.engines[db], access[db], self.caches[db]
            resp.database, trace.extra["database"] = db, db
            skey = f"{session}\x1f{db}"                       # history and PII placeholders never cross databases
            history = self.sessions.history(principal.sub, skey)
            mapping = self.sessions.merge_mapping(principal.sub, skey, verdict.mapping)
            standalone = self._standalone(trace, verdict.text, history)                   # 6 follow-ups
            self._deadline(trace)
            scope = f"{db}:{engine.schema_version}:{fingerprint(allowed)}"
            use_cache = use_cache and not suspicious          # flagged input never reads or writes the cache
            hit = cache.get(standalone, scope) if (use_cache and cache) else None         # 7 cache
            if hit:
                trace.cache_hit, trace.tier = True, "cache"
                for k, v in hit[0].items():
                    setattr(resp, k, v)
            else:
                self._fresh(trace, resp, engine, cache, standalone, allowed, mapping, scope, use_cache)
            resp.status = "error" if resp.error else "ok"
            self.sessions.add(principal.sub, skey, verdict.text, resp.answer)
            self.sessions.set_database(principal.sub, session, db)
        except NeedsDatabase as ask:
            resp.status, resp.choices = "clarify", ask.choices
            resp.answer = "Which database do you mean? Options: " + ", ".join(ask.choices) + "."
            return self._done(trace, resp)
        except AuthError as exc:
            trace.extra.setdefault("error_detail", str(exc))
            return self._fail(trace, resp, exc.status, exc.status)
        except TimeoutError:
            return self._fail(trace, resp, "error", "timeout")
        except Exception as exc:  # noqa: BLE001  (never leak a stack trace to the caller)
            trace.flags.append("exception")
            trace.extra["error_detail"] = short_error(exc)
            return self._fail(trace, resp, "error", "internal")
        return self._done(trace, resp)

    def _fail(self, trace: Trace, resp: Response, status: str, code: str) -> Response:
        resp.status, resp.error_code = status, code
        trace.extra["error_code"] = code
        resp.error = trace.extra.get("error_detail", "") if self.cfg.expose_errors else PUBLIC_ERRORS[code]
        if code == "internal":
            resp.error += f" (request {trace.id})"
        return self._done(trace, resp)

    def _deadline(self, trace: Trace) -> None:
        if trace.elapsed_ms() > self.cfg.request_timeout_s * 1000:
            raise TimeoutError

    def _fresh(self, trace, resp, engine, cache, question, allowed, mapping, scope, use_cache) -> None:
        cfg = self.cfg
        resp.tables = engine.retrieve(question, allowed)                             # 7 RBAC retrieval
        self._deadline(trace)
        route = self.router.route(question, len(resp.tables),                             # 8 routing
                                  (lambda q: self._complex(trace, q)) if cfg.router_llm else None)
        trace.tier, trace.extra["route_score"] = route.tier, round(route.score, 2)
        context, stats = build_context([engine.tables[t] for t in resp.tables],      # 9 compression
                                       cfg.schema_token_budget, allowed)
        trace.extra.update(stats)
        mask = (lambda s: redact_pii(s)[0]) if cfg.pii_mode != "off" else (lambda s: s)

        def call(step, inputs, attempt):   # repairs always use the strong model (escalation)
            return self.gateway.call(trace, step, "strong" if step.endswith("repair") else route.tier, inputs)

        out = engine.run_sql_loop(question, context, allowed, call,                 # 10 SQL loop
                                       restore=engine.make_restore(mapping), sanitize=mask)
        resp.sql, resp.columns, resp.rows, resp.truncated = out.sql, out.columns, out.rows, out.truncated
        trace.sql_ok = None if out.cannot_answer else not out.error
        trace.retries = max(0, out.attempts - 1)
        if out.cannot_answer:
            answer = "I can't answer that from the data I have access to."
        elif out.error:
            answer = "Sorry, I couldn't build a query that works for that question. Could you rephrase it?"
            trace.extra.update(error_code=out.code, error_detail=out.error)
            resp.error_code = out.code
            resp.error = out.error if cfg.expose_errors else PUBLIC_ERRORS[out.code or "database"]
        elif not out.rows:
            answer, trace.empty_result = "No matching data was found.", True
        else:
            trace.empty_result = False
            exact = scalar_answer(out.columns, out.rows) if cfg.answer_mode in {"auto", "table"} else None
            if cfg.answer_mode == "table":
                answer = exact or f"The query returned {len(out.rows)} row(s). See the table for details."
            elif exact:
                answer = exact                                   # exact value, no model call: faster and cannot hallucinate
            else:
                result = compress_result(out.columns, out.rows, cfg.llm_rows, cfg.cell_chars, out.truncated, mask)
                answer = self.gateway.stream(trace, "answer", "fast", {"question": question, "result": result}).strip()
            trace.first_token()
        verdict = self.output_guard.check(answer, out.columns, out.rows, question)       # 10 output guard
        trace.flags += verdict.flags
        if out.rows:
            trace.grounded = not any(f.startswith("ungrounded") for f in verdict.flags)
        resp.answer = verdict.text
        if cache and use_cache and trace.sql_ok and "prompt-leak" not in verdict.flags:   # 11 cache write
            cache.put(question, scope, {k: getattr(resp, k) for k in
                                             ("answer", "sql", "columns", "rows", "tables", "truncated")})

    def _standalone(self, trace, question, history) -> str:
        if not history or not needs_rewrite(question):
            return question
        text = self.gateway.call(trace, "condense", "fast", {
            "history": compress_history(history, self.cfg.history_turns, self.cfg.history_chars),
            "question": question}).strip()
        if not text:
            return question
        again = self.input_guard.check(text)     # a rewrite can carry an injection forward from earlier turns
        if not again.ok:
            trace.flags += [f"rewrite:{r}" for r in again.reasons]
            raise AuthError("rewritten question rejected", "blocked")
        return again.text

    def _judge(self, trace, question) -> bool:
        return self.gateway.call(trace, "guard", "fast", {"question": question}).strip().upper().startswith("INJECTION")

    def _complex(self, trace, question) -> bool:
        return self.gateway.call(trace, "classify", "fast", {"question": question}).strip().upper().startswith("COMPLEX")

    def _done(self, trace: Trace, resp: Response) -> Response:
        trace.status = resp.status
        resp.flags, resp.tier, resp.cache_hit = trace.flags, trace.tier, trace.cache_hit
        resp.metrics = self.metrics.record(trace)
        if trace.user:
            self.limiter.add_tokens(trace.user, resp.metrics["in_tokens"] + resp.metrics["out_tokens"])
        return resp
