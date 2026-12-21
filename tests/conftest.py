import pytest
from langchain_core.embeddings import DeterministicFakeEmbedding
from langchain_core.runnables import RunnableLambda

import okf_generator
import rag_sql_chatbot
from create_sample_db import create_database
from okf_generator import build_bundle
from pipeline.config import PipelineConfig
from pipeline.orchestrator import ChatPipeline
from rag_sql_chatbot import make_engine

ENV_VARS = ["OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", "GEMINI_API_KEY", "LLM_PROVIDER", "LLM_API_KEY",
            "LLM_BASE_URL", "LLM_EXTRA", "CHAT_MODEL", "FAST_MODEL", "STRONG_MODEL", "OKF_MODEL", "EMBEDDING_PROVIDER",
            "EMBEDDING_MODEL", "EMBEDDING_API_KEY", "EMBEDDING_BASE_URL", "EMBEDDING_EXTRA", "OLLAMA_BASE_URL"]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(rag_sql_chatbot, "load_env", lambda: None)   # a developer's real .env must not leak into tests
    monkeypatch.setattr(okf_generator, "load_env", lambda: None)


@pytest.fixture()
def db_url(tmp_path):
    url = f"sqlite:///{tmp_path / 'shop.db'}"
    create_database(url)
    return url


@pytest.fixture()
def bundle(db_url, tmp_path):
    out = tmp_path / "bundle"
    build_bundle(db_url, str(out), enrich=False)
    return out


class Script:
    """A fake chat model that answers by prompt type and records what it was asked."""

    def __init__(self, sql=("SELECT COUNT(*) AS n FROM customers",), answer="Done.",
                 condensed="How many customers are in India?", label="SIMPLE", db_choice="NONE"):
        self.sql, self.answer, self.condensed, self.label, self.db_choice = list(sql), answer, condensed, label, db_choice
        self.log, self.prompts = [], []
        self.llm = RunnableLambda(self._respond)

    def _respond(self, prompt_value):
        text = prompt_value.to_string()
        self.prompts.append(text)
        if "Standalone question:" in text:
            step, out = "condense", self.condensed
        elif "Database:" in text:
            step, out = "dbselect", self.db_choice
        elif "Label:" in text:
            step, out = "classify", self.label
        elif "Corrected SQL query:" in text or "Corrected MQL query:" in text:
            step, out = "repair", self.sql.pop(0) if len(self.sql) > 1 else self.sql[0]
        elif "SQL query:" in text or "MQL query:" in text:
            step, out = "sql", self.sql.pop(0) if len(self.sql) > 1 else self.sql[0]
        else:
            step, out = "answer", self.answer
        self.log.append(step)
        return out


@pytest.fixture()
def make_pipeline(db_url, bundle, tmp_path):
    def factory(strong, fast=None, embeddings="fake", cfg=None, auth=None, rbac=None, **kw):
        cfg = cfg or PipelineConfig(auth_mode="off", answer_mode="llm", rate_limit_per_min=0, metrics_file=None, rbac_file=str(tmp_path / "none.yaml"))
        llms, models = {"strong": strong.llm}, {"strong": "strong-model"}
        if fast:
            llms["fast"], models["fast"] = fast.llm, "fast-model"
        emb = DeterministicFakeEmbedding(size=32) if embeddings == "fake" else embeddings
        return ChatPipeline.build(make_engine(db_url), str(bundle), emb, llms, models, "fake", cfg,
                                  auth=auth, rbac=rbac, **kw)
    return factory
