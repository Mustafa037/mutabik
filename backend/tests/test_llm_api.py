"""``/api/v1/llm``: bundled samples, cache-first answers without a key, consent for uploads (no network)."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.api import llm_routes
from app.main import app
from app.services.llm_client import LLMClient, LLMConfig, LLMRequest, LLMResponse, QuotaExhausted
from app.services.llm_extract import RECEIPT_SCHEMA, build_prompt
from app.services.ocr_engine import OCRResult
from tests.helpers import make_ocr

OCR_TEXT = "Kopi 20,000\nRoti 8,000\nTotal 28,000"


def _answer(total: int) -> str:
    items = [{"name": "Kopi", "qty": 1, "unit_price": 20000, "line_total": 20000}, {"name": "Roti", "qty": 1, "unit_price": 8000, "line_total": 8000}]
    totals = {"subtotal": None, "discount": None, "service": None, "tax": None, "total": total}
    return json.dumps({"items": items, "totals": totals})


def _jpeg() -> bytes:
    image = np.full((240, 160, 3), 235, dtype=np.uint8)
    cv2.putText(image, "TOTAL 28,000", (5, 120), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (10, 10, 10), 1)
    ok, encoded = cv2.imencode(".jpg", image)
    assert ok
    return encoded.tobytes()


class FakeLLM:
    """Stands in for the regular client: scripted answers (or exceptions), requests recorded."""

    def __init__(self, cache_dir: Path, *answers: Any) -> None:
        self.config = LLMConfig(cache_dir=cache_dir)
        self.answers = list(answers)
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return LLMResponse(answer, request.provider, "fake-model", 50, 10, 100.0, False, "k")


class FakeEngine:
    async def recognize_async(self, image: np.ndarray) -> OCRResult:
        return make_ocr([["Kopi", "20,000"], ["Roti", "8,000"], ["Total", "28,000"]])


@pytest.fixture()
def samples(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """One bundled sample (test-000) with its OCR text and a cached method-C answer."""
    root = tmp_path / "fixture"
    (root / "test").mkdir(parents=True)
    image = _jpeg()
    (root / "test" / "000.jpg").write_bytes(image)
    (root / "test" / "labels.jsonl").write_text(json.dumps({"id": "000", "file": "000.jpg", "gt_parse": {}}) + "\n", encoding="utf-8")
    (root / "ocr" / "test").mkdir(parents=True)
    (root / "ocr" / "test" / "000.json").write_text(json.dumps({"text": OCR_TEXT}), encoding="utf-8")
    cache = root / "llm_cache"
    request = LLMRequest(prompt=build_prompt("C"), image=image, schema=RECEIPT_SCHEMA)
    key = LLMClient(LLMConfig(cache_dir=cache)).cache_key(request)
    cache.mkdir()
    record = {"text": _answer(28000), "provider": "gemini", "model": "gemini-x", "prompt_tokens": 900, "output_tokens": 120, "latency_ms": 2500.0}
    (cache / f"{key}.json").write_text(json.dumps(record), encoding="utf-8")
    monkeypatch.setenv("LLM_SAMPLES_DIR", str(root))
    return root


@pytest.fixture()
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


def _use(monkeypatch: pytest.MonkeyPatch, regular: Any) -> Any:
    monkeypatch.setattr(llm_routes, "_regular", regular)
    return regular


def test_samples_and_their_images(client: TestClient, samples: Path) -> None:
    assert client.get("/api/v1/llm/samples").json() == [{"id": "test-000", "split": "test", "cord_id": "000"}]
    image = client.get("/api/v1/llm/samples/test-000/image")
    assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg"
    for bad in ("test-999", "test-..%2F..%2Fx", "train-000"):
        assert client.get(f"/api/v1/llm/samples/{bad}/image").status_code == 404


def test_bundled_answer_needs_no_key(client: TestClient, samples: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    regular = _use(monkeypatch, FakeLLM(tmp_path / "cache"))
    body = client.post("/api/v1/llm/extract", data={"method": "C", "sample_id": "test-000"}).json()
    assert body["source"] == "sample" and body["suspicious"] is False and body["cached_calls"] == 1
    assert body["receipt"]["totals"]["total"] == 28000 and body["model"] == "gemini-x"
    assert body["ocr_text"] is None and regular.requests == []


def test_uncached_sample_without_key_says_so(client: TestClient, samples: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _use(monkeypatch, LLMClient(LLMConfig(cache_dir=tmp_path / "empty")))  # no key
    response = client.post("/api/v1/llm/extract", data={"method": "B", "sample_id": "test-000"})
    assert response.status_code == 503 and "GEMINI_API_KEY" in response.json()["detail"]


def test_broken_rule_is_retried_then_flagged(client: TestClient, samples: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    regular = _use(monkeypatch, FakeLLM(tmp_path / "cache", _answer(29000), _answer(30000)))
    body = client.post("/api/v1/llm/extract", data={"method": "B", "sample_id": "test-000"}).json()
    assert body["suspicious"] is True and body["attempts"] == 2
    assert [v["kind"] for v in body["violations"]] == ["total_mismatch"] and body["violations"][0]["item_index"] is None
    assert body["ocr_text"] == OCR_TEXT and OCR_TEXT in regular.requests[0].prompt


def test_upload_needs_consent(client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    regular = _use(monkeypatch, FakeLLM(tmp_path / "cache", _answer(28000)))
    monkeypatch.setattr(llm_routes, "get_ocr_engine", lambda *_: FakeEngine())
    files = {"file": ("receipt.png", cv2.imencode(".png", np.full((200, 120, 3), 230, np.uint8))[1].tobytes(), "image/png")}
    refused = client.post("/api/v1/llm/extract", data={"method": "D"}, files=files)
    assert refused.status_code == 400 and "onay" in refused.json()["detail"] and regular.requests == []
    body = client.post("/api/v1/llm/extract", data={"method": "D", "consent": "true"}, files=files).json()
    assert body["source"] == "upload" and body["suspicious"] is False
    sent = regular.requests[0]
    assert sent.image is not None and sent.image[:2] == b"\xff\xd8"  # re-encoded as JPEG (no EXIF)
    assert "Total  28,000" in sent.prompt  # OCR cells of a row are joined by two spaces


def test_input_errors(client: TestClient, samples: Path) -> None:
    assert client.post("/api/v1/llm/extract", data={"method": "C"}).status_code == 400
    both = client.post(
        "/api/v1/llm/extract", data={"method": "C", "sample_id": "test-000", "consent": "true"}, files={"file": ("a.jpg", _jpeg(), "image/jpeg")}
    )
    assert both.status_code == 400
    assert client.post("/api/v1/llm/extract", data={"method": "X", "sample_id": "test-000"}).status_code == 422
    assert client.post("/api/v1/llm/extract", data={"method": "C", "sample_id": "test-404"}).status_code == 404
    not_image = client.post("/api/v1/llm/extract", data={"method": "C", "consent": "true"}, files={"file": ("a.txt", b"hello", "text/plain")})
    assert not_image.status_code == 422


def test_daily_quota_is_429(client: TestClient, samples: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _use(monkeypatch, FakeLLM(tmp_path / "cache", QuotaExhausted("daily")))
    response = client.post("/api/v1/llm/extract", data={"method": "D", "sample_id": "test-000"})
    assert response.status_code == 429 and "kota" in response.json()["detail"]
