"""Methods B/C/D: prompt building, answer parsing, one retry with the rule violations (mocked LLM)."""

import json
from decimal import Decimal
from typing import Any

import pytest

from app.schemas.itemized import LineItem, Totals
from app.services.item_rules import ViolationKind
from app.services.llm_client import LLMRequest, LLMResponse
from app.services.llm_extract import RECEIPT_SCHEMA, TEXT_NUMBER_REMINDER, build_prompt, extract, parse_answer


def _answer(total: float, items: list[tuple[str, float]] = (("Kopi", 20000.0), ("Roti", 8000.0))) -> str:
    return json.dumps(
        {
            "items": [{"name": n, "qty": 1, "unit_price": p, "line_total": p} for n, p in items],
            "totals": {"subtotal": None, "discount": None, "service": None, "tax": None, "total": total},
        }
    )


class FakeClient:
    """Returns scripted answers and records the requests."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(self.answers.pop(0), request.provider, "fake-model", 100, 20, 250.0, False, "k")


def test_valid_answer_is_accepted_after_one_call() -> None:
    client = FakeClient(_answer(28000))
    result = extract("B", client, ocr_text="Kopi 20,000\nRoti 8,000\nTotal 28,000")
    assert not result.suspicious and result.attempts == 1 and result.violations == []
    assert result.receipt is not None and result.receipt.totals.total == Decimal("28000")
    assert len(client.requests) == 1
    assert client.requests[0].schema == RECEIPT_SCHEMA and client.requests[0].image is None
    record = result.to_record()
    assert record["latency_ms"] == 250.0 and record["prompt_tokens"] == 100 and record["model"] == "fake-model"


def test_rule_violation_triggers_one_retry_with_the_messages() -> None:
    client = FakeClient(_answer(29000), _answer(28000))
    result = extract("C", client, image=b"\xff\xd8jpeg")
    assert result.attempts == 2 and not result.suspicious
    assert [v.kind for v in result.first_violations] == [ViolationKind.TOTAL_MISMATCH]
    retry_prompt = client.requests[1].prompt
    assert "[total_mismatch]" in retry_prompt and '"total": 29000' in retry_prompt
    assert client.requests[1].image == b"\xff\xd8jpeg"


def test_still_failing_answer_is_kept_and_marked_suspicious() -> None:
    client = FakeClient(_answer(29000), _answer(30000))
    result = extract("D", client, image=b"img", ocr_text="Total 28,000")
    assert result.suspicious and result.attempts == 2
    assert result.receipt is not None and result.receipt.totals.total == Decimal("30000")
    assert [v.kind for v in result.violations] == [ViolationKind.TOTAL_MISMATCH]
    assert result.to_record()["violations"][0]["kind"] == "total_mismatch"


def test_invalid_json_is_retried() -> None:
    client = FakeClient("not json", _answer(28000))
    result = extract("B", client, ocr_text="text")
    assert result.attempts == 2 and not result.suspicious and result.error is None
    assert "[invalid_answer]" in client.requests[1].prompt


def test_invalid_twice_gives_no_receipt() -> None:
    client = FakeClient("[]", '{"items": [{"name": "A", "line_total": "28,000"}], "totals": {}}')
    result = extract("B", client, ocr_text="text")
    assert result.receipt is None and result.suspicious and result.error


def test_custom_rules_are_used() -> None:
    client = FakeClient(_answer(1))
    result = extract("B", client, ocr_text="text", rules=lambda receipt: [])
    assert not result.suspicious and result.attempts == 1


@pytest.mark.parametrize(
    ("method", "kwargs"),
    [
        ("B", {}),
        ("C", {}),
        ("D", {"image": b"img"}),
        ("D", {"ocr_text": "text"}),
        ("C", {"image": b"img", "provider": "groq"}),
        ("X", {"ocr_text": "text"}),
    ],
)
def test_missing_inputs_are_rejected(method: str, kwargs: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        extract(method, FakeClient(), **kwargs)


def test_prompts_carry_the_right_inputs() -> None:
    assert "<<<\nTotal 9\n>>>" in build_prompt("B", "Total 9") and "image is attached" not in build_prompt("B", "Total 9")
    assert "image is attached" in build_prompt("C") and "<<<" not in build_prompt("C")
    both = build_prompt("D", "Total 9")
    assert "image is attached" in both and "trust the image" in both
    assert TEXT_NUMBER_REMINDER in build_prompt("B", "Total 9")  # text only: thousands-separator reminder
    assert TEXT_NUMBER_REMINDER not in both and TEXT_NUMBER_REMINDER not in build_prompt("C")


def test_parse_answer_accepts_a_code_fence() -> None:
    receipt = parse_answer("```json\n" + _answer(28000) + "\n```")
    assert len(receipt.items) == 2


def test_parse_answer_drops_a_stray_closing_fence() -> None:
    # Gemma 4 sometimes ends valid JSON with a fence it never opened.
    receipt = parse_answer(_answer(28000) + "\n```")
    assert receipt.totals.total == 28000


def test_schema_mirrors_the_pydantic_models() -> None:
    properties = RECEIPT_SCHEMA["properties"]
    assert set(properties["items"]["items"]["properties"]) == set(LineItem.model_fields)
    assert set(properties["totals"]["properties"]) == set(Totals.model_fields)
