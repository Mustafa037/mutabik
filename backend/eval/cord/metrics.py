"""CORD scoring: totals-field F1, line-item F1 and how well the ``suspicious`` flag finds wrong answers.

* **Totals F1** - per field (subtotal, discount, service, tax, total) and micro-averaged. A value is
  right when it equals the gold value; a wrong value counts as a false positive *and* a false
  negative. Zero discount / service / tax counts as "not printed" (receipts print ``0`` or nothing).
* **Item F1** - a predicted line matches an unmatched gold line when their amounts are equal and
  their normalised names are similar (``difflib`` ratio >= 0.8). Micro-averaged over receipts.
* **Suspicious precision / recall** - positive = the answer disagrees with the gold label on the
  total, tax, service, discount or (for item methods) the multiset of non-zero line amounts. Names
  are not part of it: no arithmetic rule can see a misspelt name. Receipts whose *gold* labels break the
  rules are left out, because there the label cannot tell right from wrong (10 of 200).
* **Silent errors** - wrong answers that were not flagged: the dangerous ones.

Discount lines (negative line amounts) are folded into the discount field on both sides before
scoring: CORD labels a discount as a footer field on 9 receipts and as a negative menu line on 1,
and both forms mean the same to the rules.
"""

import re
import unicodedata
from decimal import Decimal
from difflib import SequenceMatcher
from typing import Any, Final, Optional, Sequence

from app.schemas.itemized import ItemizedReceipt, LineItem
from app.services.item_rules import line_amount

__all__ = ["FIELDS", "NAME_THRESHOLD", "fold_discount_lines", "normalize_name", "score_receipt", "summarize"]

FIELDS: Final[tuple[str, ...]] = ("subtotal", "discount", "service", "tax", "total")
WRONG_FIELDS: Final[tuple[str, ...]] = ("total", "tax", "service", "discount")
ZERO_AS_MISSING: Final[frozenset[str]] = frozenset({"discount", "service", "tax"})
NAME_THRESHOLD: Final[float] = 0.8
_TOLERANCE: Final[Decimal] = Decimal("0.005")
_NON_ALNUM: Final[re.Pattern[str]] = re.compile(r"[^0-9a-z]+")


def normalize_name(name: str) -> str:
    """Accent-free lower-case words: ``'Kopi  Susu (L)'`` -> ``'kopi susu l'``."""
    folded = "".join(c for c in unicodedata.normalize("NFKD", name) if unicodedata.category(c) != "Mn")
    return _NON_ALNUM.sub(" ", folded.casefold()).strip()


def _similar(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize_name(a), normalize_name(b)).ratio()


def _same(a: Optional[Decimal], b: Optional[Decimal]) -> bool:
    return a is not None and b is not None and abs(a - b) <= _TOLERANCE


def _field(receipt: Optional[ItemizedReceipt], name: str) -> Optional[Decimal]:
    if receipt is None:
        return None
    value = getattr(receipt.totals, name)
    return None if (name in ZERO_AS_MISSING and value == 0) else value


def _match_items(pred: Sequence[LineItem], gold: Sequence[LineItem]) -> int:
    """Greedy one-to-one matching (most similar pairs first); returns the number of matches."""
    pairs = []
    for i, p in enumerate(pred):
        for j, g in enumerate(gold):
            if _same(line_amount(p), line_amount(g)):
                similarity = _similar(p.name, g.name)
                if similarity >= NAME_THRESHOLD:
                    pairs.append((similarity, i, j))
    used_pred: set[int] = set()
    used_gold: set[int] = set()
    for _, i, j in sorted(pairs, reverse=True):
        if i not in used_pred and j not in used_gold:
            used_pred.add(i)
            used_gold.add(j)
    return len(used_pred)


def _is_discount_line(item: LineItem) -> bool:
    amount = line_amount(item)
    return amount is not None and amount < 0


def fold_discount_lines(receipt: Optional[ItemizedReceipt]) -> Optional[ItemizedReceipt]:
    """Move discount lines (negative amounts) out of the items and add them to ``totals.discount``."""
    if receipt is None or not any(_is_discount_line(item) for item in receipt.items):
        return receipt
    folded = -sum((line_amount(item) for item in receipt.items if _is_discount_line(item)), Decimal(0))
    totals = receipt.totals.model_copy(update={"discount": (receipt.totals.discount or Decimal(0)) + folded})
    items = [item for item in receipt.items if not _is_discount_line(item)]
    return receipt.model_copy(update={"items": items, "totals": totals})


