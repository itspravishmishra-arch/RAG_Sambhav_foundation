import asyncio
import json
import types

import pytest
import yaml
from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.runnables import RunnableLambda

from pipeline import batch
from pipeline.batch import Job, JobStore, LocalBackend, OpenAIBatchBackend, Worker, parse_output
from pipeline.observability import LLMCall, Metrics, Pricing, Trace, _pct


# -------------------------------------------- observability -------------------------------------------- #
def test_pricing():
    p = Pricing()
    assert p.cost("openai", "gpt-4o", 1_000_000, 0) == 2.5 and p.cost("openai", "gpt-4o-mini", 0, 1_000_000) == 0.6
    assert p.cost("openai", "unknown-model", 10, 10) is None            # never guessed
    assert p.cost("ollama", "anything", 10**6, 10**6) == 0.0            # local models are free


def test_pricing_file(tmp_path):
    f = tmp_path / "p.yaml"
    f.write_text(yaml.safe_dump({"my-model": {"input": 1.0, "output": 2.0}}))
    assert Pricing.from_file(str(f)).cost("x", "my-model", 1_000_000, 1_000_000) == 3.0


def finished(trace, pricing=None):
    return trace.finish(pricing or Pricing())


def test_trace_totals_cost_and_ttft():
    t = Trace("openai")
    t.calls += [LLMCall("sql", "strong", "openai", "gpt-4o", 1000, 100, False, 5.0),
                LLMCall("answer", "fast", "openai", "gpt-4o-mini", 500, 50, True, 3.0)]
    t.first_token()
    rec = finished(t)
    assert (rec["in_tokens"], rec["out_tokens"], rec["tokens_estimated"]) == (1500, 150, True)
    assert rec["cost_usd"] == pytest.approx((1000 * 2.5 + 100 * 10 + 500 * .15 + 50 * .6) / 1e6, rel=1e-6)
    assert rec["ttft_ms"] <= rec["total_ms"]
    t2 = Trace("openai")
    t2.calls.append(LLMCall("sql", "strong", "openai", "mystery", 1, 1, False, 1.0))
    assert finished(t2)["cost_usd"] is None
    hit = Trace()
    hit.cache_hit = True
    assert finished(hit)["ttft_ms"] == finished(hit)["total_ms"] or finished(hit)["ttft_ms"] is not None


def test_percentiles():
    assert _pct([], 50) is None and _pct([10, 20, 30, 40], 50) == 20 and _pct(list(range(1, 101)), 95) == 95


def test_metrics_summary_and_jsonl(tmp_path):
    m = Metrics(str(tmp_path / "logs" / "r.jsonl"), log_questions=True)
    for i, (hit, status, ok) in enumerate([(False, "ok", True), (True, "ok", True), (False, "blocked", None), (False, "ok", False)]):
        t = Trace("openai")
        t.status, t.cache_hit, t.sql_ok, t.question, t.user = status, hit, ok, f"q{i}", "u"
        if status == "ok" and not hit:
            t.calls.append(LLMCall("sql", "strong", "openai", "gpt-4o", 100, 10, False, 1.0))
            t.tier, t.grounded, t.retries = "strong", i != 3, i
        m.record(t)
    s = m.summary()
    assert s["requests"] == 4 and s["by_status"] == {"ok": 3, "blocked": 1}
    assert s["cache_hit_rate"] == pytest.approx(1 / 3, abs=.001)
    assert s["tokens"] == {"input": 200, "output": 20} and s["tiers"] == {"strong": 2}
    assert s["quality"]["sql_ok_rate"] == pytest.approx(2 / 3, abs=.001) and s["quality"]["grounded_rate"] == .5
    lines = (tmp_path / "logs" / "r.jsonl").read_text().splitlines()
    assert len(lines) == 4 and json.loads(lines[0])["question"] == "q0" and "u" not in json.loads(lines[0])["user"]
    m.record_eval({"summary": {"execution_accuracy": 1.0}})
    assert "execution_accuracy" in m.report() and (tmp_path / "logs" / "evals.jsonl").exists()


def test_questions_are_not_logged_by_default(tmp_path):
    m = Metrics(str(tmp_path / "r.jsonl"))
    t = Trace()
    t.question = "secret question"
    m.record(t)
    assert "secret question" not in (tmp_path / "r.jsonl").read_text()


# ----------------------------------------------- batch queue ----------------------------------------------- #
def test_job_store_lifecycle(tmp_path):
    store = JobStore(str(tmp_path / "jobs.db"))
    a, b = store.submit("llm", {"prompt": "x"}), store.submit("llm", {"prompt": "y"})
    claimed = store.claim(10)
    assert {j.id for j in claimed} == {a, b} and store.claim(10) == []
    store.finish(a, "ok")
    assert store.fail(b, "boom", max_attempts=2) == "queued" and store.fail(b, "boom", max_attempts=2) == "failed"
    assert store.counts() == {"done": 1, "failed": 1}
    c = store.submit("llm", {"prompt": "z"})
    store.claim(1)
    assert store.recover() == 1 and store.claim(1)[0].id == c               # crash recovery
    assert JobStore(str(tmp_path / "jobs.db")).counts()["done"] == 1        # durable across restarts


def run(coro):
    return asyncio.run(coro)


