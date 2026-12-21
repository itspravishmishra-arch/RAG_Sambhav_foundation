"""Per-request tracing: latency (TTFT + total), exact token usage, estimated cost, cache hits,
online quality signals. Offline accuracy metrics live in pipeline/evals.py."""

from __future__ import annotations

import hashlib
import json
import math
import threading
import time
import uuid
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path

import yaml
from langchain_core.callbacks import BaseCallbackHandler

from pipeline.prompting import estimate_tokens

# USD per 1M tokens. ILLUSTRATIVE ONLY: prices change. Put current prices in PRICING_FILE (yaml).
DEFAULT_PRICING = {"gpt-4o": {"input": 2.50, "output": 10.00}, "gpt-4o-mini": {"input": 0.15, "output": 0.60}}
FREE_PROVIDERS = {"ollama"}   # local models have no API cost


class Pricing:
    def __init__(self, table: dict | None = None):
        self.table = {**DEFAULT_PRICING, **(table or {})}

    @classmethod
    def from_file(cls, path: str | None) -> "Pricing":
        return cls(yaml.safe_load(Path(path).read_text()) if path else None)

    def cost(self, provider: str, model: str, tin: int, tout: int) -> float | None:
        """None when the model has no price entry (cost unknown, never guessed)."""
        if provider in FREE_PROVIDERS:
            return 0.0
        p = self.table.get(model)
        return None if p is None else (tin * p["input"] + tout * p["output"]) / 1e6


@dataclass
class LLMCall:
    step: str
    tier: str
    provider: str
    model: str
    in_tokens: int
    out_tokens: int
    estimated: bool          # True when the provider reported no usage and we estimated
    latency_ms: float


class _Usage(BaseCallbackHandler):
    """LangChain callback: records one LLMCall with provider-reported token usage."""

    def __init__(self, trace, step, tier, provider, model):
        self.trace, self.meta, self.t0, self.prompt = trace, (step, tier, provider, model), 0.0, ""

    def on_chat_model_start(self, serialized, messages, **kw):
        self.t0, self.prompt = time.perf_counter(), " ".join(str(m.content) for batch in messages for m in batch)

    def on_llm_start(self, serialized, prompts, **kw):
        self.t0, self.prompt = time.perf_counter(), " ".join(prompts)

    def on_llm_end(self, response, **kw):
        gen = response.generations[0][0]
        usage = getattr(getattr(gen, "message", None), "usage_metadata", None)
        if usage:
            tin, tout, est = usage.get("input_tokens", 0), usage.get("output_tokens", 0), False
        else:
            tin, tout, est = estimate_tokens(self.prompt), estimate_tokens(gen.text), True
        self.trace.calls.append(LLMCall(*self.meta, tin, tout, est, (time.perf_counter() - self.t0) * 1000))

    def on_llm_error(self, error, **kw):
        self.trace.flags.append("llm-error")


class Trace:
    """Everything observed about one request."""

    def __init__(self, provider: str = ""):
        self.id, self.t0, self.provider = uuid.uuid4().hex[:12], time.perf_counter(), provider
        self.calls: list[LLMCall] = []
        self.flags: list[str] = []
        self.status, self.tier, self.user, self.question = "error", "", "", ""
        self.cache_hit, self.ttft_ms, self.total_ms = False, None, None
        self.sql_ok = self.empty_result = self.grounded = None
        self.retries, self.extra = 0, {}

    def elapsed_ms(self) -> float:
        return (time.perf_counter() - self.t0) * 1000

    def first_token(self) -> None:
        if self.ttft_ms is None:
            self.ttft_ms = self.elapsed_ms()

    def lc_config(self, step: str, tier: str, model: str) -> dict:
        return {"callbacks": [_Usage(self, step, tier, self.provider, model)], "metadata": {"step": step, "tier": tier}}

    def finish(self, pricing: Pricing) -> dict:
        self.total_ms = self.elapsed_ms()
        if self.ttft_ms is None:
            self.ttft_ms = self.total_ms if self.cache_hit else None
        costs = [pricing.cost(c.provider, c.model, c.in_tokens, c.out_tokens) for c in self.calls]
        return {
            "request_id": self.id, "status": self.status, "user": hashlib.sha1(self.user.encode()).hexdigest()[:8],
            "tier": self.tier, "cache_hit": self.cache_hit,
            "ttft_ms": None if self.ttft_ms is None else round(self.ttft_ms, 1), "total_ms": round(self.total_ms, 1),
            "in_tokens": sum(c.in_tokens for c in self.calls), "out_tokens": sum(c.out_tokens for c in self.calls),
            "tokens_estimated": any(c.estimated for c in self.calls),
            "cost_usd": None if any(c is None for c in costs) else round(sum(costs), 6),
            "llm_calls": [asdict(c) for c in self.calls], "flags": self.flags,
            "sql_ok": self.sql_ok, "retries": self.retries, "empty_result": self.empty_result,
            "grounded": self.grounded, **self.extra,
        }


