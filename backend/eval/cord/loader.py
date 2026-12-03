"""Turn CORD v2 ``gt_parse`` labels into :class:`~app.schemas.itemized.ItemizedReceipt`.

Field mapping (checked against the downloaded data with ``python -m eval.cord.download``):

* ``menu`` (a dict for one item, a list otherwise) -> ``items``: ``nm`` -> name, ``cnt`` -> qty,
  ``unitprice`` -> unit_price, ``price`` (else ``itemsubtotal``, else ``cnt x unitprice``) -> line_total.
* ``menu[].sub`` entries with a name *and* a non-zero price are add-ons printed on their own line
  (``ADD CHICKEN BOX 909``) and become items too. Unnamed or zero-priced subs are modifiers
  ("Ice", "Less sugar") or repeat the parent price, so they are skipped.
* ``void_menu`` (cancelled items) is dropped.
* ``sub_total.subtotal_price / discount_price / service_price / tax_price`` and
  ``total.total_price`` -> ``totals``. Several values of one field (rare) are summed for
  discount / service / tax; for subtotal / total the first one is used. ``sub_total.etc`` has no
  fixed meaning in CORD (rounding, other taxes) and is ignored.

Numbers come in many printed forms: ``28,000``, ``28.000``, ``Rp. 28.000``, ``@28,000``,
``70000.00``, ``-9,545``, ``(0)``, ``7 700``. Percentages (``10%``) are not money and give ``None``.
"""

import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final, Optional

from app.schemas.itemized import ItemizedReceipt, LineItem, Totals
from app.services.parser import parse_amount
from eval.cord import DATA_DIR

__all__ = ["CordSample", "parse_cord_amount", "parse_cord_count", "gt_to_receipt", "load_split"]

_RP_RE: Final[re.Pattern[str]] = re.compile(r"(?i)\bRp\.?")
_COUNT_RE: Final[re.Pattern[str]] = re.compile(r"\d*[.,]?\d+")


@dataclass(frozen=True)
class CordSample:
    """One labelled CORD receipt."""

    split: str
    id: str
    image_path: Path
    gt_parse: dict[str, Any]
    receipt: ItemizedReceipt


def _as_list(value: Any) -> list[Any]:
    """CORD stores one entry as a scalar / dict and several as a list."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def parse_cord_amount(value: Any) -> Optional[Decimal]:
    """Printed CORD amount -> ``Decimal`` (``None`` for blanks, ``-`` and percentages)."""
    if value is None or isinstance(value, (list, dict)):
        return None
    text = str(value)
    if "%" in text:
        return None
    text = _RP_RE.sub("", text).replace("@", "").strip("[]{} \t")
    if text.endswith(")") and "(" not in text:
        text = text[:-1]
    if text.startswith("+"):
        text = text[1:]
    return parse_amount(text)


def parse_cord_count(value: Any) -> Optional[Decimal]:
    """``1``, ``x2``, ``2 X``, ``1Prs``, ``*2``, ``1.00``, ``.5`` -> ``Decimal``; else ``None``."""
    if value is None or isinstance(value, (list, dict)):
        return None
    match = _COUNT_RE.search(str(value))
    if match is None:
        return None
    try:
        return Decimal(match.group().replace(",", "."))
    except InvalidOperation:
        return None


def _name(value: Any) -> str:
    """``nm`` may be a list of fragments (``['-', 'Gyro Platter Regular']``)."""
    parts = [str(part).strip() for part in _as_list(value)]
    return " ".join(part for part in parts if part and part != "-")


def _first(value: Any) -> Optional[Decimal]:
    """First parsable amount of a field that may hold several values."""
    for entry in _as_list(value):
        amount = parse_cord_amount(entry)
        if amount is not None:
            return amount
    return None


def _sum(value: Any) -> Optional[Decimal]:
    """Sum of the parsable amounts of a field (``None`` when there is none)."""
    amounts = [amount for amount in map(parse_cord_amount, _as_list(value)) if amount is not None]
    return sum(amounts, Decimal(0)) if amounts else None


def _menu_item(entry: dict[str, Any]) -> LineItem:
    """One ``menu`` entry -> :class:`LineItem` (line total derived when not printed)."""
    qty = parse_cord_count(entry.get("cnt"))
    unit_price = _first(entry.get("unitprice"))
    line_total = _first(entry.get("price"))
    if line_total is None:
        line_total = _first(entry.get("itemsubtotal"))
    if line_total is None and qty is not None and unit_price is not None:
        line_total = qty * unit_price
    return LineItem(name=_name(entry.get("nm")), qty=qty, unit_price=unit_price, line_total=line_total)


def gt_to_receipt(gt_parse: dict[str, Any]) -> ItemizedReceipt:
    """Convert one CORD ``gt_parse`` dict (see the module docstring for the mapping)."""
    items: list[LineItem] = []
    for entry in _as_list(gt_parse.get("menu")):
        if not isinstance(entry, dict):
            continue
        items.append(_menu_item(entry))
        for sub in _as_list(entry.get("sub")):
            if not isinstance(sub, dict):
                continue
            price = _first(sub.get("price"))
            name = _name(sub.get("nm"))
            if name and price:
                items.append(LineItem(name=name, qty=parse_cord_count(sub.get("cnt")), line_total=price))

    sub_total = gt_parse.get("sub_total") if isinstance(gt_parse.get("sub_total"), dict) else {}
    total = gt_parse.get("total") if isinstance(gt_parse.get("total"), dict) else {}
    discount = _sum(sub_total.get("discount_price"))
    if discount is None:  # only item-level discounts printed
        item_discounts = [
            parse_cord_amount(entry.get("discountprice"))
            for entry in _as_list(gt_parse.get("menu"))
            if isinstance(entry, dict)
        ]
        known = [abs(amount) for amount in item_discounts if amount is not None]
        discount = sum(known, Decimal(0)) if known else None
    totals = Totals(
        subtotal=_first(sub_total.get("subtotal_price")),
        discount=abs(discount) if discount is not None else None,
        service=_sum(sub_total.get("service_price")),
        tax=_sum(sub_total.get("tax_price")),
        total=_first(total.get("total_price")),
    )
    return ItemizedReceipt(items=items, totals=totals)


def load_split(split: str, root: Path = DATA_DIR) -> list[CordSample]:
    """Read ``<root>/<split>/labels.jsonl`` (written by :mod:`eval.cord.download`).

    Raises:
        FileNotFoundError: When the split has not been downloaded.
    """
    labels = root / split / "labels.jsonl"
    if not labels.is_file():
        raise FileNotFoundError(f"{labels} not found; run: python -m eval.cord.download --split {split}")
    samples: list[CordSample] = []
    for line in labels.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        samples.append(
            CordSample(
                split=split,
                id=record["id"],
                image_path=root / split / record["file"],
                gt_parse=record["gt_parse"],
                receipt=gt_to_receipt(record["gt_parse"]),
            )
        )
    return samples