def test_worker_with_local_backend_llm_and_embeddings():
    store = JobStore()
    ids = [store.submit("llm", {"prompt": f"p{i}"}) for i in range(5)] + [store.submit("embed", {"texts": ["a", "b"]})]
    backend = LocalBackend(RunnableLambda(lambda p: f"re:{p}"), DeterministicFakeEmbedding(size=4), concurrency=2, rate_per_s=1000)
    run(Worker(store, backend, batch_size=4).drain())
    done = {r["id"]: r for r in store.results()}
    assert store.counts() == {"done": 6} and done[ids[0]]["result"].startswith("re:") and len(done[ids[5]]["result"]) == 2


def test_failed_jobs_are_retried_then_marked_failed():
    store = JobStore()
    store.submit("llm", {"prompt": "x"})
    store.submit("nonsense", {})
    seen = []

    def flaky(prompt):
        seen.append(prompt)
        raise RuntimeError("provider down")
    run(Worker(store, LocalBackend(RunnableLambda(flaky)), max_attempts=2, backoff_s=0).drain())
    assert store.counts() == {"failed": 2} and len(seen) == 2
    assert "unknown job kind" in store.results("failed")[1]["error"]


def test_backend_crash_requeues_everything():
    class Boom:
        async def run(self, jobs):
            raise RuntimeError("network")
    store = JobStore()
    store.submit("llm", {"prompt": "x"})
    run(Worker(store, Boom(), max_attempts=3, backoff_s=0).run_once())
    assert store.counts() == {"queued": 1}


class FakeOpenAI:
    """Minimal stand-in for the OpenAI SDK's file + batch endpoints."""

    def __init__(self):
        self.uploads, self.endpoints, self.polls = [], [], 0
        self.files = types.SimpleNamespace(create=self._create, content=self._content)
        self.batches = types.SimpleNamespace(create=self._bcreate, retrieve=self._bget)

    def _create(self, file, purpose):
        assert purpose == "batch"
        self.uploads.append(file[1].decode())
        return types.SimpleNamespace(id=f"f{len(self.uploads)}")

    def _bcreate(self, input_file_id, endpoint, completion_window):
        self.endpoints.append((endpoint, completion_window))
        self.polls = 0
        return types.SimpleNamespace(id="b", status="validating", output_file_id=None)

    def _bget(self, bid):
        self.polls += 1
        done = self.polls >= 2
        return types.SimpleNamespace(id=bid, status="completed" if done else "in_progress", output_file_id="out" if done else None)

    def _content(self, fid):
        out = []
        for n, line in enumerate(self.uploads[-1].splitlines()):
            req = json.loads(line)
            if req["url"].endswith("embeddings"):
                body = {"data": [{"index": 1, "embedding": [2.0]}, {"index": 0, "embedding": [1.0]}]}
            else:
                body = {"choices": [{"message": {"content": "S:" + req["body"]["messages"][0]["content"]}}]}
            rec = {"custom_id": req["custom_id"], "response": {"status_code": 200, "body": body}}
            if req["body"].get("messages") and req["body"]["messages"][0]["content"] == "bad":
                rec = {"custom_id": req["custom_id"], "response": {"status_code": 400, "body": {"error": {"message": "nope"}}}}
            out.append(json.dumps(rec))
        return types.SimpleNamespace(text="\n".join(out))


def test_openai_batch_backend_end_to_end_with_a_fake_client():
    client = FakeOpenAI()
    backend = OpenAIBatchBackend(client, "gpt-4o-mini", poll_s=0)
    jobs = [Job("j1", "llm", {"prompt": "hello"}), Job("j2", "llm", {"prompt": "bad"}), Job("j3", "embed", {"texts": ["a", "b"]}),
            Job("j4", "weird", {})]
    out = run(backend.run(jobs))
    assert out["j1"] == (True, "S:hello") and out["j2"][0] is False and out["j3"] == (True, [[1.0], [2.0]])
    assert out["j4"][0] is False and "unsupported" in out["j4"][1]
    assert client.endpoints == [("/v1/chat/completions", "24h"), ("/v1/embeddings", "24h")]
    line = json.loads(client.uploads[0].splitlines()[0])
    assert line == {"custom_id": "j1", "method": "POST", "url": "/v1/chat/completions",
                    "body": {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "hello"}], "temperature": 0}}


def test_batch_that_never_produces_output_fails_the_jobs():
    client = FakeOpenAI()
    client._bget = lambda bid: types.SimpleNamespace(id=bid, status="expired", output_file_id=None)
    client.batches.retrieve = client._bget
    out = run(OpenAIBatchBackend(client, "m", poll_s=0).run([Job("j1", "llm", {"prompt": "x"})]))
    assert out["j1"] == (False, "batch expired")


def test_parse_output_handles_blank_lines_and_errors():
    text = "\n" + json.dumps({"custom_id": "a", "error": {"code": "x"}}) + "\n\n"
    assert parse_output(text)["a"][0] is False


def test_cli_submit_status_results(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr("okf_utils.load_env", lambda: None)
    src, db, out = tmp_path / "in.txt", str(tmp_path / "j.db"), tmp_path / "out.jsonl"
    src.write_text('plain line\n\n{"text": "json line"}\n')
    batch.main(["--db", db, "submit", "--file", str(src), "--template", "Summarise: {text}"])
    assert "queued 2 llm jobs" in capsys.readouterr().out
    batch.main(["--db", db, "status"])
    assert "'queued': 2" in capsys.readouterr().out
    store = JobStore(db)
    run(Worker(store, LocalBackend(RunnableLambda(lambda p: p.upper()))).drain())
    batch.main(["--db", db, "results", "--out", str(out)])
    assert "SUMMARISE: JSON LINE" in out.read_text()
