"""OAuth2 bearer-token validation (JWT) and role-based access control (RBAC).

Authentication yields a Principal (subject + roles). RBAC turns roles into the set of tables
that principal may see. That set is applied BEFORE retrieval, again when rendering schema
context, and again when validating the generated SQL (see docs/security_rbac.md).
"""

from __future__ import annotations

import fnmatch
import hashlib
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import jwt
import yaml


class AuthError(Exception):
    def __init__(self, message: str, status: str = "unauthorized"):
        super().__init__(message)
        self.status = status  # unauthorized (401) | forbidden (403)


@dataclass(frozen=True)
class Principal:
    sub: str
    roles: frozenset
    scopes: frozenset = frozenset()


def _roles(claims: dict, path: str) -> list[str]:
    value = claims
    for part in path.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    if isinstance(value, str):
        return [r for r in re.split(r"[\s,]+", value) if r]
    return [str(r) for r in value] if isinstance(value, (list, tuple)) else []


class JWTAuthenticator:
    """Verifies signature, exp, iss, aud and sub. Fails closed on any misconfiguration."""

    def __init__(self, issuer, audience, *, jwks_url=None, public_key=None, secret=None,
                 algorithms=(), roles_claim="roles", leeway=30):
        if not issuer or not audience:
            raise ValueError("AUTH_ISSUER and AUTH_AUDIENCE are required.")
        if sum(bool(x) for x in (jwks_url, public_key, secret)) != 1:
            raise ValueError("Configure exactly one of AUTH_JWKS_URL, AUTH_PUBLIC_KEY or AUTH_SECRET.")
        if secret and len(secret) < 32:
            raise ValueError("AUTH_SECRET must be at least 32 characters.")
        asymmetric = bool(jwks_url or public_key)
        self.algorithms = list(algorithms) or (["RS256", "ES256"] if asymmetric else ["HS256"])
        if any(a.lower() == "none" or a.startswith("HS") == asymmetric for a in self.algorithms):
            raise ValueError("AUTH_ALGORITHMS does not match the key type (blocks algorithm confusion).")
        self.issuer, self.audience, self.roles_claim, self.leeway = issuer, audience, roles_claim, leeway
        self.max_token_chars = 8192
        self._jwks = jwt.PyJWKClient(jwks_url, cache_keys=True) if jwks_url else None
        self._key = (public_key or secret or "").replace("\\n", "\n")

    def authenticate(self, token: str | None) -> Principal:
        if not token:
            raise AuthError("Missing access token.")
        token = token.removeprefix("Bearer ").strip()
        if len(token) > self.max_token_chars:
            raise AuthError("Token is too large.")
        try:
            key = self._jwks.get_signing_key_from_jwt(token).key if self._jwks else self._key
            claims = jwt.decode(token, key, algorithms=self.algorithms, audience=self.audience,
                                issuer=self.issuer, leeway=self.leeway,
                                options={"require": ["exp", "iss", "aud", "sub"]})
        except jwt.PyJWTError as exc:
            raise AuthError(f"Invalid token: {exc}") from exc
        scopes = claims.get("scope") or claims.get("scp") or ""
        scopes = scopes.split() if isinstance(scopes, str) else list(scopes)
        return Principal(str(claims["sub"]), frozenset(_roles(claims, self.roles_claim)), frozenset(scopes))


class DevAuthenticator:
    """AUTH_MODE=off: no token check. Local development only."""

    def __init__(self, roles):
        self.roles = frozenset(roles)

    def authenticate(self, token):
        return Principal("dev-user", self.roles)


class RBACPolicy:
    """Who may see which databases and, inside each, which tables/collections (fnmatch patterns).

    roles:
      admin:   {shop: ["*"], events: ["*"]}      # per database (database names may be patterns)
      analyst: {shop: [customers, orders]}
      viewer:  [products]                         # plain list = the default database only

    Deny by default. A pattern starting with "!" denies and always wins. A database in which a principal has no
    allowed table does not exist for them: it is never listed, routed to, or described.
    """

    NONE = "\0none"      # default_database value meaning "plain lists apply to no database"

    def __init__(self, roles: dict, default_database: str | None = None):
        self.default_database = default_database    # None: single-database use, plain lists apply everywhere
        self.roles = {r: ({str(db): [str(p) for p in pats] for db, pats in spec.items()} if isinstance(spec, dict)
                          else [str(p) for p in spec]) for r, spec in roles.items()}

    @classmethod
    def from_file(cls, path: str | Path) -> "RBACPolicy":
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls(data.get("roles") or {}, data.get("default_database"))

    def _patterns(self, role: str, database: str | None) -> list[str]:
        spec = self.roles.get(role)
        if spec is None:
            return []
        if isinstance(spec, list):
            return spec if (database is None or self.default_database is None or database == self.default_database) else []
        return [p for db_pattern, pats in spec.items() if database is not None and fnmatch.fnmatch(database, db_pattern) for p in pats]

    def allowed_tables(self, principal: Principal, all_tables, database: str | None = None) -> set[str]:
        allow, deny = [], []
        for role in principal.roles:
            for pattern in self._patterns(role, database):
                (deny if pattern.startswith("!") else allow).append(pattern.lstrip("!"))
        return {t for t in all_tables
                if any(fnmatch.fnmatch(t, p) for p in allow) and not any(fnmatch.fnmatch(t, p) for p in deny)}


def fingerprint(tables) -> str:
    """Stable id of an access scope; part of every cache key so roles never share cached answers."""
    return hashlib.sha1("\0".join(sorted(tables)).encode()).hexdigest()[:10]


def build_auth(cfg):
    if cfg.auth_mode == "off":
        if cfg.environment.lower() == "production":
            raise ValueError("AUTH_MODE=off is not allowed when ENVIRONMENT=production.")
        print("WARNING: AUTH_MODE=off - authentication disabled (development only).", file=sys.stderr)
        return DevAuthenticator(cfg.dev_roles)
    if cfg.auth_mode != "jwt":
        raise ValueError("AUTH_MODE must be 'jwt' or 'off'.")
    return JWTAuthenticator(cfg.auth_issuer, cfg.auth_audience, jwks_url=cfg.auth_jwks_url,
                            public_key=cfg.auth_public_key, secret=cfg.auth_secret,
                            algorithms=cfg.auth_algorithms, roles_claim=cfg.auth_roles_claim)


def build_rbac(cfg) -> RBACPolicy:
    if Path(cfg.rbac_file).exists():
        return RBACPolicy.from_file(cfg.rbac_file)
    if cfg.auth_mode == "off":
        return RBACPolicy({role: {"*": ["*"]} for role in cfg.dev_roles})     # development: every role sees every database
    raise FileNotFoundError(f"RBAC file '{cfg.rbac_file}' not found (set RBAC_FILE).")
