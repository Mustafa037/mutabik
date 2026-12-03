"""Methods B, C and D: an LLM reads the receipt, the item rules judge the answer.

* **B** - OCR text -> LLM (Gemini, or an open model on Groq);
* **C** - receipt image -> LLM (Gemini);
* **D** - image + OCR text -> LLM (Gemini).

The model is told to copy numbers as printed and never to compute them, so the rules
(:mod:`app.services.item_rules`) stay independent evidence: "the AI proposes, the evidence
decides". When the answer breaks a rule, or is not valid JSON for the schema, the model gets
**one** more try with the violation messages. If the second answer still fails it is kept,
marked ``suspicious`` and its violations are recorded for review.
"""

import json
from dataclasses import dataclass, field
from typing import Any, Callable, Final, Optional, Protocol

from app.schemas.itemized import ItemizedReceipt
from app.services.item_rules import Violation, check_receipt, describe
from app.services.llm_client import LLMRequest, LLMResponse

__all__ = [
    "METHODS",
    "RECEIPT_SCHEMA",
    "Rules",
    "ExtractionResult",
    "build_prompt",
    "parse_answer",
    "extract",
]

#: method -> (needs image, needs OCR text)
METHODS: Final[dict[str, tuple[bool, bool]]] = {"B": (False, True), "C": (True, False), "D": (True, True)}

Rules = Callable[[ItemizedReceipt], list[Violation]]


def _nullable_number() -> dict[str, Any]:
    return {"type": "NUMBER", "nullable": True}


#: Response schema in the OpenAPI subset Gemini's structured output accepts; mirrors
#: :class:`~app.schemas.itemized.ItemizedReceipt` (a test keeps the two in sync).
RECEIPT_SCHEMA: Final[dict[str, Any]] = {
    "type": "OBJECT",
    "properties": {
        "items": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING"},
                    "qty": _nullable_number(),
                    "unit_price": _nullable_number(),
                    "line_total": _nullable_number(),
                },
                "required": ["name", "qty", "unit_price", "line_total"],
                "propertyOrdering": ["name", "qty", "unit_price", "line_total"],
            },
        },
        "totals": {
            "type": "OBJECT",
            "properties": {name: _nullable_number() for name in ("subtotal", "discount", "service", "tax", "total")},
            "required": ["subtotal", "discount", "service", "tax", "total"],
            "propertyOrdering": ["subtotal", "discount", "service", "tax", "total"],
        },
    },
    "required": ["items", "totals"],
    "propertyOrdering": ["items", "totals"],
}

INSTRUCTIONS: Final[str] = """You extract data from a shop receipt. Return only JSON that matches the schema.

items: one entry per purchased product line, in printed order.
- name: the item name as printed.
- qty: the printed quantity (null if not printed).
- unit_price: the printed price of one unit (null if not printed).
- line_total: the printed amount of the line (null if not printed).
- An add-on or modifier printed with its own non-zero price is a separate item. Skip lines without a
  price that only describe the item above, and skip cancelled / void lines.
- A discount, voucher or promotion is not an item, even when it is printed among the items: put it in
  totals.discount instead.
totals: amounts printed in the receipt footer, null when not printed.
- subtotal, discount (all discounts together, as a positive number), service (service charge), tax,
  total (the grand total to pay; not the cash tendered and not the change).

Numbers: copy them exactly as printed, as plain JSON numbers without currency symbols or thousands
separators. Receipts use "," or "." as thousands separator: 28,000 and 28.000 both mean 28000;
a separator followed by two digits is a decimal point (5.50 or 5,50 mean 5.5).
Never calculate a value that is not printed, and never change a number to make the arithmetic work:
the numbers are checked independently."""

#: Text-only method B turned "20.000" into 20.0 on validation receipts (with the image, C and D did
#: not); a uniform scale error keeps the arithmetic intact, so the rules cannot catch it.
TEXT_NUMBER_REMINDER: Final[str] = (
    "Before answering, check every amount against the text: a dot or comma followed by exactly three "
    "digits separates thousands and is never a decimal point (20.000 is 20000, 63,636 is 63636, "
    "1.818 is 1818)."
)

RETRY_INSTRUCTIONS: Final[str] = """Your previous answer was:
{answer}

It fails these independent checks:
{problems}

Look at the receipt again: a number may be misread, or a line missed or counted twice. Return the
corrected JSON. If the receipt really prints these numbers, return them unchanged."""


class _Client(Protocol):
    """What :func:`extract` needs from :class:`~app.services.llm_client.LLMClient`."""

    def generate(self, request: LLMRequest) -> LLMResponse: ...


