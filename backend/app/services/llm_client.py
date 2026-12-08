"""One client for every LLM call: Gemini (text + image) and Groq (text only), cached on disk.

Only free tiers are used. What keeps evaluation cheap and repeatable:

* **Disk cache** - one JSON file per call in ``LLM_CACHE_DIR`` (default ``backend/data/llm_cache``),
  keyed by ``sha256(provider, model, prompt, image, schema, temperature)``. A cached call never
  reaches the API, so re-running an evaluation costs nothing and gives the same answers.
* **Rate limit** - at most ``LLM_RPM`` requests per minute per provider (requests are spaced out).
* **Back-off** - 429 / 5xx / network errors are retried with exponential back-off, honouring the
  server's ``retryDelay`` / ``Retry-After``. A *daily* quota error raises :class:`QuotaExhausted`
  at once, so evaluation scripts can stop cleanly and resume after the quota resets.
* **Offline** - ``LLM_OFFLINE=1`` answers from the cache only (CI, demos without a key).

API keys come from the environment (``GEMINI_API_KEY``, ``GROQ_API_KEY``; :func:`load_env` reads
the repo-root ``.env``). They are sent only in request headers and are never logged or cached.

Usage (from ``backend/``) to see which models a key can use::

    python -m app.services.llm_client models
"""

import base64
import hashlib
import json
import logging
import math
import os
import random
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Final, Optional

__all__ = [
    "LLMError",
    "QuotaExhausted",
    "CacheMiss",
    "LLMConfig",
    "LLMRequest",
    "LLMResponse",
    "LLMClient",
    "load_env",
    "urllib_transport",
]

logger = logging.getLogger(__name__)

BACKEND_DIR: Final[Path] = Path(__file__).resolve().parents[2]
DEFAULT_CACHE_DIR: Final[Path] = BACKEND_DIR / "data" / "llm_cache"
ENV_FILE: Final[Path] = BACKEND_DIR.parent / ".env"
GEMINI_BASE: Final[str] = "https://generativelanguage.googleapis.com/v1beta"
GROQ_BASE: Final[str] = "https://api.groq.com/openai/v1"
USER_AGENT: Final[str] = "llm-client/1.0"
PROVIDERS: Final[tuple[str, ...]] = ("gemini", "groq")
KEY_ENV: Final[dict[str, str]] = {"gemini": "GEMINI_API_KEY", "groq": "GROQ_API_KEY"}
RETRYABLE: Final[frozenset[int]] = frozenset({429, 500, 502, 503, 504})
#: First back-off step; doubles per retry. Generous on purpose: on the free tier a failed
#: (e.g. 503 "high demand") request still counts against the daily quota.
BACKOFF_BASE_S: Final[float] = 5.0
MAX_DELAY_S: Final[float] = 120.0
_DAILY_RE: Final[re.Pattern[str]] = re.compile(r"PerDay|per\s+day|\bRPD\b|\bTPD\b", re.IGNORECASE)
_RETRY_DELAY_RE: Final[re.Pattern[str]] = re.compile(r'"retryDelay"\s*:\s*"([\d.]+)s"')

#: ``(url, headers, body, timeout_s) -> (status, lower-case headers, body)``; ``body=None`` means GET.
Transport = Callable[[str, dict[str, str], Optional[bytes], float], tuple[int, dict[str, str], bytes]]


class LLMError(Exception):
    """An LLM call failed (bad request, invalid key, retries used up, unreadable answer)."""


class QuotaExhausted(LLMError):
    """The provider's daily quota is used up; try again after it resets."""


class CacheMiss(LLMError):
    """Offline mode and the call is not in the cache."""


