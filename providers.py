"""Choose the AI service: any provider LangChain supports, by name, with your own key.

You name a provider (openai, anthropic, google_genai, groq, mistralai, cohere, deepseek, xai,
together, fireworks, ollama, ...), a model and an API key. Any OpenAI-compatible server
(OpenRouter, LM Studio, vLLM, ...) works too: provider "openai" + LLM_BASE_URL.

Settings: command-line options first, then environment / .env:
    LLM_PROVIDER, CHAT_MODEL, LLM_API_KEY, LLM_BASE_URL, LLM_EXTRA (JSON of extra model kwargs)
    FAST_MODEL, STRONG_MODEL        (model routing tiers; see pipeline/routing.py)
    EMBEDDING_PROVIDER, EMBEDDING_MODEL, EMBEDDING_API_KEY, EMBEDDING_BASE_URL, EMBEDDING_EXTRA
    OKF_MODEL                       (drafting table descriptions)
EMBEDDING_PROVIDER=none switches table search to keyword search (no embeddings service).
"""

from __future__ import annotations

import getpass
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field

DEFAULT_OLLAMA_URL = "http://localhost:11434"
PLACEHOLDER_KEY = "not-needed"   # self-hosted servers often ignore the key, clients still want one
NO_EMBEDDINGS = "none"


class ProviderError(Exception):
    """An AI-settings problem the user can fix (missing key, package, model...)."""


ALIASES = {"gemini": "google_genai", "google": "google_genai", "claude": "anthropic", "mistral": "mistralai",
           "azure": "azure_openai", "grok": "xai", "vertex": "google_vertexai"}

# Convenience defaults for three providers; every other provider needs CHAT_MODEL.
PRESETS = {
    "openai": {"chat": "gpt-4o", "describe": "gpt-4o-mini", "fast": "gpt-4o-mini",
               "embedding": "text-embedding-3-small"},
    "google_genai": {"chat": "gemini-flash-latest", "describe": "gemini-flash-latest",
                     "embedding": "gemini-embedding-001"},
    "ollama": {"chat": "qwen2.5-coder:7b", "describe": "qwen2.5-coder:7b", "embedding": "nomic-embed-text"},
}

# Usual key variable(s) per provider. Providers listed here need a key; others (ollama,
# cloud-credential services) are never asked for one.
KEY_ENV = {
    "openai": ("OPENAI_API_KEY",), "anthropic": ("ANTHROPIC_API_KEY",),
    "google_genai": ("GOOGLE_API_KEY", "GEMINI_API_KEY"), "groq": ("GROQ_API_KEY",),
    "mistralai": ("MISTRAL_API_KEY",), "cohere": ("COHERE_API_KEY",), "deepseek": ("DEEPSEEK_API_KEY",),
    "xai": ("XAI_API_KEY",), "together": ("TOGETHER_API_KEY",), "fireworks": ("FIREWORKS_API_KEY",),
    "perplexity": ("PPLX_API_KEY",), "nvidia": ("NVIDIA_API_KEY",), "openrouter": ("OPENROUTER_API_KEY",),
    "azure_openai": ("AZURE_OPENAI_API_KEY",),
}
# Name of the "api key" argument (checked against the real classes for openai, anthropic,
# google_genai, groq, mistralai, cohere, deepseek, xai, together, fireworks).
KEY_KWARG = {"cohere": "cohere_api_key"}


def normalize_provider(name: str) -> str:
    value = name.strip().lower().replace("-", "_")
    return ALIASES.get(value, value)


@dataclass
class AIConfig:
    provider: str
    model: str | None = None
    api_key: str | None = None
    base_url: str | None = None
    extra: dict = field(default_factory=dict)
    embedding_provider: str = NO_EMBEDDINGS
    embedding_model: str | None = None
    embedding_api_key: str | None = None
    embedding_base_url: str | None = None
    embedding_extra: dict = field(default_factory=dict)

    def summary(self) -> list[str]:
        where = f" at {self.base_url}" if self.base_url else ""
        lines = [f"AI service: {self.provider} (model: {self.model}){where}"]
        if self.embedding_provider == NO_EMBEDDINGS:
            lines.append("Table search: keyword search (no embeddings service)")
        else:
            lines.append(f"Table search: {self.embedding_provider} embeddings (model: {self.embedding_model})")
        return lines


def _env(name: str) -> str | None:
    return (os.environ.get(name) or "").strip() or None


def _parse_extra(name: str) -> dict:
    raw = _env(name)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ProviderError(f'{name} must be valid JSON, for example {{"temperature": null}}. ({exc})') from exc
    if not isinstance(data, dict):
        raise ProviderError(f'{name} must be a JSON object such as {{"temperature": null}}.')
    return data


