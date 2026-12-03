"""Line-item receipt schema shared by the CORD loader, the LLM extractors and the item rules.

``ItemizedReceipt`` is what every extraction method (A: PaddleOCR + parser, B/C/D: LLM) must
produce, so that one set of deterministic rules (:mod:`app.services.item_rules`) can judge them
all. Amounts reuse :data:`app.schemas.receipt.Money` (``Decimal``, two decimals, half-up).
"""

from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Optional

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, PlainSerializer, field_validator

from app.schemas.receipt import Money

__all__ = ["Quantity", "LineItem", "Totals", "ItemizedReceipt"]


def _to_quantity(value: Any) -> Any:
    """Coerce a count to ``Decimal`` (``2``, ``1.5``, ``"0.5"``); ``None`` stays ``None``.

    Raises:
        ValueError: If the value is not a finite number.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("Quantity must be a number, not a boolean.")
    try:
        if isinstance(value, Decimal):
            number = value
        elif isinstance(value, float):
            number = Decimal(repr(value))  # repr() avoids binary noise (0.1 -> 0.1)
        elif isinstance(value, (int, str)):
            number = Decimal(str(value).strip())
        else:
            raise ValueError(f"Unsupported quantity type: {type(value).__name__}.")
    except InvalidOperation as exc:
        raise ValueError(f"Invalid quantity: {value!r}.") from exc
    if not number.is_finite():
        raise ValueError("Quantity must be finite.")
    return number


#: Item count; may be fractional (``0.5`` portion, ``1.25`` kg).
Quantity = Annotated[
    Decimal,
    Field(ge=0, max_digits=12, decimal_places=3),
    BeforeValidator(_to_quantity),
    PlainSerializer(float, return_type=float, when_used="json"),
]


class LineItem(BaseModel):
    """One purchased product line."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(default="", max_length=255, description="Item name as printed.")
    qty: Optional[Quantity] = Field(default=None, description="Count / quantity.")
    unit_price: Optional[Money] = Field(default=None, description="Price of one unit.")
    line_total: Optional[Money] = Field(default=None, description="Amount of the line (qty x unit price).")

    @field_validator("name", mode="before")
    @classmethod
    def _clean_name(cls, value: Any) -> Any:
        """``None`` -> ``""``; collapse whitespace."""
        if value is None:
            return ""
        return " ".join(str(value).split()) if isinstance(value, str) else value


class Totals(BaseModel):
    """Receipt-level amounts. ``discount`` is a positive amount that is subtracted."""

    subtotal: Optional[Money] = Field(default=None, description="Sum of the lines as printed.")
    discount: Optional[Money] = Field(default=None, description="Receipt-level discount (positive).")
    service: Optional[Money] = Field(default=None, description="Service charge.")
    tax: Optional[Money] = Field(default=None, description="Tax amount.")
    total: Optional[Money] = Field(default=None, description="Grand total.")

    @field_validator("discount", mode="after")
    @classmethod
    def _positive_discount(cls, value: Optional[Decimal]) -> Optional[Decimal]:
        """Receipts print discounts as ``-5,000`` or ``(5,000)``; store the magnitude."""
        return abs(value) if value is not None else None


class ItemizedReceipt(BaseModel):
    """Line items plus totals: the common output of every extraction method."""

    items: list[LineItem] = Field(default_factory=list)
    totals: Totals = Field(default_factory=Totals)
