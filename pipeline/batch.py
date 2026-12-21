"""Batch queue + workers for non-real-time LLM work: bulk summaries, bulk embeddings, offline jobs.

JobStore (SQLite, durable) -> Worker (claims jobs, retries failures) -> Backend:
  LocalBackend        bounded-concurrency calls through any LangChain provider (rate-limited)
  OpenAIBatchBackend  the provider's asynchronous Batch API (discounted vs real-time pricing)

CLI: python -m pipeline.batch submit|run|status|results
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Job:
    id: str
    kind: str                     # "llm" (payload: prompt) | "embed" (payload: texts)
    payload: dict
    attempts: int = 0
    status: str = "queued"
    result: object = None
    error: str | None = None


class JobStore:
    def __init__(self, path: str = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db, self.lock = sqlite3.connect(path, check_same_thread=False), threading.Lock()
        self.db.execute("create table if not exists jobs (id text primary key, kind text, payload text, "
                        "status text, result text, error text, attempts int, updated real)")
        self.db.commit()

    def submit(self, kind: str, payload: dict) -> str:
        jid = uuid.uuid4().hex[:12]
        with self.lock:
            self.db.execute("insert into jobs values (?,?,?,?,?,?,?,?)",
                            (jid, kind, json.dumps(payload), "queued", None, None, 0, time.time()))
            self.db.commit()
        return jid

    def claim(self, n: int) -> list[Job]:
        with self.lock:
            rows = self.db.execute("select id, kind, payload, attempts from jobs where status='queued' "
                                   "order by updated limit ?", (n,)).fetchall()
            self.db.executemany("update jobs set status='running', updated=? where id=?",
                                [(time.time(), r[0]) for r in rows])
            self.db.commit()
        return [Job(i, k, json.loads(p), a, "running") for i, k, p, a in rows]

    def finish(self, jid: str, result) -> None:
        with self.lock:
            self.db.execute("update jobs set status='done', result=?, error=null, updated=? where id=?",
                            (json.dumps(result, default=str), time.time(), jid))
            self.db.commit()

    def fail(self, jid: str, error: str, max_attempts: int) -> str:
        with self.lock:
            attempts = self.db.execute("select attempts from jobs where id=?", (jid,)).fetchone()[0] + 1
            status = "queued" if attempts < max_attempts else "failed"
            self.db.execute("update jobs set status=?, error=?, attempts=?, updated=? where id=?",
                            (status, error[:500], attempts, time.time(), jid))
            self.db.commit()
        return status

    def recover(self) -> int:
        """After a crash: jobs stuck in 'running' go back to the queue."""
        with self.lock:
            n = self.db.execute("update jobs set status='queued' where status='running'").rowcount
            self.db.commit()
        return n

    def counts(self) -> dict[str, int]:
        with self.lock:
            return dict(self.db.execute("select status, count(*) from jobs group by status").fetchall())

    def results(self, status: str = "done") -> list[dict]:
        with self.lock:
            rows = self.db.execute("select id, kind, payload, result, error from jobs where status=?", (status,)).fetchall()
        return [{"id": i, "kind": k, "payload": json.loads(p), "result": json.loads(r) if r else None, "error": e}
                for i, k, p, r, e in rows]


def _text(message) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, list):
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return str(content)


class LocalBackend:
    """Runs jobs now, with bounded concurrency and an optional requests-per-second cap."""

    def __init__(self, llm=None, embeddings=None, concurrency: int = 8, rate_per_s: float = 0.0):
        self.llm, self.embeddings, self.rate = llm, embeddings, rate_per_s
        self.sem, self._pace_lock, self._next = asyncio.Semaphore(concurrency), asyncio.Lock(), 0.0

    async def _pace(self):
        if not self.rate:
            return
        async with self._pace_lock:
            now = time.monotonic()
            wait, self._next = max(0.0, self._next - now), max(self._next, now) + 1 / self.rate
        if wait:
            await asyncio.sleep(wait)

    async def _one(self, job: Job):
        async with self.sem:
            await self._pace()
            if job.kind == "llm":
                return _text(await self.llm.ainvoke(job.payload["prompt"]))
            if job.kind == "embed":
                return await self.embeddings.aembed_documents(job.payload["texts"])
            raise ValueError(f"unknown job kind '{job.kind}'")

    async def run(self, jobs: list[Job]) -> dict[str, tuple[bool, object]]:
        out = await asyncio.gather(*(self._one(j) for j in jobs), return_exceptions=True)
        return {j.id: ((False, f"{type(r).__name__}: {r}") if isinstance(r, Exception) else (True, r))
                for j, r in zip(jobs, out)}


def parse_output(text: str) -> dict[str, tuple[bool, object]]:
    """Parse a Batch API output file (JSONL) into {custom_id: (ok, value)}."""
    out = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        resp = r.get("response") or {}
        body = resp.get("body") or {}
        if r.get("error") or resp.get("status_code", 200) >= 400:
            out[r["custom_id"]] = (False, json.dumps(r.get("error") or body.get("error") or "error")[:300])
        elif "choices" in body:
            out[r["custom_id"]] = (True, body["choices"][0]["message"]["content"])
        elif "data" in body:
            out[r["custom_id"]] = (True, [d["embedding"] for d in sorted(body["data"], key=lambda d: d["index"])])
        else:
            out[r["custom_id"]] = (False, "unrecognised response")
    return out


class OpenAIBatchBackend:
    """OpenAI Batch API: upload JSONL, poll until finished (a completion window, e.g. 24h), download.
    Cheaper than real-time calls but NOT low-latency: use it for offline work only."""

    URLS = {"llm": "/v1/chat/completions", "embed": "/v1/embeddings"}

    def __init__(self, client, model: str, embedding_model: str = "text-embedding-3-small",
                 poll_s: float = 30.0, window: str = "24h", max_wait_s: float = 26 * 3600):
        self.client, self.model, self.embedding_model = client, model, embedding_model
        self.poll_s, self.window, self.max_wait_s = poll_s, window, max_wait_s

    def build_lines(self, jobs: list[Job], kind: str) -> list[dict]:
        def body(j):
            if kind == "llm":
                return {"model": self.model, "messages": [{"role": "user", "content": j.payload["prompt"]}],
                        "temperature": 0}
            return {"model": self.embedding_model, "input": j.payload["texts"]}
        return [{"custom_id": j.id, "method": "POST", "url": self.URLS[kind], "body": body(j)} for j in jobs]

    async def _submit(self, jobs: list[Job], kind: str):
        data = "\n".join(json.dumps(line) for line in self.build_lines(jobs, kind)).encode()
        up = await asyncio.to_thread(self.client.files.create, file=("batch.jsonl", data), purpose="batch")
        batch = await asyncio.to_thread(self.client.batches.create, input_file_id=up.id,
                                        endpoint=self.URLS[kind], completion_window=self.window)
        waited = 0.0
        while batch.status not in ("completed", "failed", "expired", "cancelled"):
            if waited > self.max_wait_s:
                return {j.id: (False, "batch timed out") for j in jobs}
            await asyncio.sleep(self.poll_s)
            waited += self.poll_s
            batch = await asyncio.to_thread(self.client.batches.retrieve, batch.id)
        if not getattr(batch, "output_file_id", None):
            return {j.id: (False, f"batch {batch.status}") for j in jobs}
        content = await asyncio.to_thread(self.client.files.content, batch.output_file_id)
        parsed = parse_output(content.text)
        return {j.id: parsed.get(j.id, (False, "no result returned")) for j in jobs}

    async def run(self, jobs: list[Job]):
        out = {j.id: (False, f"unsupported job kind '{j.kind}'") for j in jobs}
        for kind in self.URLS:
            group = [j for j in jobs if j.kind == kind]
            if group:
                out.update(await self._submit(group, kind))
        return out


class Worker:
    """Claims queued jobs in batches, runs them on a backend, records results, retries failures."""

    def __init__(self, store: JobStore, backend, batch_size: int = 50, max_attempts: int = 3, backoff_s: float = 2.0):
        self.store, self.backend = store, backend
        self.batch_size, self.max_attempts, self.backoff_s = batch_size, max_attempts, backoff_s

    async def run_once(self) -> int:
        jobs = self.store.claim(self.batch_size)
        if not jobs:
            return 0
        try:
            results = await self.backend.run(jobs)
        except Exception as exc:  # whole-batch failure: every job is retried
            results = {j.id: (False, f"backend error: {exc}") for j in jobs}
        retried = False
        for job in jobs:
            ok, value = results.get(job.id, (False, "no result"))
            if ok:
                self.store.finish(job.id, value)
            else:
                retried |= self.store.fail(job.id, str(value), self.max_attempts) == "queued"
        if retried:
            await asyncio.sleep(self.backoff_s)
        return len(jobs)

    async def drain(self) -> None:
        while await self.run_once():
            pass

    async def run_forever(self, poll_s: float = 5.0) -> None:
        while True:
            if not await self.run_once():
                await asyncio.sleep(poll_s)


def main(argv=None) -> None:
    import providers
    from okf_utils import load_env
    load_env()
    p = argparse.ArgumentParser(prog="python -m pipeline.batch", description="Batch queue for offline LLM jobs.")
    p.add_argument("--db", default="logs/jobs.db")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("submit", help="queue one job per line of a file (plain text or JSON with text/prompt)")
    s.add_argument("--kind", choices=["llm", "embed"], default="llm")
    s.add_argument("--file", required=True)
    s.add_argument("--template", default="{text}", help='prompt template for llm jobs, e.g. "Summarise: {text}"')
    r = sub.add_parser("run", help="process the queue")
    r.add_argument("--backend", choices=["local", "openai-batch"], default="local")
    r.add_argument("--concurrency", type=int, default=8)
    r.add_argument("--rate", type=float, default=0.0, help="max requests per second (local backend)")
    r.add_argument("--forever", action="store_true")
    r.add_argument("--provider"), r.add_argument("--chat-model"), r.add_argument("--embedding-model")
    sub.add_parser("status")
    o = sub.add_parser("results")
    o.add_argument("--out")
    args = p.parse_args(argv)
    store = JobStore(args.db)

    if args.cmd == "submit":
        n = 0
        for line in Path(args.file).read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                text = obj.get("text") or obj.get("prompt") if isinstance(obj, dict) else line
            except json.JSONDecodeError:
                text = line
            payload = {"prompt": args.template.format(text=text)} if args.kind == "llm" else {"texts": [text]}
            store.submit(args.kind, payload)
            n += 1
        print(f"queued {n} {args.kind} jobs")
    elif args.cmd == "status":
        print(store.counts())
    elif args.cmd == "results":
        rows = store.results()
        text = "\n".join(json.dumps(r, default=str) for r in rows)
        Path(args.out).write_text(text, encoding="utf-8") if args.out else print(text)
    else:
        try:
            cfg = providers.load_config(args.provider, args.chat_model, embedding_model=args.embedding_model)
            if args.backend == "openai-batch":
                if cfg.provider != "openai" or cfg.base_url:
                    raise providers.ProviderError("openai-batch needs LLM_PROVIDER=openai without a base URL.")
                from openai import OpenAI
                backend = OpenAIBatchBackend(OpenAI(api_key=cfg.api_key), cfg.model,
                                             cfg.embedding_model or "text-embedding-3-small")
            else:
                backend = LocalBackend(providers.make_llm(cfg), providers.make_embeddings(cfg),
                                       args.concurrency, args.rate)
        except providers.ProviderError as err:
            raise SystemExit(str(err))
        print(f"recovered {store.recover()} interrupted jobs")
        worker = Worker(store, backend)
        asyncio.run(worker.run_forever() if args.forever else worker.drain())
        print(store.counts())


if __name__ == "__main__":
    main()
