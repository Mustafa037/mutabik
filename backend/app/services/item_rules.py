"""Deterministic checks for an :class:`~app.schemas.itemized.ItemizedReceipt`.

The same rules judge every extraction method, so an LLM's answer is never trusted on its own:

* ``line_total_mismatch`` - ``qty x unit_price != line_total`` for a line that prints all three;
* ``total_mismatch`` - ``sum(line_total) - discount + service + tax != total``. Receipts that
  print the tax *inside* the prices ("tax included") satisfy ``sum - discount + service == total``
  instead; that form is accepted unless ``allow_tax_included=False``. Where cash registers round
  the total (Indonesian *pembulatan*: 45,499 -> 45,500), ``rounding_units`` accepts the computed
  amount rounded to one of those units; off by default. Without any line amounts the printed
  subtotal is used as the base;
* ``missing_total`` - no grand total, so nothing can be confirmed;
* ``no_base`` - neither line amounts nor a subtotal to check the total against.

Every violation is returned separately (a receipt can have several) with an English message
that is shown to the model when it is asked to correct its answer.
"""

import enum
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Final, Optional

from app.schemas.itemized import ItemizedReceipt, LineItem

__all__ = [
    "DEFAULT_TOLERANCE",
    "IDR_ROUNDING_UNITS",
    "ViolationKind",
    "Violation",
    "line_amount",
    "check_receipt",
    "describe",
]

#: Absolute tolerance in currency units (printed amounts are rounded per line).
DEFAULT_TOLERANCE: Final[Decimal] = Decimal("0.02")
#: Cash-rounding steps of Indonesian receipts (*pembulatan*), used for the CORD receipts. Chosen
#: from the gold labels: 7 of 200 correct receipts print a total rounded to 100 or 500 rupiah.
IDR_ROUNDING_UNITS: Final[tuple[Decimal, ...]] = (Decimal(100), Decimal(500))
_ZERO: Final[Decimal] = Decimal("0")


class ViolationKind(str, enum.Enum):
    """Type of a failed rule."""

    LINE_TOTAL_MISMATCH = "line_total_mismatch"
    TOTAL_MISMATCH = "total_mismatch"
    MISSING_TOTAL = "missing_total"
    NO_BASE = "no_base"


@dataclass(frozen=True)
class Violation:
    """One failed rule.

    Attributes:
        kind: Which rule failed.
        message: Human / model readable explanation (English).
        expected: What the rule computed (``None`` when nothing could be computed).
        actual: What the receipt says.
        item_index: 0-based line index for line rules.
    """

    kind: ViolationKind
    message: str
    expected: Optional[Decimal] = None
    actual: Optional[Decimal] = None
    item_index: Optional[int] = None

    @property
    def difference(self) -> Optional[Decimal]:
        """``actual - expected`` when both are known."""
        if self.expected is None or self.actual is None:
            return None
        return self.actual - self.expected


def _fmt(value: Decimal) -> str:
    """``Decimal('41363.00')`` -> ``41363.00`` (no exponent)."""
    return f"{value:.2f}"


def line_amount(item: LineItem) -> Optional[Decimal]:
    """The line's amount: ``line_total``, else ``qty x unit_price``, else ``None``."""
    if item.line_total is not None:
        return item.line_total
    if item.qty is not None and item.unit_price is not None:
        return item.qty * item.unit_price
    return None


def _check_lines(receipt: ItemizedReceipt, tolerance: Decimal) -> list[Violation]:
    """``qty x unit_price == line_total`` for every line that prints all three."""
    violations: list[Violation] = []
    for index, item in enumerate(receipt.items):
        if item.qty is None or item.unit_price is None or item.line_total is None:
            continue
        expected = item.qty * item.unit_price
        if abs(item.line_total - expected) > tolerance:
            violations.append(
                Violation(
                    ViolationKind.LINE_TOTAL_MISMATCH,
                    f"Item {index + 1} '{item.name}': qty {item.qty.normalize():f} x unit_price "
                    f"{_fmt(item.unit_price)} = {_fmt(expected)}, but line_total is {_fmt(item.line_total)}.",
                    expected=expected,
                    actual=item.line_total,
                    item_index=index,
                )
            )
    return violations


