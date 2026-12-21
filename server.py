"""HTTP API for the chatbot.

    uvicorn server:create_app --factory --host 0.0.0.0 --port 8000

Settings come from the environment (see .env.example): DATABASE_URL, BUNDLE_DIR, LLM_*, AUTH_*, ...
Every endpoint except /healthz needs a bearer token (OAuth2 JWT) unless AUTH_MODE=off.

    POST /v1/chat   {"question": "...", "session": "optional", "database": "optional"}   -> answer, query, rows
    GET  /v1/databases   the databases the caller may use
    GET  /healthz   liveness (no auth, no data)
    GET  /readyz    readiness: can the database be reached? (no auth, no data)
    GET  /v1/stats  latency, tokens, cost, cache hit rate (needs the ADMIN_ROLE role, default "admin")
"""

from __future__ import annotations

import os

from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

import providers
from okf_utils import load_env
from pipeline.auth import AuthError
from pipeline.orchestrator import ChatPipeline

STATUS_CODES = {"ok": 200, "clarify": 200, "unauthorized": 401, "forbidden": 403, "blocked": 400, "rate_limited": 429}
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store", "Referrer-Policy": "no-referrer",
                    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'", "X-Frame-Options": "DENY"}
MAX_BODY_BYTES = 16 * 1024


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    session: str = Field(default="default", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_.:-]+$")
    database: str | None = Field(default=None, max_length=40)     # validated by the pipeline: unknown and forbidden look the same


def create_app(pipeline: ChatPipeline | None = None) -> FastAPI:
    if pipeline is None:                                              # built from the environment on start-up
        load_env()
        ai = providers.load_config()
        databases_file = os.environ.get("DATABASES_FILE")
        pipeline = (
            ChatPipeline.from_registry(databases_file, ai)
            if databases_file
            else ChatPipeline.from_settings(os.environ["DATABASE_URL"], os.environ.get("BUNDLE_DIR", "okf_bundle"), ai)
        )
    app = FastAPI(title="Text-to-SQL chatbot", docs_url=None, redoc_url=None, openapi_url=None)   # no public API explorer
    app.state.pipeline = pipeline
    admin_role = os.environ.get("ADMIN_ROLE", "admin")

    @app.middleware("http")
    async def harden(request: Request, call_next):
        if int(request.headers.get("content-length") or 0) > MAX_BODY_BYTES:
            response = JSONResponse({"error": "Request body too large."}, status_code=413)
        else:
            response = await call_next(request)
        response.headers.update(SECURITY_HEADERS)
        return response

    def bearer(authorization: str | None = Header(default=None)) -> str | None:
        return authorization.removeprefix("Bearer ").strip() if authorization else None

    @app.post("/v1/chat")
    def chat(body: ChatRequest, response: Response, token: str | None = Depends(bearer)):
        r = pipeline.handle(token, body.question, body.session, database=body.database)
        code = STATUS_CODES.get(r.status) or {"timeout": 504}.get(r.error_code, 500)
        if r.status == "unauthorized":
            response.headers["WWW-Authenticate"] = 'Bearer realm="chatbot"'
        if r.status == "rate_limited":
            response.headers["Retry-After"] = str(max(1, round(float(r.metrics.get("retry_after_s", 1)))))
        response.status_code = code
        payload = {"request_id": r.request_id, "status": r.status, "answer": r.answer, "error": r.error or None,
                   "database": r.database or None}
        if r.choices:
            payload["choices"] = r.choices                              # status "clarify": which database did you mean?
        if r.status == "ok" or r.rows:
            payload.update(sql=r.sql, columns=r.columns, rows=[list(row) for row in r.rows], truncated=r.truncated,
                           cache_hit=r.cache_hit)
        return payload                                               # flags and internal detail stay in the server log

    @app.get("/v1/databases")
    def databases(token: str | None = Depends(bearer)):
        try:
            return {"databases": pipeline.accessible_databases(token)}   # only the ones this caller may use
        except AuthError:
            raise HTTPException(401, "Authentication failed.", headers={"WWW-Authenticate": 'Bearer realm="chatbot"'})

    @app.get("/healthz")
    def healthz():
        return {"status": "alive"}

    @app.get("/readyz")
    def readyz():
        try:
            for engine in pipeline.engines.values():
                engine.ping()
        except Exception:  # noqa: BLE001
            return JSONResponse({"status": "database unreachable"}, status_code=503)
        return {"status": "ready", "databases": len(pipeline.engines)}

    @app.get("/v1/stats")
    def stats(token: str | None = Depends(bearer)):
        try:
            principal = pipeline.auth.authenticate(token)
        except AuthError:
            raise HTTPException(401, "Authentication failed.", headers={"WWW-Authenticate": 'Bearer realm="chatbot"'})
        if admin_role not in principal.roles:
            raise HTTPException(403, "Access denied.")
        return pipeline.metrics.summary()

    return app