def load_env(path: Path = ENV_FILE) -> bool:
    """Read ``KEY=VALUE`` lines of ``path`` into ``os.environ`` (variables already set win).

    Blank values are skipped, so an empty ``GEMINI_API_KEY=`` line does not hide a real one.

    Returns:
        ``True`` when the file exists.
    """
    if not path.is_file():
        return False
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = (part.strip() for part in line.split("=", 1))
        value = value.strip("'\"")
        if name and value and not os.environ.get(name):
            os.environ[name] = value
    return True


def urllib_transport(
    url: str, headers: dict[str, str], body: Optional[bytes], timeout: float
) -> tuple[int, dict[str, str], bytes]:
    """Default transport: stdlib ``urllib`` (no extra dependency). HTTP errors are returned, not raised."""
    request = urllib.request.Request(url, data=body, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, {k.lower(): v for k, v in response.headers.items()}, response.read()
    except urllib.error.HTTPError as exc:
        headers_out = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return exc.code, headers_out, exc.read()


def _env_int(name: str, default: int, minimum: int) -> int:
    """Integer environment variable with a lower bound (invalid -> default)."""
    try:
        return max(minimum, int(os.environ.get(name, default)))
    except ValueError:
        logger.warning("%s is not an integer; using %s", name, default)
        return default


@dataclass(frozen=True)
class LLMConfig:
    """Settings, normally from the environment (:meth:`from_env`). Keys are hidden from ``repr``."""

    gemini_api_key: Optional[str] = field(default=None, repr=False)
    groq_api_key: Optional[str] = field(default=None, repr=False)
    gemini_model: str = "gemini-3.1-flash-lite"  # 3.5-flash allows only 20 free requests a day
    groq_model: str = "llama-3.3-70b-versatile"
    rpm: int = 10
    cache_dir: Path = DEFAULT_CACHE_DIR
    offline: bool = False
    timeout_s: float = 120.0
    max_retries: int = 3
    max_output_tokens: int = 2048  # stops runaway repetition loops (e.g. Gemma 4) before socket timeout

    @classmethod
    def from_env(cls) -> "LLMConfig":
        """Build the config from ``GEMINI_*``, ``GROQ_*`` and ``LLM_*`` variables."""
        return cls(
            gemini_api_key=os.environ.get("GEMINI_API_KEY") or None,
            groq_api_key=os.environ.get("GROQ_API_KEY") or None,
            gemini_model=os.environ.get("GEMINI_MODEL") or cls.gemini_model,
            groq_model=os.environ.get("GROQ_MODEL") or cls.groq_model,
            rpm=_env_int("LLM_RPM", cls.rpm, 1),
            cache_dir=Path(os.environ.get("LLM_CACHE_DIR") or DEFAULT_CACHE_DIR),
            offline=os.environ.get("LLM_OFFLINE", "0").strip().lower() in ("1", "true", "yes"),
            max_retries=_env_int("LLM_MAX_RETRIES", cls.max_retries, 0),
            max_output_tokens=_env_int("LLM_MAX_OUTPUT_TOKENS", cls.max_output_tokens, 1),
        )

    def model_for(self, provider: str) -> str:
        """Default model of ``provider``."""
        return self.gemini_model if provider == "gemini" else self.groq_model

    def key_for(self, provider: str) -> Optional[str]:
        """API key of ``provider`` (``None`` when not configured)."""
        return self.gemini_api_key if provider == "gemini" else self.groq_api_key


@dataclass(frozen=True)
class LLMRequest:
    """One prompt (optionally with an image) and the JSON schema the answer must follow."""

    prompt: str
    provider: str = "gemini"
    model: Optional[str] = None  # None = the provider's default from the config
    image: Optional[bytes] = field(default=None, repr=False)
    image_mime: str = "image/jpeg"
    schema: Optional[dict[str, Any]] = None
    temperature: float = 0.0


@dataclass(frozen=True)
class LLMResponse:
    """Answer text plus what it cost. A cached answer keeps the latency of the original call."""

    text: str
    provider: str
    model: str
    prompt_tokens: int
    output_tokens: int
    latency_ms: float
    cached: bool
    key: str


def _error_message(body: bytes) -> str:
    """Short error text from a provider's JSON error body."""
    text = body.decode("utf-8", "replace")
    try:
        payload = json.loads(text)
        error = payload.get("error", payload) if isinstance(payload, dict) else payload
        message = error.get("message", text) if isinstance(error, dict) else str(error)
    except ValueError:
        message = text
    return " ".join(str(message).split())[:300]


def _retry_delay(headers: dict[str, str], body: bytes) -> Optional[float]:
    """Seconds the server asks us to wait (``Retry-After`` header or Gemini's ``retryDelay``)."""
    value = headers.get("retry-after")
    if value:
        try:
            return float(value)
        except ValueError:
            pass
    match = _RETRY_DELAY_RE.search(body.decode("utf-8", "replace"))
    return float(match.group(1)) + 1.0 if match else None


class LLMClient:
    """Cached, rate-limited access to Gemini and Groq (see the module docstring).

    Args:
        config: Settings; :meth:`LLMConfig.from_env` when omitted.
        transport: HTTP function (tests pass a fake one).
        sleep: Sleep function (tests pass a recorder).
        clock: Monotonic clock in seconds.
    """

    def __init__(
        self,
        config: Optional[LLMConfig] = None,
        *,
        transport: Transport = urllib_transport,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or LLMConfig.from_env()
        self._transport = transport
        self._sleep = sleep
        self._clock = clock
        self._lock = threading.Lock()
        self._next_slot: dict[str, float] = {}
        #: Requests actually sent to a provider (retries included); cache hits do not count.
        self.api_calls = 0

    # -- public -------------------------------------------------------------------------
    def cache_key(self, request: LLMRequest) -> str:
        """Hash of everything that determines the answer (never the API key)."""
        payload = {
            "provider": request.provider,
            "model": request.model or self.config.model_for(request.provider),
            "prompt": request.prompt,
            "image_sha256": hashlib.sha256(request.image).hexdigest() if request.image is not None else None,
            "image_mime": request.image_mime if request.image is not None else None,
            "schema": request.schema,
            "temperature": request.temperature,
        }
        return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Answer ``request`` from the cache, or call the provider and cache the answer.

        Raises:
            ValueError: Unknown provider, or an image sent to the text-only Groq.
            CacheMiss: Offline mode and the call is not cached.
            QuotaExhausted: The daily quota is used up.
            LLMError: Missing key, bad request, retries used up or an unreadable reply.
        """
        if request.provider not in PROVIDERS:
            raise ValueError(f"Unknown provider {request.provider!r}; use one of {PROVIDERS}.")
        if request.provider == "groq" and request.image is not None:
            raise ValueError("Groq models used here are text-only; send images to Gemini.")
        model = request.model or self.config.model_for(request.provider)
        key = self.cache_key(request)
        cached = self._read_cache(key)
        if cached is not None:
            return cached
        if self.config.offline:
            raise CacheMiss(f"LLM_OFFLINE=1 and no cached answer for this {request.provider} call.")
        api_key = self.config.key_for(request.provider)
        if not api_key:
            raise LLMError(f"{KEY_ENV[request.provider]} is not set; add it to the .env file in the repo root.")

        url, headers, body = self._build(request, model, api_key, self.config.max_output_tokens)
        data, latency_ms = self._send(request.provider, url, headers, body)
        text, prompt_tokens, output_tokens = self._parse(request.provider, data)
        response = LLMResponse(text, request.provider, model, prompt_tokens, output_tokens, round(latency_ms, 1), False, key)
        self._write_cache(request, response)
        return response

    def list_models(self, provider: str) -> list[str]:
        """Model ids ``provider`` offers to the configured key (Gemini: only ``generateContent`` ones).

        Raises:
            LLMError: Missing key or a failed request.
        """
        api_key = self.config.key_for(provider)
        if not api_key:
            raise LLMError(f"{KEY_ENV.get(provider, provider)} is not set.")
        if provider == "gemini":
            url, headers = f"{GEMINI_BASE}/models?pageSize=1000", {"x-goog-api-key": api_key}
        else:
            url, headers = f"{GROQ_BASE}/models", {"Authorization": f"Bearer {api_key}"}
        status, _, data = self._transport(url, {**headers, "User-Agent": USER_AGENT}, None, self.config.timeout_s)
        if status != 200:
            raise LLMError(f"{provider} HTTP {status}: {_error_message(data)}")
        payload = json.loads(data)
        if provider == "gemini":
            return sorted(
                model["name"].removeprefix("models/")
                for model in payload.get("models", [])
                if "generateContent" in model.get("supportedGenerationMethods", [])
            )
        return sorted(model["id"] for model in payload.get("data", []))

    # -- request / response formats --------------------------------------------------------
    @staticmethod
    def _build(
        request: LLMRequest, model: str, api_key: str, max_output_tokens: int = 2048
    ) -> tuple[str, dict[str, str], bytes]:
        """URL, headers and JSON body for ``request``."""
        if request.provider == "gemini":
            parts: list[dict[str, Any]] = []
            if request.image is not None:  # Google recommends the image before the text
                parts.append(
                    {"inline_data": {"mime_type": request.image_mime, "data": base64.b64encode(request.image).decode("ascii")}}
                )
            parts.append({"text": request.prompt})
            generation: dict[str, Any] = {"temperature": request.temperature, "maxOutputTokens": max_output_tokens}
            if request.schema is not None:
                generation["responseMimeType"] = "application/json"
                generation["responseSchema"] = request.schema
            body: dict[str, Any] = {"contents": [{"role": "user", "parts": parts}], "generationConfig": generation}
            url = f"{GEMINI_BASE}/models/{urllib.parse.quote(model, safe='-._')}:generateContent"
            headers = {"x-goog-api-key": api_key}
        else:
            body = {
                "model": model,
                "temperature": request.temperature,
                "max_tokens": max_output_tokens,
                "messages": [{"role": "user", "content": request.prompt}],
            }
            if request.schema is not None:
                body["response_format"] = {"type": "json_object"}
            url = f"{GROQ_BASE}/chat/completions"
            headers = {"Authorization": f"Bearer {api_key}"}
        headers.update({"Content-Type": "application/json", "User-Agent": USER_AGENT})
        return url, headers, json.dumps(body).encode("utf-8")

    @staticmethod
    def _parse(provider: str, data: bytes) -> tuple[str, int, int]:
        """``(text, prompt_tokens, output_tokens)`` from a successful reply.

        Raises:
            LLMError: When the reply has no usable answer.
        """
        try:
            payload = json.loads(data)
            if provider == "gemini":
                candidates = payload.get("candidates") or []
                if not candidates:
                    raise LLMError(f"Gemini returned no answer (promptFeedback: {payload.get('promptFeedback')}).")
                parts = (candidates[0].get("content") or {}).get("parts") or []
                text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
                usage = payload.get("usageMetadata") or {}
                output = int(usage.get("candidatesTokenCount", 0)) + int(usage.get("thoughtsTokenCount", 0))
                return text, int(usage.get("promptTokenCount", 0)), output
            choice = (payload.get("choices") or [{}])[0]
            usage = payload.get("usage") or {}
            text = (choice.get("message") or {}).get("content") or ""
            return text, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
        except (ValueError, TypeError, AttributeError) as exc:
            raise LLMError(f"Unreadable {provider} reply: {exc}") from exc

    # -- sending ---------------------------------------------------------------------------
    def _wait_turn(self, provider: str) -> None:
        """Space requests to at most ``rpm`` per minute per provider."""
        interval = 60.0 / self.config.rpm
        with self._lock:
            now = self._clock()
            slot = max(now, self._next_slot.get(provider, -math.inf))
            self._next_slot[provider] = slot + interval
        if slot > now:
            self._sleep(slot - now)

    def _send(self, provider: str, url: str, headers: dict[str, str], body: bytes) -> tuple[bytes, float]:
        """POST with rate limiting and back-off; returns ``(reply body, latency in ms)``."""
        for attempt in range(self.config.max_retries + 1):
            self._wait_turn(provider)
            started = self._clock()
            try:
                status, reply_headers, data = self._transport(url, headers, body, self.config.timeout_s)
                problem = f"HTTP {status}: {_error_message(data)}" if status != 200 else ""
            except OSError as exc:  # network error / timeout: worth another try
                status, reply_headers, data, problem = 0, {}, b"", f"network error: {exc}"
            latency_ms = (self._clock() - started) * 1000
            self.api_calls += 1
            if status == 200:
                return data, latency_ms
            if status == 429 and _DAILY_RE.search(data.decode("utf-8", "replace")):
                raise QuotaExhausted(f"{provider} daily quota is used up ({problem}). Try again after it resets.")
            if status and status not in RETRYABLE:
                raise LLMError(f"{provider} {problem}")
            if attempt == self.config.max_retries:
                break
            delay = _retry_delay(reply_headers, data) or BACKOFF_BASE_S * 2**attempt + random.uniform(0, 1)
            delay = min(delay, MAX_DELAY_S)
            logger.warning("%s %s; retrying in %.0f s (%d/%d)", provider, problem, delay, attempt + 1, self.config.max_retries)
            self._sleep(delay)
        raise LLMError(f"{provider} failed after {self.config.max_retries + 1} attempts: {problem}")

    # -- cache -------------------------------------------------------------------------------
    def _cache_path(self, key: str) -> Path:
        return self.config.cache_dir / f"{key}.json"

    def _read_cache(self, key: str) -> Optional[LLMResponse]:
        """Cached response for ``key`` (``None`` when absent or unreadable)."""
        path = self._cache_path(key)
        if not path.is_file():
            return None
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            return LLMResponse(
                text=record["text"],
                provider=record["provider"],
                model=record["model"],
                prompt_tokens=int(record["prompt_tokens"]),
                output_tokens=int(record["output_tokens"]),
                latency_ms=float(record["latency_ms"]),
                cached=True,
                key=key,
            )
        except (OSError, ValueError, KeyError) as exc:
            logger.warning("Ignoring unreadable cache file %s: %s", path.name, exc)
            return None

    def _write_cache(self, request: LLMRequest, response: LLMResponse) -> None:
        """Store ``response`` atomically (the prompt is kept for auditing, the image only as a hash)."""
        record = {
            "key": response.key,
            "provider": response.provider,
            "model": response.model,
            "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "latency_ms": response.latency_ms,
            "prompt_tokens": response.prompt_tokens,
            "output_tokens": response.output_tokens,
            "image_sha256": hashlib.sha256(request.image).hexdigest() if request.image is not None else None,
            "prompt": request.prompt,
            "text": response.text,
        }
        path = self._cache_path(response.key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
            temporary.replace(path)
        except OSError as exc:  # a failed cache write must not lose a paid-for answer
            logger.warning("Could not write LLM cache file %s: %s", path.name, exc)


def main() -> None:
    """``python -m app.services.llm_client models``: list the models the configured keys can use."""
    if len(sys.argv) != 2 or sys.argv[1] != "models":
        print("usage: python -m app.services.llm_client models")
        raise SystemExit(2)
    load_env()
    client = LLMClient()
    for provider in PROVIDERS:
        try:
            models = client.list_models(provider)
            print(f"{provider} (default {client.config.model_for(provider)}): {', '.join(models)}")
        except LLMError as exc:
            print(f"{provider}: {exc}")


if __name__ == "__main__":
    main()