def _resolve_key(provider, base_url, generic_name, interactive, fallback=None):
    """LLM_API_KEY / EMBEDDING_API_KEY, then the provider's usual variable.

    The usual variable (e.g. OPENAI_API_KEY) is NOT used with a custom base URL, so one
    company's key is never sent to another server by accident.
    """
    key = _env(generic_name) or fallback
    if not key and not base_url:
        for name in KEY_ENV.get(provider, ()):
            key = _env(name)
            if key:
                break
    if key:
        return key
    if provider not in KEY_ENV:
        return None
    if base_url:
        return PLACEHOLDER_KEY
    if interactive:
        typed = getpass.getpass(
            f"Enter your API key for {provider} (hidden, used for this run only; Enter to cancel): ").strip()
        if typed:
            return typed
    raise ProviderError(f"No API key found for '{provider}'. Set {generic_name} "
                        f"(or {' or '.join(KEY_ENV[provider])}) in your .env file.")


def load_config(provider=None, model=None, base_url=None, embedding_provider=None, embedding_model=None,
                embedding_base_url=None, *, need_model=True, need_embeddings=True,
                for_descriptions=False, interactive=False) -> AIConfig:
    """Combine command-line options, environment variables and defaults into one AIConfig."""
    name = normalize_provider(provider or _env("LLM_PROVIDER") or "openai")
    base_url = base_url or _env("LLM_BASE_URL") or (_env("OLLAMA_BASE_URL") if name == "ollama" else None)
    use_presets = base_url is None or name == "ollama"
    preset = PRESETS.get(name, {}) if use_presets else {}

    chat_model = model or (_env("OKF_MODEL") if for_descriptions else None) or _env("CHAT_MODEL")
    if not chat_model:
        chat_model = (preset.get("describe") if for_descriptions else None) or preset.get("chat")
    if need_model and not chat_model:
        raise ProviderError(f"No model chosen for '{name}'. Set CHAT_MODEL in .env (or pass --chat-model). "
                            "Run with --list-models to see the names your account can use.")

    config = AIConfig(provider=name, model=chat_model, base_url=base_url, extra=_parse_extra("LLM_EXTRA"))
    config.api_key = _resolve_key(name, base_url, "LLM_API_KEY", interactive)
    if not need_embeddings:
        return config

    raw = embedding_provider or _env("EMBEDDING_PROVIDER")
    if raw:
        emb = NO_EMBEDDINGS if raw.strip().lower() in {"none", "keyword", "off", "no"} else normalize_provider(raw)
        explicit = True
    elif use_presets:
        emb, explicit = name, False
    else:
        raise ProviderError("You set a custom LLM_BASE_URL, so also choose how to search the table notes: set "
                            "EMBEDDING_PROVIDER to a service that offers embeddings (for example openai, "
                            "google_genai, ollama, huggingface), or to 'none' for plain keyword search.")
    config.embedding_provider = emb
    config.embedding_extra = _parse_extra("EMBEDDING_EXTRA")
    if emb == NO_EMBEDDINGS:
        return config

    own_base = embedding_base_url or _env("EMBEDDING_BASE_URL")
    config.embedding_base_url = own_base or (None if explicit else base_url)
    emb_presets = PRESETS.get(emb, {}) if (config.embedding_base_url is None or emb == "ollama") else {}
    config.embedding_model = embedding_model or _env("EMBEDDING_MODEL") or emb_presets.get("embedding")
    if not config.embedding_model:
        raise ProviderError(f"No embedding model chosen for '{emb}'. Not every provider offers embeddings: set "
                            "EMBEDDING_PROVIDER (+ EMBEDDING_MODEL) to one that does, for example openai, "
                            "google_genai or ollama, or EMBEDDING_PROVIDER=none for keyword search.")
    same = emb == name and config.embedding_base_url == base_url
    config.embedding_api_key = _resolve_key(emb, config.embedding_base_url, "EMBEDDING_API_KEY", interactive,
                                            fallback=config.api_key if same else None)
    return config


def tier_models(config: AIConfig) -> tuple[str | None, str]:
    """(fast_model, strong_model). fast is None (routing off) unless FAST_MODEL or a preset exists."""
    strong = _env("STRONG_MODEL") or config.model
    preset = PRESETS.get(config.provider, {}) if (config.base_url is None or config.provider == "ollama") else {}
    fast = _env("FAST_MODEL") or preset.get("fast")
    return (None if fast == strong else fast), strong


