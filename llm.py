"""LLM provider abstraction.

RepoLens is built so the deterministic parts (diff parsing, rules, retrieval,
triage heuristics) always run, and the LLM only *adds* judgement and prose on
top. If no API key is configured, or the API call fails, agents degrade to
their offline path instead of failing the whole webhook.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Protocol

import httpx

log = logging.getLogger("repolens.llm")


class LLM(Protocol):
    online: bool

    def complete(self, system: str, user: str, max_tokens: int = 700) -> str | None:
        """Return text, or None if the provider is unavailable."""


class OfflineLLM:
    """Placeholder provider. Agents see ``online == False`` and use heuristics."""

    online = False

    def complete(self, system: str, user: str, max_tokens: int = 700) -> str | None:
        return None


RETRY_STATUS = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 3
MAX_WAIT = 20.0          # seconds; a longer Retry-After means the quota is spent, so give up rather than hang a request


def explain_failure(exc: Exception) -> str:
    """One plain sentence saying what went wrong, safe to show (it never contains a key)."""
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        hint = {401: "the key was rejected", 403: "the key is not allowed to use this model or API",
                404: "the model name or endpoint was not found", 429: "the rate limit or free quota is used up",
                400: "the request was refused (often a wrong model name)"}.get(code, "the server reported an error")
        return f"HTTP {code}: {hint}"
    if isinstance(exc, httpx.TimeoutException):
        return "the request timed out"
    if isinstance(exc, httpx.ConnectError):
        return "could not connect (check the network or the endpoint address)"
    return f"unexpected reply ({type(exc).__name__})"


class _HTTPModel:
    """Shared request handling: retries rate limits and server errors a couple of times, remembers why a call failed."""

    online = True
    timeout = 60.0

    def __init__(self, client: httpx.Client | None, sleep: Callable[[float], None] = time.sleep) -> None:
        self.client = client or httpx.Client(timeout=self.timeout)
        self.last_error = ""
        self._sleep = sleep

    def _post(self, url: str, headers: dict[str, str], body: dict) -> dict | None:
        self.last_error = ""
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                resp = self.client.post(url, headers=headers, json=body)
                if resp.status_code in RETRY_STATUS and attempt < MAX_ATTEMPTS:
                    wait = self._wait(resp, attempt)
                    if wait is not None:
                        self._sleep(wait)
                        continue
                resp.raise_for_status()
                data = resp.json()
                return data if isinstance(data, dict) else None
            except httpx.TimeoutException as exc:
                self.last_error = explain_failure(exc)
                if attempt < MAX_ATTEMPTS:
                    continue
            except (httpx.HTTPError, ValueError) as exc:
                self.last_error = explain_failure(exc)
            break
        log.warning("LLM call failed, falling back to offline path: %s", self.last_error)
        return None

    @staticmethod
    def _wait(resp: httpx.Response, attempt: int) -> float | None:
        """Seconds to wait before retrying, or None when the server asks for longer than is sensible."""
        try:
            asked = float(resp.headers.get("retry-after", ""))
        except ValueError:
            asked = 0.0
        wait = asked if asked > 0 else 1.5 * attempt
        return wait if wait <= MAX_WAIT else None

    def _text(self, pull: Callable[[dict], str | None], data: dict | None) -> str | None:
        if data is None:
            return None
        try:
            text = (pull(data) or "").strip()
        except (AttributeError, TypeError, IndexError, KeyError):
            text = ""
        if not text and not self.last_error:
            self.last_error = "the model returned no text (it may have been blocked or ran out of tokens)"
        return text or None


class AnthropicLLM(_HTTPModel):
    def __init__(self, api_key: str, model: str, client: httpx.Client | None = None, base_url: str = "https://api.anthropic.com/v1",
                 sleep: Callable[[float], None] = time.sleep) -> None:
        super().__init__(client, sleep)
        self.api_key, self.model, self.url = api_key, model, base_url.rstrip("/") + "/messages"

    def complete(self, system: str, user: str, max_tokens: int = 700) -> str | None:
        data = self._post(
            self.url,
            {"x-api-key": self.api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
            {"model": self.model, "max_tokens": max_tokens, "system": system, "messages": [{"role": "user", "content": user}]})
        return self._text(lambda d: "".join(b.get("text", "") for b in d.get("content", []) if b.get("type") == "text"), data)


class GeminiLLM(_HTTPModel):
    """Google's Gemini API (generateContent). The key travels in a header, never in the URL."""

    def __init__(self, api_key: str, model: str, base_url: str = "https://generativelanguage.googleapis.com/v1beta",
                 client: httpx.Client | None = None, sleep: Callable[[float], None] = time.sleep) -> None:
        super().__init__(client, sleep)
        self.api_key, self.model, self.base_url = api_key, model, base_url.rstrip("/")

    def complete(self, system: str, user: str, max_tokens: int = 700) -> str | None:
        data = self._post(
            f"{self.base_url}/models/{self.model}:generateContent",
            {"x-goog-api-key": self.api_key, "content-type": "application/json"},
            {"systemInstruction": {"parts": [{"text": system}]},
             "contents": [{"role": "user", "parts": [{"text": user}]}],
             # Gemini's "thinking" tokens count against the output cap, so leave room for them.
             "generationConfig": {"maxOutputTokens": max_tokens + 1024}})
        return self._text(lambda d: "".join(p.get("text", "") for p in (d.get("candidates") or [{}])[0].get("content", {}).get("parts", [])), data)


