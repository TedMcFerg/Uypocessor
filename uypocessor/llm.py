"""Minimal, stdlib-only LLM provider abstraction for Uypocessor.

Supports Ollama, OpenAI-compatible APIs, Google Gemini, Anthropic Claude,
and a deterministic NullProvider with zero third-party dependencies.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from http.client import HTTPException
import json
import os
import re
from typing import Any, Sequence
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

DEFAULT_TIMEOUT = 120
DEFAULT_MAX_TOKENS = 1024
MAX_RESPONSE_BYTES = 524_288
DEFAULT_OLLAMA_MODEL = "ornith-1.5:9b"
DEFAULT_OLLAMA_BASE = "http://127.0.0.1:11434"
DEFAULT_OPENAI_BASE = "https://api.openai.com/v1"
DEFAULT_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"

_CODE_FENCE_RE = re.compile(r"^```(?:json|uypocode|uypo)?\s*\r?\n([\s\S]*?)\r?\n```$", re.IGNORECASE)


def strip_code_fence(text: str) -> str:
    cleaned = text.strip()
    m = _CODE_FENCE_RE.match(cleaned)
    return m.group(1).strip() if m else cleaned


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
    for cand in candidates:
        for strict in (True, False):
            try:
                parsed = json.loads(cand, strict=strict)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                last_exc = exc
    raise ValueError(f"LLM did not return a valid JSON object: {last_exc}")


def _post_json(
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json", **(headers or {})}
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
        raise RuntimeError(f"LLM HTTP {exc.code}: {detail or exc.reason}") from exc
    except (OSError, HTTPException, TimeoutError) as exc:
        raise RuntimeError(f"LLM request failed: {exc}") from exc

    if len(data) > MAX_RESPONSE_BYTES:
        raise RuntimeError("LLM response exceeded maximum allowed size.")
    parsed = json.loads(data.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise RuntimeError("LLM endpoint returned a non-object JSON response.")
    return parsed


class LLMProvider(ABC):
    """Minimal chat-to-JSON contract for driving a Uypocessor agent."""

    name: str = "base"
    available: bool = True

    def __init__(
        self,
        *,
        model: str | None = None,
        timeout: int = DEFAULT_TIMEOUT,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> None:
        self.model = model
        self.timeout = max(1, int(timeout))
        self.max_tokens = max(128, int(max_tokens))

    @abstractmethod
    def complete_json(
        self,
        system: str,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        """Send a system prompt and chat history and return one parsed JSON object."""


class NullProvider(LLMProvider):
    name = "none"
    available = False

    def __init__(self) -> None:
        super().__init__(model=None, timeout=1)

    def complete_json(
        self,
        system: str,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        raise RuntimeError("No LLM provider configured (offline mode).")


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(
        self,
        *,
        model: str = DEFAULT_OLLAMA_MODEL,
        api_base: str | None = None,
        timeout: int = DEFAULT_TIMEOUT,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> None:
        super().__init__(model=model, timeout=timeout, max_tokens=max_tokens)
        base = (api_base or os.environ.get("OLLAMA_HOST") or DEFAULT_OLLAMA_BASE).rstrip("/")
        self.url = base if base.endswith("/api/chat") else f"{base}/api/chat"

    def complete_json(
        self,
        system: str,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        chat_msgs = [{"role": "system", "content": system}, *messages]
        env = _post_json(
            self.url,
            {
                "model": self.model,
                "messages": chat_msgs,
                "stream": False,
                "format": "json",
                "options": {"temperature": temperature, "num_predict": self.max_tokens},
            },
            timeout=self.timeout,
        )
        content = (env.get("message") or {}).get("content")
        if not isinstance(content, str):
            raise RuntimeError("Unexpected Ollama response shape.")
        return parse_json_object(content)


class OpenAICompatibleProvider(LLMProvider):
    name = "openai"

    def __init__(
        self,
        *,
        model: str = "gpt-4o-mini",
        api_base: str | None = None,
        api_key: str | None = None,
        timeout: int = DEFAULT_TIMEOUT,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> None:
        super().__init__(model=model, timeout=timeout, max_tokens=max_tokens)
        base = (api_base or os.environ.get("UYPOCESSOR_API_BASE") or DEFAULT_OPENAI_BASE).rstrip("/")
        self.url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        self.api_key = api_key or os.environ.get("UYPOCESSOR_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""

    def complete_json(
        self,
        system: str,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        chat_msgs = [{"role": "system", "content": system}, *messages]
        env = _post_json(
            self.url,
            {
                "model": self.model,
                "messages": chat_msgs,
                "temperature": temperature,
                "max_tokens": self.max_tokens,
                "response_format": {"type": "json_object"},
            },
            headers=headers,
            timeout=self.timeout,
        )
        choices = env.get("choices") or []
        content = (choices[0].get("message") or {}).get("content") if choices else None
        if not isinstance(content, str):
            raise RuntimeError("Unexpected OpenAI-compatible response shape.")
        return parse_json_object(content)


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(
        self,
        *,
        model: str = "gemini-2.5-flash",
        api_base: str | None = None,
        api_key: str | None = None,
        timeout: int = DEFAULT_TIMEOUT,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> None:
        super().__init__(model=model, timeout=timeout, max_tokens=max_tokens)
        self.base = (api_base or DEFAULT_GEMINI_BASE).rstrip("/")
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or ""
        if not self.api_key:
            raise ValueError("Gemini provider requires GEMINI_API_KEY (or --api-key).")

    def complete_json(
        self,
        system: str,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        url = f"{self.base}/models/{quote(str(self.model), safe='')}:generateContent?key={quote(self.api_key, safe='')}"
        contents = [
            {
                "role": "model" if m.get("role") == "assistant" else "user",
                "parts": [{"text": str(m.get("content", ""))}],
            }
            for m in messages
        ]
        env = _post_json(
            url,
            {
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": contents,
                "generationConfig": {
                    "temperature": temperature,
                    "maxOutputTokens": self.max_tokens,
                    "responseMimeType": "application/json",
                },
            },
            timeout=self.timeout,
        )
        candidates = env.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        text = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
        if not text:
            raise RuntimeError("Unexpected Gemini response shape.")
        return parse_json_object(text)


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(
        self,
        *,
        model: str = "claude-3-5-sonnet-latest",
        api_base: str | None = None,
        api_key: str | None = None,
        timeout: int = DEFAULT_TIMEOUT,
        max_tokens: int = DEFAULT_MAX_TOKENS,
    ) -> None:
        super().__init__(model=model, timeout=timeout, max_tokens=max_tokens)
        self.url = api_base or DEFAULT_ANTHROPIC_URL
        self.api_key = api_key or os.environ.get("ANTHROPIC_API_KEY") or ""
        if not self.api_key:
            raise ValueError("Anthropic provider requires ANTHROPIC_API_KEY (or --api-key).")

    def complete_json(
        self,
        system: str,
        messages: Sequence[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> dict[str, Any]:
        env = _post_json(
            self.url,
            {
                "model": self.model,
                "system": system,
                "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
                "max_tokens": self.max_tokens,
                "temperature": temperature,
            },
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": "2023-06-01",
            },
            timeout=self.timeout,
        )
        blocks = env.get("content") or []
        text = "".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        if not text:
            raise RuntimeError("Unexpected Anthropic response shape.")
        return parse_json_object(text)


def create_llm(
    provider: str | None = None,
    model: str | None = None,
    *,
    api_base: str | None = None,
    api_key: str | None = None,
    timeout: int = DEFAULT_TIMEOUT,
    max_tokens: int = DEFAULT_MAX_TOKENS,
) -> LLMProvider:
    """Create an LLMProvider from a name or `'provider:model'` string."""
    raw_provider = (provider or os.environ.get("UYPOCESSOR_PROVIDER") or "none").strip()
    raw_model = model or os.environ.get("UYPOCESSOR_MODEL")

    if ":" in raw_provider and raw_provider.split(":", 1)[0].lower() in {
        "ollama", "openai", "openai-compatible", "gemini", "anthropic", "none", "offline"
    }:
        p_head, p_tail = raw_provider.split(":", 1)
        raw_provider = p_head
        if not raw_model and p_tail:
            raw_model = p_tail

    key = raw_provider.lower()
    if key in ("none", "offline", ""):
        return NullProvider()
    if key == "ollama":
        return OllamaProvider(model=raw_model or DEFAULT_OLLAMA_MODEL, api_base=api_base, timeout=timeout, max_tokens=max_tokens)
    if key in ("openai", "openai-compatible"):
        return OpenAICompatibleProvider(model=raw_model or "gpt-4o-mini", api_base=api_base, api_key=api_key, timeout=timeout, max_tokens=max_tokens)
    if key == "gemini":
        return GeminiProvider(model=raw_model or "gemini-2.5-flash", api_base=api_base, api_key=api_key, timeout=timeout, max_tokens=max_tokens)
    if key == "anthropic":
        return AnthropicProvider(model=raw_model or "claude-3-5-sonnet-latest", api_base=api_base, api_key=api_key, timeout=timeout, max_tokens=max_tokens)
    raise ValueError(f"Unknown LLM provider: {provider!r}")