TIMEOUT_CHAT = {"openai", "anthropic", "google_genai"}   # accept timeout/max_retries (checked against the classes)
TIMEOUT_EMBEDDING = {"openai"}


def _model_kwargs(provider, base_url, key, extra, timeouts=frozenset()):
    kwargs = dict(extra)
    if provider in timeouts:                      # bounded latency: no request may hang for minutes
        kwargs.setdefault("timeout", float(_env("LLM_TIMEOUT_S") or 30))
        kwargs.setdefault("max_retries", int(_env("LLM_MAX_RETRIES") or 2))
    kwargs.setdefault("temperature", 0)           # steady, repeatable SQL
    if kwargs.get("temperature") is None:
        kwargs.pop("temperature")                 # some models refuse any temperature
    if base_url:
        kwargs["base_url"] = base_url
    if key:
        kwargs[KEY_KWARG.get(provider, "api_key")] = key
    return kwargs


def _first_line(exc: Exception) -> str:
    return (str(exc).strip().splitlines() or ["unknown error"])[0][:300]


def make_llm(config: AIConfig):
    """LangChain chat model for the configured provider."""
    if not config.model:
        raise ProviderError("No model chosen. Set CHAT_MODEL in .env (or pass --chat-model).")
    try:
        from langchain.chat_models import init_chat_model
    except ImportError as exc:
        raise ProviderError("The 'langchain' package is missing. Run: pip install -r requirements.txt") from exc
    kwargs = _model_kwargs(config.provider, config.base_url, config.api_key, config.extra, TIMEOUT_CHAT)
    try:
        return init_chat_model(config.model, model_provider=config.provider, **kwargs)
    except ImportError as exc:
        raise ProviderError(str(exc)) from exc  # message already names the package to install
    except ValueError as exc:
        if "Unsupported" in str(exc):
            raise ProviderError(str(exc)) from exc
        raise ProviderError(f"Could not set up the AI model ({config.provider}): {_first_line(exc)}") from exc
    except Exception as exc:
        raise ProviderError(f"Could not set up the AI model ({config.provider}): {_first_line(exc)}") from exc


def make_embeddings(config: AIConfig):
    """LangChain embeddings model, or None when keyword search was chosen."""
    if config.embedding_provider == NO_EMBEDDINGS:
        return None
    try:
        from langchain.embeddings import init_embeddings
    except ImportError as exc:
        raise ProviderError("The 'langchain' package is missing. Run: pip install -r requirements.txt") from exc
    kwargs = _model_kwargs(config.embedding_provider, config.embedding_base_url,
                           config.embedding_api_key, config.embedding_extra, TIMEOUT_EMBEDDING)
    kwargs.pop("temperature", None)
    try:
        return init_embeddings(config.embedding_model, provider=config.embedding_provider, **kwargs)
    except ImportError as exc:
        raise ProviderError(str(exc)) from exc
    except ValueError as exc:
        if "not supported" in str(exc):
            raise ProviderError(
                f"'{config.embedding_provider}' cannot be used to search the notes. Set EMBEDDING_PROVIDER to a "
                "service that offers embeddings (for example openai, google_genai, ollama, huggingface, cohere, "
                "mistralai), or to 'none' for plain keyword search.") from exc
        raise ProviderError(f"Could not set up the embeddings ({config.embedding_provider}): {_first_line(exc)}") from exc
    except Exception as exc:
        raise ProviderError(f"Could not set up the embeddings ({config.embedding_provider}): {_first_line(exc)}") from exc


def privacy_note(config: AIConfig) -> str:
    if "google_genai" in (config.provider, config.embedding_provider):
        return ("If you use Google's free tier, prompts and answers may be used by Google to improve "
                "its products. Do not use confidential or client data.")
    return ""


def _http_get_json(url: str, headers: dict | None = None) -> dict:
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=15) as response:
        return json.load(response)