class OpenAICompatLLM(_HTTPModel):
    """Any server that speaks the OpenAI chat-completions format: Groq, OpenRouter, Ollama, vLLM, LM Studio."""

    timeout = 120.0

    def __init__(self, base_url: str, model: str, api_key: str = "", client: httpx.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        super().__init__(client, sleep)
        self.base_url, self.model, self.api_key = base_url.rstrip("/"), model, api_key

    def complete(self, system: str, user: str, max_tokens: int = 700) -> str | None:
        headers = {"content-type": "application/json"}
        if self.api_key:
            headers["authorization"] = f"Bearer {self.api_key}"
        data = self._post(f"{self.base_url}/chat/completions", headers,
                          {"model": self.model, "max_tokens": max_tokens,
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        return self._text(lambda d: (d.get("choices") or [{}])[0].get("message", {}).get("content"), data)


# provider -> (environment variable holding its key, default base URL, default model)
PROVIDERS: dict[str, tuple[str, str, str]] = {
    "anthropic": ("ANTHROPIC_API_KEY", "", "claude-sonnet-5-5"),
    "gemini": ("GEMINI_API_KEY", "https://generativelanguage.googleapis.com/v1beta", "gemini-flash-latest"),
    "groq": ("GROQ_API_KEY", "https://api.groq.com/openai/v1", "llama-3.3-70b-versatile"),
    "openrouter": ("OPENROUTER_API_KEY", "https://openrouter.ai/api/v1", ""),
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1", ""),
    "ollama": ("", "http://localhost:11434/v1", "llama3.1"),
}


def resolve_llm(settings: object) -> tuple[str, str, str, str] | None:
    """Work out (provider, api_key, base_url, model) from the settings, or None for offline mode."""
    import os

    s = settings
    provider = getattr(s, "llm_provider", "")
    base = getattr(s, "llm_base_url", "")
    explicit_key = getattr(s, "llm_api_key", "")
    if not provider:
        if getattr(s, "anthropic_api_key", ""):
            provider = "anthropic"
        else:
            for name, (env, _, _) in PROVIDERS.items():
                if env and (os.getenv(env) or (name == "gemini" and os.getenv("GOOGLE_API_KEY"))):
                    provider = name
                    break
            else:
                if explicit_key and base:
                    provider = "openai"
                elif base:
                    provider = "ollama"      # a local server that needs no key
    if provider not in PROVIDERS:
        if provider:
            log.warning("Unknown REPOLENS_LLM_PROVIDER %r; using the offline path. Choose one of: %s", provider, ", ".join(PROVIDERS))
        return None
    env, default_base, default_model = PROVIDERS[provider]
    key = explicit_key or (getattr(s, "anthropic_api_key", "") if provider == "anthropic" else "")
    key = key or (os.getenv(env, "") if env else "") or (os.getenv("GOOGLE_API_KEY", "") if provider == "gemini" else "")
    model = getattr(s, "model", "") or default_model
    if provider != "ollama" and not key:
        return None
    if not model:
        log.warning("%s needs a model name: set REPOLENS_MODEL. Using the offline path.", provider)
        return None
    return provider, key, base or default_base, model


def make_llm(settings: object) -> LLM:
    spec = resolve_llm(settings)
    if spec is None:
        return OfflineLLM()
    provider, key, base, model = spec
    if provider == "anthropic":
        return AnthropicLLM(key, model, base_url=base or "https://api.anthropic.com/v1")
    if provider == "gemini":
        return GeminiLLM(key, model, base)
    return OpenAICompatLLM(base, model, key)
