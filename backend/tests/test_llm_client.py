"""LLM client: disk cache, rate limit, back-off, quota handling and request format (no network)."""

import json
import os
from pathlib import Path
from typing import Optional

import pytest

from app.services.llm_client import (
    CacheMiss,
    LLMClient,
    LLMConfig,
    LLMError,
    LLMRequest,
    QuotaExhausted,
    load_env,
)

SECRET = "test-key-not-real"


def _gemini_reply(text: str = '{"items": [], "totals": {}}') -> bytes:
    return json.dumps(
        {
            "candidates": [{"content": {"parts": [{"text": text}]}}],
            "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 30, "thoughtsTokenCount": 5},
        }
    ).encode()


class FakeTransport:
    """Scripted HTTP replies; records every request."""

    def __init__(self, replies: list[tuple[int, dict[str, str], bytes]]) -> None:
        self.replies = list(replies)
        self.requests: list[tuple[str, dict[str, str], Optional[bytes]]] = []

    def __call__(self, url: str, headers: dict[str, str], body: Optional[bytes], timeout: float) -> tuple[int, dict[str, str], bytes]:
        self.requests.append((url, headers, body))
        return self.replies.pop(0)


class FakeClock:
    """Manual clock; ``sleep`` advances it and is recorded."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _client(tmp_path: Path, replies: list, **config: object) -> tuple[LLMClient, FakeTransport, FakeClock]:
    transport, clock = FakeTransport(replies), FakeClock()
    settings = {"gemini_api_key": SECRET, "groq_api_key": SECRET, "cache_dir": tmp_path, "rpm": 600, **config}
    client = LLMClient(LLMConfig(**settings), transport=transport, sleep=clock.sleep, clock=clock)
    return client, transport, clock


def test_cache_hit_does_not_call_the_api(tmp_path: Path) -> None:
    client, transport, _ = _client(tmp_path, [(200, {}, _gemini_reply())])
    request = LLMRequest(prompt="read this", image=b"\xff\xd8image")
    first = client.generate(request)
    second = client.generate(request)
    assert (first.cached, second.cached) == (False, True)
    assert second.text == first.text
    assert (second.prompt_tokens, second.output_tokens) == (120, 35)
    assert client.api_calls == 1 and len(transport.requests) == 1

    fresh, fresh_transport, _ = _client(tmp_path, [])  # a re-run (new process) uses the same files
    assert fresh.generate(request).cached
    assert fresh.api_calls == 0 and not fresh_transport.requests


def test_cache_key_depends_on_prompt_image_and_model(tmp_path: Path) -> None:
    client, _, _ = _client(tmp_path, [])
    base = LLMRequest(prompt="a", image=b"1")
    keys = {
        client.cache_key(base),
        client.cache_key(LLMRequest(prompt="b", image=b"1")),
        client.cache_key(LLMRequest(prompt="a", image=b"2")),
        client.cache_key(LLMRequest(prompt="a", image=b"1", model="other-model")),
    }
    assert len(keys) == 4
    assert client.cache_key(base) == client.cache_key(LLMRequest(prompt="a", image=b"1"))


def test_cache_file_never_contains_the_key(tmp_path: Path) -> None:
    client, _, _ = _client(tmp_path, [(200, {}, _gemini_reply())])
    client.generate(LLMRequest(prompt="x"))
    (cache_file,) = tmp_path.glob("*.json")
    assert SECRET not in cache_file.read_text(encoding="utf-8")
    assert SECRET not in repr(client.config)


def test_offline_mode_only_reads_the_cache(tmp_path: Path) -> None:
    client, transport, _ = _client(tmp_path, [], offline=True)
    with pytest.raises(CacheMiss):
        client.generate(LLMRequest(prompt="never cached"))
    assert not transport.requests


def test_missing_key(tmp_path: Path) -> None:
    client, transport, _ = _client(tmp_path, [], gemini_api_key=None)
    with pytest.raises(LLMError, match="GEMINI_API_KEY"):
        client.generate(LLMRequest(prompt="x"))
    assert not transport.requests


def test_rate_limit_backoff_honours_retry_delay(tmp_path: Path) -> None:
    busy = json.dumps({"error": {"code": 429, "message": "slow down", "details": [{"retryDelay": "7s"}]}}).encode()
    client, transport, clock = _client(tmp_path, [(429, {}, busy), (503, {}, b"{}"), (200, {}, _gemini_reply())])
    response = client.generate(LLMRequest(prompt="x"))
    assert response.text
    assert len(transport.requests) == 3 and client.api_calls == 3
    assert 8.0 in clock.sleeps  # retryDelay 7 s + 1 s margin
    assert any(10.0 <= s < 11.0 for s in clock.sleeps)  # second attempt: 5 s x 2^1 + jitter for the 503


def test_daily_quota_stops_at_once(tmp_path: Path) -> None:
    body = json.dumps(
        {"error": {"code": 429, "message": "quota", "details": [{"violations": [{"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}]}}
    ).encode()
    client, transport, _ = _client(tmp_path, [(429, {}, body)])
    with pytest.raises(QuotaExhausted):
        client.generate(LLMRequest(prompt="x"))
    assert len(transport.requests) == 1


def test_bad_request_is_not_retried(tmp_path: Path) -> None:
    body = json.dumps({"error": {"code": 400, "message": "Invalid JSON payload"}}).encode()
    client, transport, _ = _client(tmp_path, [(400, {}, body)])
    with pytest.raises(LLMError, match="Invalid JSON payload"):
        client.generate(LLMRequest(prompt="x"))
    assert len(transport.requests) == 1


def test_retries_are_limited(tmp_path: Path) -> None:
    client, transport, _ = _client(tmp_path, [(503, {}, b"{}")] * 3, max_retries=2)
    with pytest.raises(LLMError, match="after 3 attempts"):
        client.generate(LLMRequest(prompt="x"))
    assert len(transport.requests) == 3


def test_requests_are_spaced_by_rpm(tmp_path: Path) -> None:
    client, _, clock = _client(tmp_path, [(200, {}, _gemini_reply())] * 2, rpm=30)
    client.generate(LLMRequest(prompt="one"))
    client.generate(LLMRequest(prompt="two"))
    assert clock.sleeps == [pytest.approx(2.0)]  # 60 s / 30 requests


def test_gemini_request_format(tmp_path: Path) -> None:
    client, transport, _ = _client(tmp_path, [(200, {}, _gemini_reply())], gemini_model="gemini-test")
    schema = {"type": "OBJECT", "properties": {}}
    client.generate(LLMRequest(prompt="read", image=b"\xff\xd8", schema=schema))
    url, headers, body = transport.requests[0]
    assert url.endswith("/models/gemini-test:generateContent")
    assert SECRET not in url and headers["x-goog-api-key"] == SECRET
    payload = json.loads(body)
    parts = payload["contents"][0]["parts"]
    assert parts[0]["inline_data"]["mime_type"] == "image/jpeg" and parts[1]["text"] == "read"
    assert payload["generationConfig"]["responseSchema"] == schema
    assert payload["generationConfig"]["responseMimeType"] == "application/json"
    assert payload["generationConfig"]["maxOutputTokens"] == 2048


def test_groq_is_text_only_and_reads_usage(tmp_path: Path) -> None:
    reply = json.dumps(
        {"choices": [{"message": {"content": '{"items": []}'}}], "usage": {"prompt_tokens": 50, "completion_tokens": 9}}
    ).encode()
    client, transport, _ = _client(tmp_path, [(200, {}, reply)], max_output_tokens=1024)
    with pytest.raises(ValueError):
        client.generate(LLMRequest(prompt="x", provider="groq", image=b"1"))
    response = client.generate(LLMRequest(prompt="return JSON", provider="groq", schema={"type": "OBJECT"}))
    assert (response.text, response.prompt_tokens, response.output_tokens) == ('{"items": []}', 50, 9)
    url, headers, body = transport.requests[0]
    assert url.endswith("/chat/completions") and headers["Authorization"] == f"Bearer {SECRET}"
    assert json.loads(body)["response_format"] == {"type": "json_object"}
    assert json.loads(body)["max_tokens"] == 1024


def test_gemini_without_candidates_is_an_error(tmp_path: Path) -> None:
    reply = json.dumps({"promptFeedback": {"blockReason": "OTHER"}}).encode()
    client, _, _ = _client(tmp_path, [(200, {}, reply)])
    with pytest.raises(LLMError, match="no answer"):
        client.generate(LLMRequest(prompt="x"))


def test_load_env_keeps_existing_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = tmp_path / ".env"
    env.write_text('# comment\nLLM_TEST_A="from-file"\nLLM_TEST_B=from-file\nLLM_TEST_EMPTY=\n', encoding="utf-8")
    monkeypatch.delenv("LLM_TEST_A", raising=False)
    monkeypatch.setenv("LLM_TEST_B", "from-shell")
    monkeypatch.delenv("LLM_TEST_EMPTY", raising=False)
    assert load_env(env)
    assert os.environ["LLM_TEST_A"] == "from-file"
    assert os.environ["LLM_TEST_B"] == "from-shell"
    assert "LLM_TEST_EMPTY" not in os.environ
    monkeypatch.delenv("LLM_TEST_A")
    assert not load_env(tmp_path / "missing.env")
