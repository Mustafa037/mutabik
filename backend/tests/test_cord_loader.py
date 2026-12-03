"""CORD v2 label conversion: printed number forms, menu shapes, sub-items, totals."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from eval.cord.loader import gt_to_receipt, load_split, parse_cord_amount, parse_cord_count


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("28,000", "28000"),
        ("28.000", "28000"),
        ("Rp. 28.000", "28000"),
        ("Rp 165000.00", "165000"),
        ("Rp.118.000", "118000"),
        ("@ 12.000", "12000"),
        ("@28,000", "28000"),
        ("45,000.00", "45000"),
        ("5272.73", "5272.73"),
        ("2,352,460", "2352460"),
        ("7 700", "7700"),
        ("-9,545", "-9545"),
        ("60.000)", "60000"),
        ("[145,900]", "145900"),
        (":9,000", "9000"),
        ("+25", "25"),
        ("0", "0"),
    ],
)
def test_parse_cord_amount(text: str, expected: str) -> None:
    assert parse_cord_amount(text) == Decimal(expected)


@pytest.mark.parametrize("text", ["10% Tax Included", "100%", "Discount(0%)", "-", "", None, ["1,000"]])
def test_parse_cord_amount_rejects_non_money(text: object) -> None:
    assert parse_cord_amount(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1", "1"), ("x2", "2"), ("2 X", "2"), ("1Prs", "1"), ("*2", "2"), ("1.00", "1.00"), (".5", "0.5"), ("170", "170")],
)
def test_parse_cord_count(text: str, expected: str) -> None:
    assert parse_cord_count(text) == Decimal(expected)


def test_parse_cord_count_without_digits() -> None:
    assert parse_cord_count("Prs") is None
    assert parse_cord_count(None) is None


def test_single_item_menu_is_a_dict() -> None:
    receipt = gt_to_receipt(
        {"menu": {"nm": "Kopi Susu Kolonel", "cnt": "1", "price": "23.000"}, "total": {"total_price": "23.000"}}
    )
    assert [item.name for item in receipt.items] == ["Kopi Susu Kolonel"]
    assert receipt.items[0].line_total == Decimal("23000")
    assert receipt.totals.total == Decimal("23000")


def test_menu_list_and_totals() -> None:
    receipt = gt_to_receipt(
        {
            "menu": [
                {"nm": "REAL GANACHE", "cnt": "1", "price": "16,500"},
                {"nm": "EGG TART", "cnt": "2", "unitprice": "@6,500", "price": "13,000"},
            ],
            "sub_total": {"subtotal_price": "29,500", "service_price": "Rp 1,475", "tax_price": "3,098"},
            "total": {"total_price": "34,073", "cashprice": "50,000"},
        }
    )
    assert [item.line_total for item in receipt.items] == [Decimal("16500"), Decimal("13000")]
    assert receipt.items[1].qty == Decimal("2")
    assert receipt.items[1].unit_price == Decimal("6500")
    totals = receipt.totals
    assert (totals.subtotal, totals.service, totals.tax, totals.total) == (
        Decimal("29500"),
        Decimal("1475"),
        Decimal("3098"),
        Decimal("34073"),
    )
    assert totals.discount is None


def test_void_menu_is_dropped() -> None:
    receipt = gt_to_receipt(
        {
            "menu": [{"nm": "TEA", "price": "5,000"}],
            "void_menu": [{"nm": "COFFEE", "price": "9,000"}],
            "total": {"total_price": "5,000"},
        }
    )
    assert [item.name for item in receipt.items] == ["TEA"]


def test_line_total_derived_from_count_and_unit_price() -> None:
    receipt = gt_to_receipt({"menu": {"nm": "Teh Tawar", "unitprice": "4.000", "cnt": "2"}})
    assert receipt.items[0].line_total == Decimal("8000")


def test_item_subtotal_used_when_price_missing() -> None:
    receipt = gt_to_receipt({"menu": {"nm": "BLUS", "unitprice": "@120,000", "cnt": "1", "itemsubtotal": "120,000"}})
    assert receipt.items[0].line_total == Decimal("120000")


def test_priced_named_sub_items_become_items() -> None:
    receipt = gt_to_receipt(
        {
            "menu": [
                {"nm": "HAZELNUT CHOCO MT (R)", "cnt": "1", "price": "24,000", "sub": {"nm": "PEARL (R)", "price": "4,000"}},
                {"nm": "LEMONADE22OZ", "cnt": "1", "price": "26,000", "sub": {"price": "26,000"}},
                {"nm": "RedVelvet", "cnt": "1", "price": "280,000", "sub": [{"nm": "Free Candle", "cnt": ".5"}, {"nm": "Ice", "price": "0"}]},
            ]
        }
    )
    assert [item.name for item in receipt.items] == ["HAZELNUT CHOCO MT (R)", "PEARL (R)", "LEMONADE22OZ", "RedVelvet"]
    assert receipt.items[1].line_total == Decimal("4000")


def test_discount_is_stored_positive() -> None:
    receipt = gt_to_receipt(
        {"menu": {"nm": "Choco", "cnt": "4", "price": "63,636"}, "sub_total": {"discount_price": "-9,545"}}
    )
    assert receipt.totals.discount == Decimal("9545")


def test_item_level_discount_used_when_no_receipt_discount() -> None:
    receipt = gt_to_receipt({"menu": [{"nm": "A", "price": "10,000", "discountprice": "-2,000"}, {"nm": "B", "price": "5,000"}]})
    assert receipt.totals.discount == Decimal("2000")


def test_several_tax_values_are_summed_and_first_subtotal_used() -> None:
    receipt = gt_to_receipt(
        {"menu": {"nm": "A", "price": "1,000"}, "sub_total": {"tax_price": ["6,818", "0"], "subtotal_price": ["46.636", "46.636"]}}
    )
    assert receipt.totals.tax == Decimal("6818")
    assert receipt.totals.subtotal == Decimal("46636")


def test_name_fragments_are_joined() -> None:
    receipt = gt_to_receipt({"menu": {"nm": ["-", "Gyro Platter Regular"], "price": "70,000"}})
    assert receipt.items[0].name == "Gyro Platter Regular"


def test_load_split_reads_labels(tmp_path: Path) -> None:
    folder = tmp_path / "validation"
    folder.mkdir()
    record = {"id": "000", "file": "000.jpg", "gt_parse": {"menu": {"nm": "TEA", "price": "5,000"}, "total": {"total_price": "5,000"}}}
    (folder / "labels.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
    samples = load_split("validation", root=tmp_path)
    assert len(samples) == 1
    assert samples[0].image_path == folder / "000.jpg"
    assert samples[0].receipt.totals.total == Decimal("5000")


def test_load_split_missing_split(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="eval.cord.download"):
        load_split("test", root=tmp_path)
