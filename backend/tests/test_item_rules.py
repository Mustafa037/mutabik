"""Item rules: qty x unit price == line total, sum of lines vs. total, missing data."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.schemas.itemized import ItemizedReceipt, LineItem, Totals
from app.services.item_rules import ViolationKind, check_receipt, describe, line_amount


def _receipt(items: list[dict], **totals: object) -> ItemizedReceipt:
    return ItemizedReceipt(items=[LineItem(**item) for item in items], totals=Totals(**totals))


def test_consistent_receipt_passes() -> None:
    receipt = _receipt(
        [{"name": "Kopi", "qty": 2, "unit_price": 12000, "line_total": 24000}, {"name": "Roti", "line_total": 8000}],
        discount=2000,
        service=1500,
        tax=3150,
        total=34650,
    )
    assert check_receipt(receipt) == []


def test_line_total_mismatch() -> None:
    receipt = _receipt([{"name": "Kopi", "qty": 2, "unit_price": 12000, "line_total": 12000}], total=12000)
    violations = check_receipt(receipt)
    assert [v.kind for v in violations] == [ViolationKind.LINE_TOTAL_MISMATCH]
    assert violations[0].item_index == 0
    assert violations[0].expected == Decimal("24000")
    assert violations[0].difference == Decimal("-12000")
    assert "Item 1 'Kopi'" in violations[0].message


def test_total_mismatch_reports_expected_and_actual() -> None:
    receipt = _receipt([{"name": "A", "line_total": 10000}, {"name": "B", "line_total": 5000}], tax=1500, total=17000)
    violations = check_receipt(receipt)
    assert [v.kind for v in violations] == [ViolationKind.TOTAL_MISMATCH]
    assert (violations[0].expected, violations[0].actual) == (Decimal("16500"), Decimal("17000"))


def test_every_violation_is_returned() -> None:
    receipt = _receipt([{"name": "A", "qty": 3, "unit_price": 1000, "line_total": 2000}], total=9999)
    kinds = [v.kind for v in check_receipt(receipt)]
    assert kinds == [ViolationKind.LINE_TOTAL_MISMATCH, ViolationKind.TOTAL_MISMATCH]


def test_tax_included_form_is_accepted_by_default() -> None:
    receipt = _receipt([{"name": "S-Ovaltine", "qty": 1, "unit_price": 20000, "line_total": 20000}], subtotal=18181, tax=1818, total=20000)
    assert check_receipt(receipt) == []
    strict = check_receipt(receipt, allow_tax_included=False)
    assert [v.kind for v in strict] == [ViolationKind.TOTAL_MISMATCH]


def test_cash_rounding_only_when_enabled() -> None:
    receipt = _receipt([{"name": "A", "line_total": 41363}], tax=4136, total=45500)  # 45,499 printed as 45,500
    assert [v.kind for v in check_receipt(receipt)] == [ViolationKind.TOTAL_MISMATCH]
    assert check_receipt(receipt, rounding_units=(Decimal(100), Decimal(500))) == []
    receipt = _receipt([{"name": "A", "line_total": 618490}], tax=61849, total=680500)  # 680,339 -> nearest 500
    assert check_receipt(receipt, rounding_units=(Decimal(100), Decimal(500))) == []


def test_cash_rounding_does_not_hide_real_errors() -> None:
    receipt = _receipt([{"name": "A", "line_total": 41363}], tax=4136, total=46500)  # one digit misread
    violations = check_receipt(receipt, rounding_units=(Decimal(100), Decimal(500)))
    assert [v.kind for v in violations] == [ViolationKind.TOTAL_MISMATCH]
    assert "Cash rounding to 100/500" in violations[0].message


def test_rounding_units_must_be_positive() -> None:
    with pytest.raises(ValueError):
        check_receipt(_receipt([], total=1), rounding_units=(Decimal(0),))


def test_missing_total() -> None:
    receipt = _receipt([{"name": "A", "line_total": 1000}])
    assert [v.kind for v in check_receipt(receipt)] == [ViolationKind.MISSING_TOTAL]


def test_subtotal_is_the_base_without_line_amounts() -> None:
    assert check_receipt(_receipt([], subtotal=10000, tax=1000, total=11000)) == []
    assert [v.kind for v in check_receipt(_receipt([], subtotal=10000, tax=1000, total=12000))] == [ViolationKind.TOTAL_MISMATCH]


def test_no_base() -> None:
    receipt = _receipt([{"name": "A"}], total=5000)
    assert [v.kind for v in check_receipt(receipt)] == [ViolationKind.NO_BASE]


def test_tolerance_boundary() -> None:
    receipt = _receipt([{"name": "A", "line_total": "100.00"}], total="100.02")
    assert check_receipt(receipt) == []
    receipt = _receipt([{"name": "A", "line_total": "100.00"}], total="100.03")
    assert [v.kind for v in check_receipt(receipt)] == [ViolationKind.TOTAL_MISMATCH]


def test_negative_tolerance_is_rejected() -> None:
    with pytest.raises(ValueError):
        check_receipt(_receipt([], total=1), Decimal("-0.01"))


def test_line_amount_falls_back_to_qty_times_unit_price() -> None:
    assert line_amount(LineItem(name="A", qty=2, unit_price=4000)) == Decimal("8000")
    assert line_amount(LineItem(name="A", qty=2)) is None


def test_negative_discount_is_normalised() -> None:
    receipt = _receipt([{"name": "A", "line_total": 10000}], discount=-1000, total=9000)
    assert receipt.totals.discount == Decimal("1000")
    assert check_receipt(receipt) == []


def test_describe_lists_kinds() -> None:
    text = describe(check_receipt(_receipt([{"name": "A", "line_total": 1000}])))
    assert text.startswith("- [missing_total]")


def test_schema_coerces_floats_and_rejects_printed_strings() -> None:
    item = LineItem(name=None, qty=0.1, unit_price=1.5, line_total=0.15)
    assert item.name == ""
    assert item.qty == Decimal("0.1")
    assert item.line_total == Decimal("0.15")
    with pytest.raises(ValidationError):
        LineItem(name="A", line_total="28,000")  # locale strings are the loader's job