def list_models(config: AIConfig) -> dict[str, list[str]]:
    """Models this key can use: {'chat': [...], 'embedding': [...]} (a few providers only)."""
    provider, base, key = config.provider, config.base_url, config.api_key
    try:
        if provider == "google_genai":
            data = _http_get_json("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
                                  {"x-goog-api-key": key or ""})
            chat, emb = [], []
            for item in data.get("models", []):
                name = str(item.get("name", "")).removeprefix("models/")
                methods = item.get("supportedGenerationMethods") or []
                if "embedContent" in methods:
                    emb.append(name)
                elif "generateContent" in methods:
                    chat.append(name)
            return {"chat": sorted(chat), "embedding": sorted(emb)}
        if provider == "ollama":
            data = _http_get_json((base or DEFAULT_OLLAMA_URL).rstrip("/") + "/api/tags")
            names = sorted(str(m.get("name", "")) for m in data.get("models", []))
            return {"chat": [n for n in names if "embed" not in n], "embedding": [n for n in names if "embed" in n]}
        if provider == "anthropic":
            data = _http_get_json("https://api.anthropic.com/v1/models?limit=100",
                                  {"x-api-key": key or "", "anthropic-version": "2023-06-01"})
            return {"chat": sorted(str(m.get("id", "")) for m in data.get("data", [])), "embedding": []}
        if provider == "openai":  # OpenAI itself, or any OpenAI-compatible server via a base URL
            data = _http_get_json((base or "https://api.openai.com/v1").rstrip("/") + "/models",
                                  {"Authorization": f"Bearer {key or ''}"})
            ids = sorted(str(m.get("id", "")) for m in data.get("data", []))
            if base:
                return {"chat": [i for i in ids if "embed" not in i.lower()],
                        "embedding": [i for i in ids if "embed" in i.lower()]}
            skip = ("embedding", "audio", "image", "realtime", "tts", "transcribe", "search", "moderation")
            return {"chat": [i for i in ids if i.startswith(("gpt", "o1", "o3", "o4", "chatgpt"))
                             and not any(w in i for w in skip)],
                    "embedding": [i for i in ids if "embedding" in i]}
    except urllib.error.HTTPError as exc:
        raise ProviderError(f"{provider} answered with an error ({exc.code}). Check your key and its permissions.") from exc
    except (urllib.error.URLError, OSError) as exc:
        if provider == "ollama":
            raise ProviderError(f"Could not reach Ollama at {base or DEFAULT_OLLAMA_URL}. Is it running? "
                                "Start it with: ollama serve") from exc
        raise ProviderError(f"Could not reach {provider}. Check your internet connection.") from exc
    raise ProviderError(f"Listing models is not supported for '{provider}' here. "
                        "Look up the model names on the provider's website and set CHAT_MODEL.")


def model_list_text(config: AIConfig) -> str:
    models = list_models(config)
    lines = [f"Models available for '{config.provider}':", "", "Chat models (use with --chat-model):"]
    lines += [f"  {n}" for n in models["chat"]] or ["  (none found)"]
    lines += ["", "Embedding models (use with --embedding-model):"]
    lines += [f"  {n}" for n in models["embedding"]] or ["  (none offered by this provider)"]
    return "\n".join(lines)


def explain_error(provider: str, message: str) -> str:
    """Short suggestion for a common error message ('' if none)."""
    t = message.lower()
    if provider == "ollama" and any(w in t for w in ("connection refused", "failed to connect",
                                                     "connect call failed", "connecterror")):
        return "Is Ollama running? Start it with: ollama serve"
    if "temperature" in t and any(w in t for w in ("unsupported", "not support", "does not support")):
        return 'This model rejects a temperature setting. Put {"temperature": null} in LLM_EXTRA in .env.'
    if any(w in t for w in ("429", "quota", "rate limit", "resource_exhausted", "insufficient")):
        return "You may be out of credit or have hit the rate limit. Wait a minute, or check billing and limits."
    if any(w in t for w in ("not found", "404", "does not exist", "no such model")):
        extra = " For Ollama, download the model first: ollama pull <model>." if provider == "ollama" else ""
        return ("That model may not exist for your account. Check the name (--list-models works for some "
                f"providers). If this service has no embeddings, set EMBEDDING_PROVIDER=none.{extra}")
    if any(w in t for w in ("401", "403", "api key", "api_key", "authentication", "unauthorized", "permission denied")):
        return "Your API key may be wrong or missing permissions. Check the key in .env."
    return ""


def add_cli_args(parser) -> None:
    """The AI options shared by every command-line tool."""
    for flag, help_ in [("--provider", "AI service name (default: LLM_PROVIDER, else openai)"),
                        ("--chat-model", "chat model (default depends on provider)"),
                        ("--base-url", "custom server for the chat model (OpenAI-compatible etc.)"),
                        ("--embedding-provider", "service for table search, or 'none' for keyword search"),
                        ("--embedding-model", "embedding model"), ("--embedding-base-url", "custom embeddings server")]:
        parser.add_argument(flag, default=None, help=help_)


def config_from_args(args, **kwargs) -> AIConfig:
    return load_config(args.provider, args.chat_model, args.base_url, args.embedding_provider,
                       args.embedding_model, args.embedding_base_url, **kwargs)