def _rounded(value: Decimal, unit: Decimal) -> Decimal:
    """``value`` rounded half-up to the nearest multiple of ``unit``."""
    return (value / unit).quantize(Decimal(1), rounding=ROUND_HALF_UP) * unit


def _check_total(
    receipt: ItemizedReceipt, tolerance: Decimal, allow_tax_included: bool, rounding_units: Sequence[Decimal]
) -> list[Violation]:
    """``base - discount + service + tax == total`` (or the tax-included / cash-rounded form)."""
    totals = receipt.totals
    if totals.total is None:
        return [Violation(ViolationKind.MISSING_TOTAL, "The grand total is missing.")]

    amounts = [amount for amount in map(line_amount, receipt.items) if amount is not None]
    if amounts:
        base, base_name = sum(amounts, _ZERO), "Sum of line totals"
    elif totals.subtotal is not None:
        base, base_name = totals.subtotal, "Subtotal"
    else:
        return [
            Violation(
                ViolationKind.NO_BASE,
                "There are no line amounts and no subtotal, so the total cannot be checked.",
                actual=totals.total,
            )
        ]

    discount, service, tax = (value or _ZERO for value in (totals.discount, totals.service, totals.tax))
    expected = base - discount + service + tax
    candidates = [expected]
    if allow_tax_included and tax:
        candidates.append(expected - tax)  # prices already include the tax
    candidates += [_rounded(candidate, unit) for unit in rounding_units for candidate in candidates]
    if any(abs(totals.total - candidate) <= tolerance for candidate in candidates):
        return []
    message = (
        f"{base_name} {_fmt(base)} - discount {_fmt(discount)} + service {_fmt(service)} + tax {_fmt(tax)} "
        f"= {_fmt(expected)}, but total is {_fmt(totals.total)} (difference {_fmt(totals.total - expected)})."
    )
    if allow_tax_included and tax:
        message += f" Treating the tax as included gives {_fmt(expected - tax)}, which does not match either."
    if rounding_units:
        units = "/".join(f"{unit.normalize():f}" for unit in rounding_units)
        message += f" Cash rounding to {units} does not explain the difference."
    return [Violation(ViolationKind.TOTAL_MISMATCH, message, expected=expected, actual=totals.total)]


def check_receipt(
    receipt: ItemizedReceipt,
    tolerance: Decimal = DEFAULT_TOLERANCE,
    *,
    allow_tax_included: bool = True,
    rounding_units: Sequence[Decimal] = (),
) -> list[Violation]:
    """Run every rule; an empty list means the receipt is internally consistent.

    Args:
        receipt: Extracted (or gold) receipt.
        tolerance: Largest absolute difference still accepted (``>= 0``).
        allow_tax_included: Also accept ``sum - discount + service == total``.
        rounding_units: Cash-rounding steps of the currency (e.g. ``(100, 500)`` rupiah); a total
            equal to the computed amount rounded to one of them is accepted. Empty = exact only.

    Raises:
        ValueError: If ``tolerance`` is negative or a rounding unit is not positive.
    """
    if tolerance < 0:
        raise ValueError("tolerance must be non-negative.")
    if any(unit <= 0 for unit in rounding_units):
        raise ValueError("rounding units must be positive.")
    return _check_lines(receipt, tolerance) + _check_total(receipt, tolerance, allow_tax_included, rounding_units)


def describe(violations: list[Violation]) -> str:
    """Bullet list of the messages (used in the retry prompt and in reports)."""
    return "\n".join(f"- [{violation.kind.value}] {violation.message}" for violation in violations)
