"""CORD scoring: totals F1, item matching, suspicious precision / recall, silent errors."""

import pytest

from app.schemas.itemized import ItemizedReceipt, LineItem, Totals
from eval.cord.metrics import fold_discount_lines, normalize_name, score_receipt, summarize


def _receipt(items: list[tuple[str, int]], **totals: object) -> ItemizedReceipt:
    return ItemizedReceipt(items=[LineItem(name=n, line_total=a) for n, a in items], totals=Totals(**totals))


GOLD = _receipt([("REAL GANACHE", 16500), ("EGG TART", 13000)], tax=0, total=29500)


def test_normalize_name() -> None:
    assert normalize_name("  Kopi-Susu (L) ") == "kopi susu l"
    assert normalize_name("Çay Şekerli") == "cay sekerli"


def test_perfect_answer() -> None:
    score = score_receipt(_receipt([("Real Ganache", 16500), ("EGG TART", 13000)], total=29500), GOLD, with_items=True)
    assert score["wrong"] == []
    assert score["items"] == [2, 2, 2]
    assert score["fields"]["total"] == [1, 0, 0]
    assert score["fields"]["tax"] == [0, 0, 0]  # zero tax counts as not printed


def test_wrong_amount_and_typo_names() -> None:
    pred = _receipt([("REAL GANACH", 16500), ("EGG TRT", 31000)], total=47500)
    score = score_receipt(pred, GOLD, with_items=True)
    assert score["items"] == [1, 2, 2]  # typo still matches (>= 0.8); wrong amount does not
    assert score["fields"]["total"] == [0, 1, 1]
    assert score["wrong"] == ["total", "items"]


def test_name_similarity_threshold() -> None:
    pred = _receipt([("CHOCOLATE CAKE", 16500), ("EGG TART", 13000)], total=29500)
    score = score_receipt(pred, GOLD, with_items=True)
    assert score["items"] == [1, 2, 2]
    assert score["wrong"] == []  # names are not part of "wrong": no rule can see them


def test_lines_without_money_do_not_make_an_answer_wrong() -> None:
    pred = ItemizedReceipt(
        items=[*GOLD.items, LineItem(name="Free Candle", qty="0.5"), LineItem(name="Ice", line_total=0)],
        totals=Totals(total=29500),
    )
    score = score_receipt(pred, GOLD, with_items=True)
    assert score["wrong"] == [] and score["items"] == [2, 4, 2]  # still two extra lines for Item F1


def test_missing_answer_and_method_without_items() -> None:
    score = score_receipt(None, GOLD, with_items=True)
    assert score["items"] == [0, 0, 2] and "total" in score["wrong"] and "items" in score["wrong"]
    score_a = score_receipt(_receipt([], total=29500), GOLD, with_items=False)
    assert score_a["items"] is None and score_a["wrong"] == []


def test_discount_line_and_discount_field_score_the_same() -> None:
    gold = _receipt([("Sliders", 113636), ("Discount BCA 15%", -34363)], total=79273)
    folded = fold_discount_lines(gold)
    assert folded is not None and [i.name for i in folded.items] == ["Sliders"]
    assert folded.totals.discount == 34363
    pred = _receipt([("Sliders", 113636)], discount=34363, total=79273)
    score = score_receipt(pred, gold, with_items=True)
    assert score["wrong"] == [] and score["items"] == [1, 1, 1]
    double = _receipt([("Sliders", 113636), ("Discount BCA 15%", -34363)], discount=34363, total=79273)
    assert score_receipt(double, gold, with_items=True)["wrong"] == ["discount"]  # counted twice
    assert fold_discount_lines(GOLD) is GOLD and fold_discount_lines(None) is None


def _record(rid: str, wrong: list[str], suspicious: bool, consistent: bool = True) -> dict:
    fields = {name: [0, 0, 0] for name in ("subtotal", "discount", "service", "tax", "total")}
    fields["total"] = [0, 1, 1] if "total" in wrong else [1, 0, 0]
    return {
        "id": rid,
        "score": {"fields": fields, "items": [1, 1, 2], "wrong": wrong},
        "suspicious": suspicious,
        "gold_consistent": consistent,
        "seconds": 2.0,
        "prompt_tokens": 1000,
        "output_tokens": 200,
        "calls": 1,
    }


def test_summary_counts_flag_quality_and_cost() -> None:
    records = [
        _record("a", [], False),
        _record("b", ["total"], True),  # caught
        _record("c", ["total"], False),  # silent error
        _record("d", [], True),  # false alarm
        _record("e", ["total"], False, consistent=False),  # gold breaks the rules: not judged
    ]
    summary = summarize(records, {"input": 0.25, "output": 1.5})
    flag = summary["suspicious"]
    assert (flag["judged"], flag["wrong"], flag["flagged"]) == (4, 2, 2)
    assert flag["precision"] == pytest.approx(0.5) and flag["recall"] == pytest.approx(0.5)
    assert flag["silent_errors"] == ["c"]
    assert summary["accuracy"] == pytest.approx(0.5)
    assert summary["items"]["precision"] == pytest.approx(1.0) and summary["items"]["recall"] == pytest.approx(0.5)
    assert summary["totals"]["fields"]["total"]["f1"] == pytest.approx(2 / 5)
    assert summary["cost_per_receipt_usd"] == pytest.approx((1000 * 0.25 + 200 * 1.5) / 1e6)
    assert summary["seconds_per_receipt"] == pytest.approx(2.0)


def test_summary_without_items_or_prices() -> None:
    record = _record("a", [], False)
    record["score"]["items"] = None
    summary = summarize([record])
    assert summary["items"] is None and summary["cost_per_receipt_usd"] is None
