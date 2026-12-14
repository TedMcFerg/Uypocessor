"""LLM-independent provider abstraction for Uypocessor.

Supports local Ollama and cloud APIs (OpenAI-compatible, Google Gemini,
Anthropic Claude) using only the Python standard library, plus a NullProvider
for deterministic offline operation.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from http.client import HTTPException
import json
import os
import re
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

DEFAULT_TIMEOUT_SECONDS = 300
DEFAULT_MAX_OUTPUT_TOKENS = 768
MAX_RESPONSE_BYTES = 524_288
DEFAULT_OLLAMA_MODEL = "ornith-1.5:9b"
DEFAULT_OLLAMA_CHAT_URL = "http://127.0.0.1:11434/api/chat"
DEFAULT_OPENAI_BASE = "https://api.openai.com/v1"
DEFAULT_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"

KNOWN_PROVIDERS = frozenset({"ollama", "openai", "openai-compatible", "gemini", "anthropic", "none", "offline"})
_CODE_FENCE_RE = re.compile(r"^```(?:json|uypocode|uypo)?\s*\r?\n([\s\S]*?)\r?\n```$", re.IGNORECASE)


def strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    match = _CODE_FENCE_RE.match(cleaned)
    return match.group(1).strip() if match else cleaned


def parse_json_object(raw: str) -> dict[str, Any]:
    """Parse a JSON object resiliently from model output."""
    text = strip_code_fence(raw)
    candidates = [text]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        sliced = text[start : end + 1]
        if sliced != text:
            candidates.append(sliced)
    last_exc: Exception | None = None
    for candidate in candidates:
        for strict in (True, False):
            try:
                parsed = json.loads(candidate, strict=strict)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                last_exc = exc
    raise ValueError(f"Invalid JSON object from LLM provider: {last_exc}")


def _post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json", **(headers or {})}
    last_exc: Exception | None = None
    for attempt in range(2):
        request = Request(url, data=body, headers=req_headers, method="POST")
        try:
            with urlopen(request, timeout=timeout) as response:
                data = response.read(MAX_RESPONSE_BYTES + 1)
        except HTTPError as exc:
            detail = ""
            try:
                detail = exc.read(4096).decode("utf-8", errors="replace").strip()
            except OSError:
                pass
            if exc.code >= 500 and attempt == 0:
                last_exc = exc
                continue
            raise RuntimeError(f"LLM HTTP {exc.code}: {detail or exc.reason}") from exc
        except (OSError, HTTPException) as exc:
            if attempt == 0:
                last_exc = exc
                continue
            raise RuntimeError(f"LLM network request failed: {exc}") from exc
        if len(data) > MAX_RESPONSE_BYTES:
            raise RuntimeError("LLM response exceeded maximum allowed size.")
        parsed = json.loads(data.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise RuntimeError("LLM provider returned a non-object HTTP JSON envelope.")
        return parsed
    raise RuntimeError(f"LLM request failed after retries: {last_exc}")


class LLMProvider(ABC):
    """Minimal provider contract isolating model transport from the Uypo engine."""

    name: str = "base"
    available: bool = True

    def __init__(
        self,
        *,
        model: str | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    ):
        self.model = model
        self.timeout = max(1, int(timeout))
        self.max_output_tokens = max(128, int(max_output_tokens))

    @abstractmethod
    def complete_json(
        self,
        system: str,
        prompt: str,
        *,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        """Request a single structured JSON object from the model."""


class NullProvider(LLMProvider):
    """Offline sentinel provider; signals deterministic fallback without model calls."""

    name = "none"
    available = False

    def __init__(self):
        super().__init__(model=None, timeout=1)

    def complete_json(self, system: str, prompt: str, *, temperature: float = 0.2) -> dict[str, Any]:
        raise RuntimeError("No LLM provider configured (offline mode).")


class OllamaProvider(LLMProvider):
    """Local (or remote) Ollama provider via `/api/chat`."""

    name = "ollama"

    def __init__(
        self,
        *,
        model: str,
        api_base: str | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        think: bool | None = None,
    ):
        super().__init__(model=model, timeout=timeout, max_output_tokens=max_output_tokens)
        env_ctx = os.environ.get("UYPOCESSOR_NUM_CTX", "").strip()
        self.num_ctx = int(env_ctx) if env_ctx.isdigit() and int(env_ctx) >= 1024 else None
        if think is None:
            env_think = os.environ.get("UYPOCESSOR_OLLAMA_THINK", "").strip().lower()
            self.think = env_think in ("1", "true", "yes", "on")
        else:
            self.think = bool(think)
        base = (api_base or os.environ.get("UYPOCESSOR_OLLAMA_URL") or DEFAULT_OLLAMA_CHAT_URL).strip()
        if base.endswith("/api/generate"):
            self.url = base
            self._use_generate = True
        elif base.endswith("/api/chat"):
            self.url = base
            self._use_generate = False
        else:
            self.url = base.rstrip("/") + "/api/chat"
            self._use_generate = False

    def _build_payload(
        self,
        system: str,
        prompt: str,
        *,
        temperature: float,
        num_predict: int,
        include_think: bool,
        think_value: bool,
    ) -> dict[str, Any]:
        options: dict[str, Any] = {
            "temperature": temperature,
            "num_predict": num_predict,
        }
        if self.num_ctx is not None:
            options["num_ctx"] = self.num_ctx
        if self._use_generate:
            payload: dict[str, Any] = {
                "model": self.model,
                "system": system,
                "prompt": prompt,
                "stream": False,
                "format": "json",
                "options": options,
            }
        else:
            payload = {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                "stream": False,
                "format": "json",
                "options": options,
            }
        if include_think:
            payload["think"] = think_value
        return payload

    def _extract_ollama_text(self, envelope: dict[str, Any]) -> tuple[str, str]:
        if self._use_generate:
            text = envelope.get("response")
            thinking = envelope.get("thinking")
        else:
            msg = envelope.get("message")
            if isinstance(msg, dict):
                text = msg.get("content")
                thinking = msg.get("thinking")
            else:
                text = envelope.get("response")
                thinking = envelope.get("thinking")
        return (
            text.strip() if isinstance(text, str) else "",
            thinking.strip() if isinstance(thinking, str) else "",
        )

    def complete_json(self, system: str, prompt: str, *, temperature: float = 0.2) -> dict[str, Any]:
        if not self.model:
            raise ValueError("OllamaProvider requires a model name.")
        # Disable hidden thinking traces by default for structured JSON calls so
        # reasoning models (e.g. ornith-1.5:9b / Qwen3) don't exhaust num_predict
        # inside `message.thinking` and return empty `message.content`.
        payload = self._build_payload(
            system,
            prompt,
            temperature=temperature,
            num_predict=self.max_output_tokens,
            include_think=True,
            think_value=self.think,
        )
        try:
            envelope = _post_json(self.url, payload, timeout=self.timeout)
        except RuntimeError as exc:
            # Older Ollama versions or models that reject the `think` parameter.
            if "400" in str(exc) and "think" in str(exc).lower():
                payload.pop("think", None)
                envelope = _post_json(self.url, payload, timeout=self.timeout)
            else:
                raise

        text, thinking = self._extract_ollama_text(envelope)
        if not text:
            # Retry once with thinking explicitly disabled and extra token budget.
            retry_payload = self._build_payload(
                system,
                prompt,
                temperature=temperature,
                num_predict=max(self.max_output_tokens, 1024),
                include_think=True,
                think_value=False,
            )
            try:
                retry_env = _post_json(self.url, retry_payload, timeout=self.timeout)
                text, thinking = self._extract_ollama_text(retry_env)
                envelope = retry_env
            except RuntimeError:
                pass
        if not text and thinking:
            try:
                return parse_json_object(thinking)
            except ValueError:
                pass
        if not text:
            done_reason = envelope.get("done_reason") or "unknown"
            raise ValueError(f"Empty content in Ollama response (done_reason={done_reason}).")
        return parse_json_object(text)


class OpenAICompatibleProvider(LLMProvider):
    """OpenAI and OpenAI-compatible `/chat/completions` provider."""

    name = "openai"

    def __init__(
        self,
        *,
        model: str,
        api_base: str | None = None,
        api_key: str | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
    ):
        super().__init__(model=model, timeout=timeout)
        base = (
            api_base
            or os.environ.get("UYPOCESSOR_API_BASE")
            or os.environ.get("OPENAI_BASE_URL")
            or DEFAULT_OPENAI_BASE
        ).strip().rstrip("/")
        self.url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        self.api_key = (
            api_key
            or os.environ.get("UYPOCESSOR_API_KEY")
            or os.environ.get("OPENAI_API_KEY")
            or ""
        ).strip()

    def complete_json(self, system: str, prompt: str, *, temperature: float = 0.2) -> dict[str, Any]:
        if not self.model:
            raise ValueError("OpenAICompatibleProvider requires a model name.")
        headers: dict[str, str] = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload: dict[str, Any] = {
            "model": self.model,
            "temperature": temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        }
        try:
            envelope = _post_json(self.url, payload, headers=headers, timeout=self.timeout)
        except RuntimeError as exc:
            # Some OpenAI-compatible servers do not accept response_format=json_object.
            if "400" in str(exc) and "response_format" in str(exc).lower():
                payload.pop("response_format", None)
                envelope = _post_json(self.url, payload, headers=headers, timeout=self.timeout)
            else:
                raise
        choices = envelope.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ValueError("Missing choices in OpenAI-compatible response.")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Empty message content in OpenAI-compatible response.")
        return parse_json_object(content)


class GeminiProvider(LLMProvider):
    """Native Google Gemini REST API provider."""

    name = "gemini"

    def __init__(
        self,
        *,
        model: str,
        api_base: str | None = None,
        api_key: str | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
    ):
        super().__init__(model=model, timeout=timeout)
        self.api_base = (api_base or os.environ.get("UYPOCESSOR_API_BASE") or DEFAULT_GEMINI_BASE).strip().rstrip("/")
        self.api_key = (
            api_key
            or os.environ.get("UYPOCESSOR_API_KEY")
            or os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
            or ""
        ).strip()

    def complete_json(self, system: str, prompt: str, *, temperature: float = 0.2) -> dict[str, Any]:
        if not self.model:
            raise ValueError("GeminiProvider requires a model name.")
        if not self.api_key:
            raise ValueError("GeminiProvider requires GEMINI_API_KEY, GOOGLE_API_KEY, or UYPOCESSOR_API_KEY.")
        model_id = self.model[7:] if self.model.startswith("models/") else self.model
        url = f"{self.api_base}/models/{quote(model_id, safe='')}:generateContent"
        payload = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": temperature,
                "responseMimeType": "application/json",
            },
        }
        envelope = _post_json(url, payload, headers={"x-goog-api-key": self.api_key}, timeout=self.timeout)
        candidates = envelope.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise ValueError("Missing candidates in Gemini response.")
        content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
        parts = content.get("parts") if isinstance(content, dict) else None
        if not isinstance(parts, list) or not parts:
            raise ValueError("Missing parts in Gemini response.")
        text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict)).strip()
        if not text:
            raise ValueError("Empty text in Gemini response.")
        return parse_json_object(text)


class AnthropicProvider(LLMProvider):
    """Native Anthropic Messages API provider."""

    name = "anthropic"

    def __init__(
        self,
        *,
        model: str,
        api_base: str | None = None,
        api_key: str | None = None,
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
    ):
        super().__init__(model=model, timeout=timeout)
        self.url = (api_base or os.environ.get("UYPOCESSOR_API_BASE") or DEFAULT_ANTHROPIC_URL).strip()
        self.api_key = (
            api_key
            or os.environ.get("UYPOCESSOR_API_KEY")
            or os.environ.get("ANTHROPIC_API_KEY")
            or ""
        ).strip()

    def complete_json(self, system: str, prompt: str, *, temperature: float = 0.2) -> dict[str, Any]:
        if not self.model:
            raise ValueError("AnthropicProvider requires a model name.")
        if not self.api_key:
            raise ValueError("AnthropicProvider requires ANTHROPIC_API_KEY or UYPOCESSOR_API_KEY.")
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
        }
        payload = {
            "model": self.model,
            "max_tokens": 2048,
            "temperature": temperature,
            "system": system,
            "messages": [{"role": "user", "content": prompt}],
        }
        envelope = _post_json(self.url, payload, headers=headers, timeout=self.timeout)
        blocks = envelope.get("content")
        if not isinstance(blocks, list) or not blocks:
            raise ValueError("Missing content blocks in Anthropic response.")
        text = "".join(
            str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        ).strip()
        if not text:
            raise ValueError("Empty text in Anthropic response.")
        return parse_json_object(text)


@dataclass(frozen=True)
class ProviderSpec:
    provider: str
    model: str | None
    api_base: str | None = None
    api_key: str | None = None
    timeout: int = DEFAULT_TIMEOUT_SECONDS


def parse_provider_model(
    provider: str | None,
    model: str | None,
    *,
    default_provider: str = "ollama",
    default_model: str | None = DEFAULT_OLLAMA_MODEL,
) -> tuple[str, str | None]:
    """Resolve provider + model, supporting optional ``provider:model`` prefix notation."""
    env_provider = os.environ.get("UYPOCESSOR_PROVIDER", "").strip().lower()
    env_model = (
        os.environ.get("UYPOCESSOR_MODEL", "").strip()
        or os.environ.get("UYPOCESSOR_OLLAMA_MODEL", "").strip()
    )
    chosen_provider = (provider or env_provider or default_provider or "ollama").strip().lower()
    chosen_model = model.strip() if isinstance(model, str) and model.strip() else (env_model or None)

    if chosen_model and ":" in chosen_model:
        prefix, rest = chosen_model.split(":", 1)
        low_prefix = prefix.strip().lower()
        if low_prefix in KNOWN_PROVIDERS and rest.strip():
            chosen_provider = low_prefix
            chosen_model = rest.strip()

    if chosen_provider in ("none", "offline"):
        return "none", None
    if not chosen_model and chosen_provider == "ollama":
        chosen_model = default_model or DEFAULT_OLLAMA_MODEL
    if not chosen_model:
        return "none", None
    return chosen_provider, chosen_model


def create_provider(
    *,
    provider: str | None = None,
    model: str | None = None,
    api_base: str | None = None,
    api_key: str | None = None,
    timeout: int | None = None,
    max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
    default_provider: str = "ollama",
    default_model: str | None = DEFAULT_OLLAMA_MODEL,
) -> LLMProvider:
    """Instantiate an LLMProvider from explicit args, env vars, or kernel defaults."""
    env_timeout = os.environ.get("UYPOCESSOR_LLM_TIMEOUT", "").strip()
    resolved_timeout = timeout if timeout is not None else (int(env_timeout) if env_timeout.isdigit() else DEFAULT_TIMEOUT_SECONDS)
    kind, resolved_model = parse_provider_model(
        provider,
        model,
        default_provider=default_provider,
        default_model=default_model,
    )
    if kind == "none" or not resolved_model:
        return NullProvider()
    if kind == "ollama":
        return OllamaProvider(
            model=resolved_model,
            api_base=api_base,
            timeout=resolved_timeout,
            max_output_tokens=max_output_tokens,
        )
    if kind in ("openai", "openai-compatible"):
        return OpenAICompatibleProvider(model=resolved_model, api_base=api_base, api_key=api_key, timeout=resolved_timeout)
    if kind == "gemini":
        return GeminiProvider(model=resolved_model, api_base=api_base, api_key=api_key, timeout=resolved_timeout)
    if kind == "anthropic":
        return AnthropicProvider(model=resolved_model, api_base=api_base, api_key=api_key, timeout=resolved_timeout)
    raise ValueError(f"Unsupported LLM provider: {kind!r}. Choose from ollama, openai, gemini, anthropic, or none.")
