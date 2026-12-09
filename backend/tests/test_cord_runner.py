"""CORD benchmark runner, OCR cache migration and results table (no OCR engine, no network)."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from app.services.llm_client import CacheMiss, LLMError, LLMRequest, LLMResponse
from eval.cord import __main__ as runner
from eval.cord import ocr as cord_ocr
from eval.cord import table
from eval.cord.loader import CordSample, load_split

GOLD = {
    "menu": [{"nm": "Kopi", "cnt": "1", "price": "20,000"}, {"nm": "Roti", "cnt": "1", "price": "8,000"}],
    "total": {"total_price": "28,000"},
}
ANSWER = json.dumps(
    {
        "items": [
            {"name": "Kopi", "qty": 1, "unit_price": 20000, "line_total": 20000},
            {"name": "Roti", "qty": 1, "unit_price": 8000, "line_total": 8000},
        ],
        "totals": {"subtotal": None, "discount": None, "service": None, "tax": None, "total": 28000},
    }
)


class FakeClient:
    """Scripted LLM: each answer is a reply text or an exception to raise."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return LLMResponse(answer, request.provider, request.model or "fake-model", 300, 80, 500.0, False, "k")


def _samples(root: Path, count: int = 1) -> list[CordSample]:
    folder = root / "validation"
    folder.mkdir(parents=True)
    lines = []
    for index in range(count):
        rid = f"{index:03d}"
        (folder / f"{rid}.jpg").write_bytes(b"\xff\xd8jpeg")
        lines.append(json.dumps({"id": rid, "file": f"{rid}.jpg", "gt_parse": GOLD}))
    (folder / "labels.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return load_split("validation", root=root)


def _write_ocr(root: Path, sample: CordSample, **pipeline: Any) -> None:
    parsed = {"subtotal_amount": None, "tax_amount": None, "total_amount": None, **pipeline}
    record = {
        "id": sample.id,
        "text": "Kopi 20,000\nRoti 8,000\nTotal 28,000",
        "mean_confidence": 0.95,
        "seconds": 3.0,
        "pipeline": {"text": "", "mean_confidence": 0.9, "rotation": None, "parsed": parsed, "seconds": 4.5},
    }
    path = cord_ocr.ocr_path(sample, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")


def test_method_a_scores_the_pipeline_amounts(tmp_path: Path) -> None:
    sample = _samples(tmp_path)[0]
    _write_ocr(tmp_path, sample, subtotal_amount="28000.00", total_amount="28000.00")
    record = runner.run_one("A", sample, FakeClient(), tmp_path)
    assert record["suspicious"] is False and record["calls"] == 0 and record["seconds"] == 4.5
    assert record["gold_consistent"] is True
    assert record["score"]["items"] is None and record["score"]["wrong"] == []
    assert record["score"]["fields"]["total"] == [1, 0, 0]


def test_method_a_without_a_total_is_suspicious(tmp_path: Path) -> None:
    sample = _samples(tmp_path)[0]
    _write_ocr(tmp_path, sample)
    record = runner.run_one("A", sample, FakeClient(), tmp_path)
    assert record["suspicious"] is True and "total" in record["score"]["wrong"]
    assert any(v["kind"] == "missing_total" for v in record["violations"])


def test_method_b_sends_the_raw_ocr_text(tmp_path: Path) -> None:
    sample = _samples(tmp_path)[0]
    _write_ocr(tmp_path, sample)
    client = FakeClient(ANSWER)
    record = runner.run_one("B", sample, client, tmp_path)
    assert "Roti 8,000" in client.requests[0].prompt and client.requests[0].image is None
    assert record["suspicious"] is False and record["score"]["items"] == [2, 2, 2]
    assert record["seconds"] == pytest.approx(3.5)  # OCR 3.0 s + LLM 0.5 s
    assert record["calls"] == 1 and record["prompt_tokens"] == 300


def test_method_c_sends_only_the_image(tmp_path: Path) -> None:
    sample = _samples(tmp_path)[0]
    client = FakeClient(ANSWER)
    record = runner.run_one("C", sample, client, tmp_path)  # no OCR cache needed
    assert client.requests[0].image == b"\xff\xd8jpeg" and "<<<" not in client.requests[0].prompt
    assert record["seconds"] == pytest.approx(0.5)


def test_open_model_row_uses_the_default_open_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OPEN_MODEL", raising=False)
    sample = _samples(tmp_path)[0]
    _write_ocr(tmp_path, sample)
    client = FakeClient(ANSWER)
    runner.run_one("B-open", sample, client, tmp_path)
    assert client.requests[0].model == runner.DEFAULT_OPEN_MODEL


def test_text_methods_skip_receipts_without_ocr(tmp_path: Path) -> None:
    sample = _samples(tmp_path)[0]
    client = FakeClient()
    assert "skipped" in runner.run_one("B", sample, client, tmp_path)
    assert "skipped" in runner.run_one("A", sample, client, tmp_path)
    assert client.requests == []


def test_cache_miss_stops_the_run_and_keeps_finished_receipts(tmp_path: Path) -> None:
    samples = _samples(tmp_path, 3)
    client = FakeClient(ANSWER, CacheMiss("offline"))
    records, stopped = runner.run_method("C", samples, client, tmp_path)
    assert [r["id"] for r in records] == ["000"] and stopped == "offline"


def test_three_errors_in_a_row_stop_the_run(tmp_path: Path) -> None:
    samples = _samples(tmp_path, 5)
    client = FakeClient(LLMError("boom 1"), ANSWER, LLMError("boom 2"), LLMError("boom 3"), LLMError("boom 4"))
    records, stopped = runner.run_method("C", samples, client, tmp_path)
    assert [r["id"] for r in records] == ["001"]
    assert stopped is not None and "boom 4" in stopped


def test_write_results_marks_partial_runs(tmp_path: Path) -> None:
    samples = _samples(tmp_path, 2)
    records, _ = runner.run_method("C", samples, FakeClient(ANSWER, ANSWER), tmp_path)
    full = json.loads(runner.write_results("C", "validation", None, records, 2, None, tmp_path).read_text(encoding="utf-8"))
    assert full["complete"] is True and full["models"] == ["fake-model"] and full["metrics"]["n"] == 2
    path = runner.write_results("C", "validation", 3, records, 3, "quota", tmp_path)
    assert path.name == "cord_validation_C_first3.json"
    assert json.loads(path.read_text(encoding="utf-8"))["complete"] is False


def _result_file(folder: Path, name: str, method: str, f1: float, complete: bool = True) -> None:
    flag = {"judged": 2, "precision": 1.0, "recall": 0.5, "silent_errors": ["003"]}
    metrics = {
        "n": 2,
        "totals": {"micro": {"f1": f1}},
        "items": None if method == "A" else {"f1": 0.75},
        "suspicious": flag,
        "accuracy": 0.5,
        "seconds_per_receipt": 2.25,
        "prompt_tokens_per_receipt": None if method == "A" else 1200.0,
        "output_tokens_per_receipt": None if method == "A" else 300.0,
        "cost_per_receipt_usd": None if method == "A" else 0.00075,
    }
    payload = {"method": method, "models": [] if method == "A" else ["m"], "complete": complete, "n_total": 3, "rules": "r", "metrics": metrics}
    (folder / name).write_text(json.dumps(payload), encoding="utf-8")


def test_table_uses_full_runs_in_method_order(tmp_path: Path) -> None:
    _result_file(tmp_path, "cord_test_C.json", "C", 0.9, complete=False)
    _result_file(tmp_path, "cord_test_A.json", "A", 0.1)
    _result_file(tmp_path, "cord_test_B_first5.json", "B", 0.5)
    results = table.load_results("test", tmp_path)
    assert [r["method"] for r in results] == ["A", "C"]
    text = table.render(results, "test")
    rows = [line for line in text.splitlines() if line.startswith("| **")]
    assert rows[0].startswith("| **A**") and "| 10.0% | — |" in rows[0]
    assert "(kısmi: 2/3)" in rows[1] and "| 90.0% | 75.0% |" in rows[1] and "| 0.75 |" in rows[1]
    assert "1,500" in rows[1]  # tokens per receipt


def test_table_without_results() -> None:
    assert "Henüz tam CORD test sonucu yok" in table.render([], "test")


def test_update_readme_replaces_only_the_block(tmp_path: Path) -> None:
    readme = tmp_path / "README.md"
    readme.write_text(f"intro\n{table.START}\nold\n{table.END}\noutro\n", encoding="utf-8")
    table.update_readme(readme, "| new |\n")
    assert readme.read_text(encoding="utf-8") == f"intro\n{table.START}\n| new |\n{table.END}\noutro\n"
    readme.write_text("no markers", encoding="utf-8")
    with pytest.raises(ValueError):
        table.update_readme(readme, "x")


def test_old_ocr_records_are_migrated_and_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sample = _samples(tmp_path)[0]
    old = {"text": "PIPE", "mean_confidence": 0.8, "rotation": "180", "parsed": {"total_amount": None}, "seconds": 9.0}
    path = cord_ocr.ocr_path(sample, tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(old), encoding="utf-8")
    assert cord_ocr.load_ocr(sample, tmp_path) is None  # incomplete records are not served

    async def fake_raw(image_bytes: bytes) -> dict[str, Any]:
        return {"text": "RAW", "mean_confidence": 0.9, "seconds": 1.0}

    async def no_pipeline(image_bytes: bytes) -> dict[str, Any]:
        raise AssertionError("the cached pipeline reading must be reused")

    monkeypatch.setattr(cord_ocr, "read_raw", fake_raw)
    monkeypatch.setattr(cord_ocr, "read_pipeline", no_pipeline)
    asyncio.run(cord_ocr._complete(sample, tmp_path))
    record = cord_ocr.load_ocr(sample, tmp_path)
    assert record is not None and record["text"] == "RAW" and record["seconds"] == 1.0
    assert record["pipeline"]["text"] == "PIPE" and record["pipeline"]["rotation"] == "180"
    assert asyncio.run(cord_ocr._complete(sample, tmp_path)) is None  # complete: nothing to do
