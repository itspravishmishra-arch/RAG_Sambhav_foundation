"""Every pipeline setting. Environment variable = field name in UPPER_CASE (see .env.example)."""

from __future__ import annotations

import os
from dataclasses import dataclass, fields

_TRUE = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class PipelineConfig:
    environment: str = "development"        # "production" refuses to start with AUTH_MODE=off
    expose_errors: bool = False             # True shows internal error detail to the caller (development only)
    request_timeout_s: float = 60.0         # whole-request deadline, checked between stages
    # --- auth (AUTH_MODE=off is for local development only) ---
    auth_mode: str = "jwt"                  # jwt | off
    auth_issuer: str | None = None
    auth_audience: str | None = None
    auth_jwks_url: str | None = None        # configure exactly one of jwks_url / public_key / secret
    auth_public_key: str | None = None
    auth_secret: str | None = None
    auth_algorithms: tuple = ()
    auth_roles_claim: str = "roles"         # dotted path allowed, e.g. realm_access.roles
    dev_roles: tuple = ("admin",)
    rbac_file: str = "config/rbac.yaml"
    # --- several databases ---
    databases_file: str | None = None       # config/databases.yaml; unset = the single DATABASE_URL
    database_route_margin: float = 0.08     # how much better the best database must score to be chosen without asking
    database_route_floor: float = 0.05
    # --- abuse limits (0 disables) ---
    rate_limit_per_min: int = 60            # per authenticated user
    rate_limit_burst: int = 10
    user_daily_tokens: int = 0              # per-user daily LLM token budget
    # --- SQL policy and database limits ---
    sql_timeout_ms: int = 15000
    sql_max_joins: int = 8
    sql_max_depth: int = 3
    sql_allow_recursive: bool = False
    mongo_max_lookups: int = 3
    # --- semantic cache ---
    cache_enabled: bool = True
    embedding_memo: bool = True             # share one embedding call between table search and the cache
    cache_threshold: float = 0.92
    cache_ttl_s: int = 300
    cache_max_entries: int = 1000
    # --- routing ---
    router_threshold: float = 0.45
    router_llm: bool = False                # let the fast model break ties in the uncertain band
    # --- guardrails ---
    max_input_chars: int = 2000
    injection_block: float = 1.0
    injection_judge: bool = False           # extra model check for borderline inputs (adds latency only then)
    allowed_url_domains: tuple = ()         # domains allowed to appear in answers; everything else is removed
    answer_mode: str = "auto"               # auto (scalar results answered without a model call) | llm | table
    pii_mode: str = "redact"                # redact | block | off
    grounding_mode: str = "annotate"        # annotate | strict | off
    # --- prompt budget ---
    schema_token_budget: int = 1500
    history_turns: int = 3
    history_chars: int = 160
    llm_rows: int = 30
    cell_chars: int = 80
    # --- observability ---
    metrics_file: str | None = "logs/requests.jsonl"   # METRICS_FILE=off disables the file
    pricing_file: str | None = None
    log_questions: bool = False

    @classmethod
    def from_env(cls, **overrides) -> "PipelineConfig":
        kw = {}
        for f in fields(cls):
            raw = os.environ.get(f.name.upper())
            if raw is None or not raw.strip():
                continue
            raw, d = raw.strip(), f.default
            if isinstance(d, bool):
                kw[f.name] = raw.lower() in _TRUE
            elif isinstance(d, int):
                kw[f.name] = int(raw)
            elif isinstance(d, float):
                kw[f.name] = float(raw)
            elif isinstance(d, tuple):
                kw[f.name] = tuple(x.strip() for x in raw.split(",") if x.strip())
            else:
                kw[f.name] = None if f.name.endswith("_file") and raw.lower() in {"off", "none"} else raw
        kw.update(overrides)
        return cls(**kw)
