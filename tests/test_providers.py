import sys
import types
import urllib.error

import pytest
from langchain_core.runnables import RunnableLambda

import providers
import rag_sql_chatbot
from create_sample_db import create_database
from okf_generator import build_bundle, extract_json
from okf_utils import split_frontmatter
from providers import ProviderError, load_config, make_embeddings, make_llm


# --------------------------------- choosing provider + model --------------------------------- #
def test_openai_presets(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-x")
    c = load_config()
    assert (c.provider, c.model, c.embedding_provider, c.embedding_model) == ("openai", "gpt-4o", "openai", "text-embedding-3-small")
    assert load_config(for_descriptions=True).model == "gpt-4o-mini"


def test_model_precedence_flag_then_env_then_preset(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("CHAT_MODEL", "from-env")
    assert load_config().model == "from-env"
    assert load_config(model="from-flag").model == "from-flag"
    monkeypatch.setenv("OKF_MODEL", "okf-env")
    assert load_config(for_descriptions=True).model == "okf-env"


@pytest.mark.parametrize("alias,real", [("Gemini", "google_genai"), ("claude", "anthropic"), ("google-genai", "google_genai")])
def test_aliases(monkeypatch, alias, real):
    monkeypatch.setenv("LLM_API_KEY", "k")
    assert load_config(alias, "m", need_embeddings=False).provider == real


def test_any_other_provider_must_name_a_model(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    with pytest.raises(ProviderError, match="CHAT_MODEL"):
        load_config("anthropic")


def test_custom_base_url_disables_presets_and_borrowed_keys(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-REAL")
    with pytest.raises(ProviderError, match="CHAT_MODEL"):
        load_config(base_url="http://localhost:1234/v1")
    c = load_config(base_url="http://localhost:1234/v1", model="local", embedding_provider="none")
    assert c.api_key == "not-needed"                     # the real OpenAI key is never sent elsewhere
    monkeypatch.setenv("LLM_API_KEY", "mine")
    assert load_config(base_url="http://x/v1", model="m", embedding_provider="none").api_key == "mine"


# -------------------------------------------- keys -------------------------------------------- #
def test_key_sources(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "usual")
    assert load_config(need_embeddings=False).api_key == "usual"
    monkeypatch.setenv("LLM_API_KEY", "generic")
    assert load_config(need_embeddings=False).api_key == "generic"
    monkeypatch.delenv("LLM_API_KEY"), monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    assert load_config("gemini", "m", need_embeddings=False).api_key == "g"


def test_missing_key_names_the_variables():
    with pytest.raises(ProviderError, match="LLM_API_KEY.*OPENAI_API_KEY"):
        load_config()


def test_interactive_prompt_when_key_missing(monkeypatch):
    monkeypatch.setattr(providers.getpass, "getpass", lambda prompt: "typed-key")
    assert load_config(interactive=True, need_embeddings=False).api_key == "typed-key"
    monkeypatch.setattr(providers.getpass, "getpass", lambda prompt: "")
    with pytest.raises(ProviderError):
        load_config(interactive=True)


def test_ollama_needs_no_key():
    c = load_config("ollama")
    assert c.api_key is None and c.model == "qwen2.5-coder:7b" and c.embedding_model == "nomic-embed-text"


# ---------------------------------------- embeddings ---------------------------------------- #
def test_embedding_choices(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "a")
    monkeypatch.setenv("OPENAI_API_KEY", "o")
    with pytest.raises(ProviderError, match="EMBEDDING_PROVIDER"):
        load_config("anthropic", "claude-x")                # no default embedding model for this provider
    with pytest.raises(ProviderError, match="EMBEDDING_PROVIDER"):   # ...and the library confirms it has none
        make_embeddings(load_config("anthropic", "claude-x", embedding_model="whatever"))
    c = load_config("anthropic", "claude-x", embedding_provider="openai")
    assert (c.embedding_provider, c.embedding_model, c.embedding_api_key) == ("openai", "text-embedding-3-small", "o")
    assert make_embeddings(load_config("anthropic", "claude-x", embedding_provider="none")) is None


def test_embeddings_reuse_the_chat_key_for_the_same_service(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "chat-key")
    assert load_config("openai").embedding_api_key == "chat-key"
    monkeypatch.setenv("EMBEDDING_API_KEY", "emb-key")
    assert load_config("openai").embedding_api_key == "emb-key"


def test_custom_base_url_requires_an_explicit_embedding_choice():
    with pytest.raises(ProviderError, match="EMBEDDING_PROVIDER"):
        load_config("openai", "m", base_url="http://x/v1")


def test_embedding_model_required_for_non_preset(monkeypatch):
    monkeypatch.setenv("COHERE_API_KEY", "k")
    with pytest.raises(ProviderError, match="EMBEDDING_MODEL"):
        load_config("openai", "m", base_url="http://x/v1", embedding_provider="cohere")


# ------------------------------------- building models ------------------------------------- #
@pytest.fixture()
def recorder(monkeypatch):
    seen = {}
    monkeypatch.setattr("langchain.chat_models.init_chat_model",
                        lambda model, model_provider=None, **kw: seen.update(model=model, provider=model_provider, kw=kw) or "llm")
    return seen


def test_key_argument_names(recorder, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "k")
    make_llm(load_config("anthropic", "claude-x", need_embeddings=False))
    assert recorder["kw"] == {"temperature": 0, "api_key": "k", "timeout": 30.0, "max_retries": 2}
    make_llm(load_config("cohere", "command-x", need_embeddings=False))
    assert recorder["kw"]["cohere_api_key"] == "k" and "api_key" not in recorder["kw"]


def test_base_url_and_extra_are_passed_through(recorder, monkeypatch):
    monkeypatch.setenv("LLM_EXTRA", '{"temperature": null, "max_tokens": 50}')
    make_llm(load_config("openai", "m", base_url="http://x/v1", embedding_provider="none"))
    assert recorder["kw"] == {"max_tokens": 50, "base_url": "http://x/v1", "api_key": "not-needed", "timeout": 30.0, "max_retries": 2}


def test_bad_extra_json(monkeypatch):
    monkeypatch.setenv("LLM_EXTRA", "{nope")
    with pytest.raises(ProviderError, match="LLM_EXTRA"):
        load_config("ollama")


def test_unknown_provider_and_missing_package(monkeypatch):
    with pytest.raises(ProviderError, match="Unsupported"):
        make_llm(load_config("skynet", "m", need_embeddings=False))

    def boom(*a, **k):
        raise ImportError("Initializing X requires the langchain-x package. Please install it with `pip install langchain-x`")
    monkeypatch.setattr("langchain.chat_models.init_chat_model", boom)
    with pytest.raises(ProviderError, match="pip install langchain-x"):
        make_llm(load_config("ollama", need_embeddings=False))


def test_real_openai_and_ollama_objects_build_offline(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert make_llm(load_config("openai", "gpt-test")).model_name == "gpt-test"
    assert make_embeddings(load_config("openai")).model == "text-embedding-3-small"
    pytest.importorskip("langchain_ollama")
    assert make_llm(load_config("ollama")).model == "qwen2.5-coder:7b"


def test_real_anthropic_and_gemini_objects_build_offline(monkeypatch):
    pytest.importorskip("langchain_anthropic"), pytest.importorskip("langchain_google_genai")
    monkeypatch.setenv("LLM_API_KEY", "k")
    assert make_llm(load_config("anthropic", "claude-test", need_embeddings=False)).model == "claude-test"
    assert make_llm(load_config("gemini", "gemini-test", need_embeddings=False)).model == "gemini-test"


def test_tier_models(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    assert providers.tier_models(load_config()) == ("gpt-4o-mini", "gpt-4o")
    monkeypatch.setenv("FAST_MODEL", "tiny")
    monkeypatch.setenv("STRONG_MODEL", "big")
    assert providers.tier_models(load_config()) == ("tiny", "big")
    monkeypatch.setenv("LLM_API_KEY", "k")
    assert providers.tier_models(load_config("anthropic", "claude-x", need_embeddings=False)) == ("tiny", "big")
    monkeypatch.delenv("FAST_MODEL")
    assert providers.tier_models(load_config("anthropic", "claude-x", need_embeddings=False)) == (None, "big")


# -------------------------------------- listing models -------------------------------------- #
def fake_get(monkeypatch, payload, seen=None):
    def get(url, headers=None):
        if seen is not None:
            seen.update(url=url, headers=headers)
        return payload
    monkeypatch.setattr(providers, "_http_get_json", get)


def test_list_models_per_provider(monkeypatch):
    seen = {}
    fake_get(monkeypatch, {"models": [{"name": "models/g1", "supportedGenerationMethods": ["generateContent"]},
                                      {"name": "models/e1", "supportedGenerationMethods": ["embedContent"]}]}, seen)
    monkeypatch.setenv("GOOGLE_API_KEY", "gk")
    assert providers.list_models(load_config("gemini", "m", need_embeddings=False)) == {"chat": ["g1"], "embedding": ["e1"]}
    assert seen["headers"] == {"x-goog-api-key": "gk"}
    fake_get(monkeypatch, {"models": [{"name": "qwen"}, {"name": "nomic-embed-text:latest"}]})
    assert providers.list_models(load_config("ollama", need_embeddings=False)) == {
        "chat": ["qwen"], "embedding": ["nomic-embed-text:latest"]}
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ak")
    fake_get(monkeypatch, {"data": [{"id": "claude-b"}, {"id": "claude-a"}]}, seen)
    assert providers.list_models(load_config("anthropic", "m", need_embeddings=False))["chat"] == ["claude-a", "claude-b"]
    assert seen["headers"]["x-api-key"] == "ak"
    monkeypatch.setenv("OPENAI_API_KEY", "ok")
    fake_get(monkeypatch, {"data": [{"id": "gpt-4o"}, {"id": "text-embedding-3-small"}, {"id": "whisper-1"}]})
    assert providers.list_models(load_config(need_embeddings=False)) == {"chat": ["gpt-4o"], "embedding": ["text-embedding-3-small"]}
    fake_get(monkeypatch, {"data": [{"id": "meta/llama"}, {"id": "bge-embed"}]}, seen)
    c = load_config("openai", "m", base_url="http://srv/v1", embedding_provider="none")
    assert providers.list_models(c) == {"chat": ["meta/llama"], "embedding": ["bge-embed"]} and seen["url"] == "http://srv/v1/models"


def test_list_models_errors(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "k")
    with pytest.raises(ProviderError, match="not supported"):
        providers.list_models(load_config("groq", "m", need_embeddings=False))

    def refused(url, headers=None):
        raise urllib.error.URLError("refused")
    monkeypatch.setattr(providers, "_http_get_json", refused)
    with pytest.raises(ProviderError, match="ollama serve"):
        providers.list_models(load_config("ollama", need_embeddings=False))


def test_cli_list_models_and_missing_key(monkeypatch, capsys):
    fake_get(monkeypatch, {"models": [{"name": "m1"}]})
    monkeypatch.setattr(sys, "argv", ["x", "--provider", "ollama", "--list-models"])
    rag_sql_chatbot.main()
    assert "m1" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["x", "--provider", "gemini", "--chat-model", "m", "--database-url", "sqlite:///x.db"])
    with pytest.raises(SystemExit, match="GOOGLE_API_KEY"):
        rag_sql_chatbot.main()


@pytest.mark.parametrize("provider,message,expected", [
    ("openai", "Error code: 429 - insufficient_quota", "credit"),
    ("gemini", "429 RESOURCE_EXHAUSTED", "rate limit"),
    ("gemini", "404 models/foo is not found", "EMBEDDING_PROVIDER=none"),
    ("ollama", "model 'foo' not found", "ollama pull"),
    ("ollama", "[Errno 111] Connection refused", "ollama serve"),
    ("openai", "401 Incorrect API key provided", ".env"),
    ("openai", "Unsupported value: 'temperature' does not support 0", "LLM_EXTRA"),
])
def test_explain_error(provider, message, expected):
    assert expected in providers.explain_error(provider, message)


# ------------------------------- descriptions from any provider ------------------------------- #
def test_extract_json():
    assert extract_json('Sure!\n```json\n{"a": 1}\n```') == {"a": 1}
    with pytest.raises(ValueError):
        extract_json("no json")


def test_generator_uses_the_model_and_falls_back(tmp_path, capsys):
    url = f"sqlite:///{tmp_path / 's.db'}"
    create_database(url)
    reply = '```json\n{"description": "Customers who bought things.", "tags": ["Sales", "people here"]}\n```'
    build_bundle(url, str(tmp_path / "a"), llm=RunnableLambda(lambda _: reply))
    meta, _ = split_frontmatter((tmp_path / "a" / "customers.md").read_text())
    assert meta["description"] == "Customers who bought things." and meta["tags"] == ["sales", "people-here"]
    build_bundle(url, str(tmp_path / "b"), llm=RunnableLambda(lambda _: "I cannot"))
    assert split_frontmatter((tmp_path / "b" / "orders.md").read_text())[0]["description"].startswith("Table `orders`")
    assert "AI description failed" in capsys.readouterr().out


def test_generator_without_a_key_still_works(tmp_path, capsys):
    url = f"sqlite:///{tmp_path / 's.db'}"
    create_database(url)
    build_bundle(url, str(tmp_path / "b"))
    out = capsys.readouterr().out
    assert "OPENAI_API_KEY" in out and "plain descriptions" in out and (tmp_path / "b" / "orders.md").exists()
