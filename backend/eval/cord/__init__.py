"""CORD v2 benchmark: line-item extraction methods A-D checked by the same deterministic rules.

Data: https://huggingface.co/datasets/naver-clova-ix/cord-v2 (Indonesian receipts, CC-BY-4.0).
Downloaded files live under ``backend/data/cord/`` (git-ignored); see :mod:`eval.cord.download`.
"""

from decimal import Decimal
from pathlib import Path
from typing import Final

from app.schemas.itemized import ItemizedReceipt
from app.services.item_rules import Violation, check_receipt

#: ``backend/`` (this file is ``backend/eval/cord/__init__.py``).
BACKEND_DIR: Final[Path] = Path(__file__).resolve().parents[2]
#: Root of the downloaded splits: ``<DATA_DIR>/<split>/labels.jsonl`` + images.
DATA_DIR: Final[Path] = BACKEND_DIR / "data" / "cord"
SPLITS: Final[tuple[str, ...]] = ("validation", "test")
#: Cash-rounding steps of Indonesian receipts (*pembulatan*). Chosen from the gold labels:
#: 7 of 200 correct receipts print a total rounded to 100 or 500 rupiah
#: (``python -m eval.cord.rules_report``).
ROUNDING_UNITS: Final[tuple[Decimal, ...]] = (Decimal(100), Decimal(500))


def cord_rules(receipt: ItemizedReceipt) -> list[Violation]:
    """The item rules as used on CORD: tolerance 0.02, tax-included accepted, cash rounding."""
    return check_receipt(receipt, rounding_units=ROUNDING_UNITS)