def _pct(values: list[float], p: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return round(s[max(0, math.ceil(p / 100 * len(s)) - 1)], 1)


class Metrics:
    """Appends one JSON line per request and keeps running aggregates."""

    def __init__(self, path: str | None = None, pricing: Pricing | None = None, log_questions: bool = False):
        self.path, self.pricing, self.log_questions = path, pricing or Pricing(), log_questions
        self.records: list[dict] = []
        self.last_eval: dict | None = None
        self._lock = threading.Lock()
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)

    def record(self, trace: Trace) -> dict:
        rec = trace.finish(self.pricing)
        if self.log_questions:
            rec["question"] = trace.question          # already PII-redacted
        with self._lock:
            self.records.append(rec)
            if self.path:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, default=str) + "\n")
        return rec

    def record_eval(self, report: dict) -> None:
        self.last_eval = report["summary"]
        if self.path:
            with open(Path(self.path).with_name("evals.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(report["summary"], default=str) + "\n")

    def summary(self) -> dict:
        with self._lock:
            recs = list(self.records)
        ok = [r for r in recs if r["status"] == "ok"]
        rate = lambda xs: round(sum(xs) / len(xs), 3) if xs else None   # noqa: E731
        costs = [r["cost_usd"] for r in recs]
        return {
            "requests": len(recs),
            "by_status": dict(Counter(r["status"] for r in recs)),
            "cache_hit_rate": rate([r["cache_hit"] for r in ok]),
            "total_ms": {"p50": _pct([r["total_ms"] for r in recs], 50), "p95": _pct([r["total_ms"] for r in recs], 95)},
            "ttft_ms": {"p50": _pct([r["ttft_ms"] for r in recs if r["ttft_ms"] is not None], 50),
                        "p95": _pct([r["ttft_ms"] for r in recs if r["ttft_ms"] is not None], 95)},
            "tokens": {"input": sum(r["in_tokens"] for r in recs), "output": sum(r["out_tokens"] for r in recs)},
            "cost_usd": round(sum(c for c in costs if c is not None), 6),
            "cost_unknown_requests": sum(1 for r in recs if r["cost_usd"] is None and r["llm_calls"]),
            "tiers": dict(Counter(r["tier"] for r in recs if r["tier"])),
            "by_database": dict(Counter(r["database"] for r in recs if r.get("database"))),
            "quality": {
                "sql_ok_rate": rate([r["sql_ok"] for r in recs if r["sql_ok"] is not None]),
                "avg_retries": rate([r["retries"] for r in recs if r["sql_ok"] is not None]),
                "empty_result_rate": rate([r["empty_result"] for r in recs if r["empty_result"] is not None]),
                "grounded_rate": rate([r["grounded"] for r in recs if r["grounded"] is not None]),
                "flags": dict(Counter(f for r in recs for f in r["flags"])),
            },
            "last_eval": self.last_eval,
        }

    def report(self) -> str:
        s = self.summary()
        lines = [f"requests: {s['requests']}  status: {s['by_status']}  cache hit rate: {s['cache_hit_rate']}",
                 f"latency ms  total p50/p95: {s['total_ms']['p50']}/{s['total_ms']['p95']}   "
                 f"ttft p50/p95: {s['ttft_ms']['p50']}/{s['ttft_ms']['p95']}",
                 f"tokens in/out: {s['tokens']['input']}/{s['tokens']['output']}   est. cost: ${s['cost_usd']}",
                 f"tiers: {s['tiers']}   quality: {s['quality']}"]
        if s["last_eval"]:
            lines.append(f"last eval: {s['last_eval']}")
        return "\n".join(lines)