def _amounts(items: Sequence[LineItem]) -> list[str]:
    """Sorted non-zero line amounts as text, for multiset comparison.

    A line without an amount (or with 0) changes no money value, so it does not make an answer
    wrong; Item F1 still counts it as an extra line.
    """
    return sorted(f"{amount:.2f}" for item in items if (amount := line_amount(item)))


def score_receipt(pred: Optional[ItemizedReceipt], gold: ItemizedReceipt, *, with_items: bool) -> dict[str, Any]:
    """Compare one answer with its gold label.

    Args:
        pred: The method's answer (``None`` when it produced none).
        gold: Gold label.
        with_items: Whether the method extracts line items (A does not).

    Returns:
        ``{"fields": {name: [tp, fp, fn]}, "items": [tp, n_pred, n_gold] | None, "wrong": [reasons]}``.
    """
    pred, gold = fold_discount_lines(pred), fold_discount_lines(gold)
    fields: dict[str, list[int]] = {}
    wrong: list[str] = []
    for name in FIELDS:
        p, g = _field(pred, name), _field(gold, name)
        tp = int(_same(p, g))
        fields[name] = [tp, int(p is not None and not tp), int(g is not None and not tp)]
        if name in WRONG_FIELDS and not tp and (p is not None or g is not None):
            wrong.append(name)
    items: Optional[list[int]] = None
    if with_items:
        pred_items = pred.items if pred is not None else []
        items = [_match_items(pred_items, gold.items), len(pred_items), len(gold.items)]
        if _amounts(pred_items) != _amounts(gold.items):
            wrong.append("items")
    return {"fields": fields, "items": items, "wrong": wrong}


def _prf(tp: int, fp: int, fn: int) -> dict[str, Optional[float]]:
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else (0.0 if tp + fp + fn else None)
    return {"precision": precision, "recall": recall, "f1": f1}


def _mean(values: Sequence[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def summarize(records: Sequence[dict[str, Any]], prices: Optional[dict[str, float]] = None) -> dict[str, Any]:
    """Aggregate scored per-receipt records (see :mod:`eval.cord.__main__`).

    Args:
        records: Records with ``score``, ``suspicious``, ``gold_consistent``, ``seconds`` and token counts.
        prices: ``{"input": $, "output": $}`` per million tokens of the paid tier, if known.
    """
    scored = [r for r in records if "score" in r]
    per_field = {
        name: _prf(*[sum(r["score"]["fields"][name][k] for r in scored) for k in range(3)]) for name in FIELDS
    }
    micro = _prf(*[sum(r["score"]["fields"][name][k] for r in scored for name in FIELDS) for k in range(3)])

    with_items = [r for r in scored if r["score"]["items"] is not None]
    items = None
    if with_items:
        tp, n_pred, n_gold = (sum(r["score"]["items"][k] for r in with_items) for k in range(3))
        items = _prf(tp, n_pred - tp, n_gold - tp)

    judged = [r for r in scored if r.get("gold_consistent", True)]
    wrong = [r for r in judged if r["score"]["wrong"]]
    flagged = [r for r in judged if r["suspicious"]]
    caught = [r for r in wrong if r["suspicious"]]
    silent = [r["id"] for r in wrong if not r["suspicious"]]

    prompt_tokens = [r.get("prompt_tokens", 0) for r in scored]
    output_tokens = [r.get("output_tokens", 0) for r in scored]
    cost = None
    if prices and scored:
        cost = _mean(
            [(p * prices["input"] + o * prices["output"]) / 1_000_000 for p, o in zip(prompt_tokens, output_tokens)]
        )
    return {
        "n": len(scored),
        "totals": {"micro": micro, "fields": per_field},
        "items": items,
        "suspicious": {
            "judged": len(judged),
            "wrong": len(wrong),
            "flagged": len(flagged),
            "precision": len(caught) / len(flagged) if flagged else None,
            "recall": len(caught) / len(wrong) if wrong else None,
            "silent_errors": silent,
        },
        "accuracy": (len(judged) - len(wrong)) / len(judged) if judged else None,
        "seconds_per_receipt": _mean([r.get("seconds", 0.0) for r in scored]),
        "prompt_tokens_per_receipt": _mean(prompt_tokens),
        "output_tokens_per_receipt": _mean(output_tokens),
        "calls_per_receipt": _mean([r.get("calls", 0) for r in scored]),
        "cost_per_receipt_usd": cost,
    }