@dataclass
class ExtractionResult:
    """Outcome of one method on one receipt.

    Attributes:
        method: ``B``, ``C`` or ``D``.
        receipt: The final answer (``None`` when no attempt gave valid JSON).
        suspicious: ``True`` when the final answer breaks a rule or is missing.
        violations: Rule violations of the final answer.
        first_violations: Violations of the first answer (shows what the retry fixed).
        attempts: 1, or 2 when a retry was needed.
        calls: Every LLM call (latency, tokens, cached or not).
        error: Why the last answer could not be read, if it could not.
    """

    method: str
    receipt: Optional[ItemizedReceipt]
    suspicious: bool
    violations: list[Violation]
    first_violations: list[Violation]
    attempts: int
    calls: list[LLMResponse] = field(default_factory=list)
    error: Optional[str] = None

    @property
    def latency_ms(self) -> float:
        """Sum of the API latencies of all calls (cached calls report the original latency)."""
        return sum(call.latency_ms for call in self.calls)

    @property
    def prompt_tokens(self) -> int:
        return sum(call.prompt_tokens for call in self.calls)

    @property
    def output_tokens(self) -> int:
        return sum(call.output_tokens for call in self.calls)

    def to_record(self) -> dict[str, Any]:
        """JSON-ready summary (for results files and the API)."""

        def violations(items: list[Violation]) -> list[dict[str, Any]]:
            return [{"kind": v.kind.value, "message": v.message, "item_index": v.item_index} for v in items]

        return {
            "method": self.method,
            "provider": self.calls[0].provider if self.calls else None,
            "model": self.calls[0].model if self.calls else None,
            "receipt": self.receipt.model_dump(mode="json") if self.receipt is not None else None,
            "suspicious": self.suspicious,
            "violations": violations(self.violations),
            "first_violations": violations(self.first_violations),
            "attempts": self.attempts,
            "error": self.error,
            "latency_ms": round(self.latency_ms, 1),
            "prompt_tokens": self.prompt_tokens,
            "output_tokens": self.output_tokens,
            "cached_calls": sum(1 for call in self.calls if call.cached),
        }


def build_prompt(method: str, ocr_text: Optional[str] = None) -> str:
    """Prompt for ``method`` (the image itself travels next to the text for C and D).

    Raises:
        ValueError: Unknown method, or OCR text missing for B / D.
    """
    if method not in METHODS:
        raise ValueError(f"Unknown method {method!r}; use one of {sorted(METHODS)}.")
    needs_image, needs_text = METHODS[method]
    if needs_text and not (ocr_text and ocr_text.strip()):
        raise ValueError(f"Method {method} needs the OCR text of the receipt.")
    parts = [INSTRUCTIONS]
    if needs_image:
        parts.append("The receipt image is attached.")
    if needs_text:
        note = "it may contain recognition errors"
        if needs_image:
            note += "; trust the image when the two disagree"
        parts.append(f"OCR text of the receipt in reading order ({note}):\n<<<\n{ocr_text.strip()}\n>>>")
        if not needs_image:
            parts.append(TEXT_NUMBER_REMINDER)
    return "\n\n".join(parts)


def parse_answer(text: str) -> ItemizedReceipt:
    """Model output -> :class:`ItemizedReceipt` (a surrounding Markdown code fence is tolerated).

    Gemma 4 sometimes ends valid JSON with a closing fence it never opened; that is dropped too.

    Raises:
        ValueError: Invalid JSON or values that do not fit the schema (pydantic's
            ``ValidationError`` is a ``ValueError``).
    """
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[1] if "\n" in cleaned else ""
        cleaned = cleaned.rsplit("```", 1)[0]
    elif cleaned.endswith("```"):
        cleaned = cleaned[:-3]
    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("the answer is not a JSON object")
    return ItemizedReceipt.model_validate(data)


def _short_error(exc: Exception) -> str:
    """One line describing why an answer could not be read."""
    return " ".join(str(exc).split())[:400]


def extract(
    method: str,
    client: _Client,
    *,
    image: Optional[bytes] = None,
    ocr_text: Optional[str] = None,
    image_mime: str = "image/jpeg",
    provider: str = "gemini",
    model: Optional[str] = None,
    rules: Rules = check_receipt,
) -> ExtractionResult:
    """Run method B, C or D on one receipt: ask, check, ask once more if needed.

    Args:
        method: ``B`` (text), ``C`` (image) or ``D`` (image + text).
        client: The LLM client (cached, rate limited).
        image: Receipt image bytes (C, D).
        ocr_text: OCR text in reading order (B, D).
        image_mime: MIME type of ``image``.
        provider: ``gemini``, or ``groq`` for method B only.
        model: Model id; the provider's configured default when ``None``.
        rules: The rule set that judges the answer (CORD adds cash rounding).

    Raises:
        ValueError: Bad method / inputs.
        LLMError: The call itself failed (``QuotaExhausted`` and ``CacheMiss`` included);
            callers decide whether to stop or skip the receipt.
    """
    prompt = build_prompt(method, ocr_text)
    needs_image, _ = METHODS[method]
    if needs_image and not image:
        raise ValueError(f"Method {method} needs the receipt image.")
    if needs_image and provider != "gemini":
        raise ValueError(f"Method {method} sends an image; only the gemini provider accepts images.")

    calls: list[LLMResponse] = []

    def ask(text: str) -> tuple[str, Optional[ItemizedReceipt], Optional[str], list[Violation]]:
        response = client.generate(
            LLMRequest(
                prompt=text,
                provider=provider,
                model=model,
                image=image if needs_image else None,
                image_mime=image_mime,
                schema=RECEIPT_SCHEMA,
            )
        )
        calls.append(response)
        try:
            receipt = parse_answer(response.text)
        except ValueError as exc:
            return response.text, None, _short_error(exc), []
        return response.text, receipt, None, rules(receipt)

    answer, receipt, error, violations = ask(prompt)
    first_violations = violations
    attempts = 1
    if error is not None or violations:
        problems = f"- [invalid_answer] {error}" if error is not None else describe(violations)
        retry = f"{prompt}\n\n{RETRY_INSTRUCTIONS.format(answer=answer.strip() or '(empty)', problems=problems)}"
        answer, receipt, error, violations = ask(retry)
        attempts = 2
    return ExtractionResult(
        method=method,
        receipt=receipt,
        suspicious=receipt is None or bool(violations),
        violations=violations,
        first_violations=first_violations,
        attempts=attempts,
        calls=calls,
        error=error,
    )
