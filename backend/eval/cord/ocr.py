"""Run the production OCR pipeline once per CORD image and cache what methods A, B and D need.

Usage (from ``backend/``)::

    python -m eval.cord.ocr                       # validation + test
    python -m eval.cord.ocr --split validation --limit 5

For every receipt ``data/cord/ocr/<split>/<id>.json`` holds the OCR text in reading order (the
input of methods B and D), the fields the existing parser found (method A) and the time the
pipeline took. Existing files are skipped, so an interrupted run continues where it stopped.

The pipeline is the one the API uses: pre-process -> PaddleOCR -> parse -> orientation recovery
(the same steps as :func:`eval.evaluate.read_image`).
"""

import argparse
import asyncio
import json
import time
from pathlib import Path
from typing import Any, Optional

from app.services.ocr_engine import get_ocr_engine
from app.services.orientation import needs_rotation_check, recover_orientation
from app.services.parser import parse_receipt
from app.services.preprocessor import preprocess_receipt
from eval.cord import DATA_DIR, SPLITS
from eval.cord.loader import CordSample, load_split

__all__ = ["ocr_path", "load_ocr", "read_receipt", "main"]


def ocr_path(sample: CordSample, root: Path = DATA_DIR) -> Path:
    """Where the cached OCR result of ``sample`` lives."""
    return root / "ocr" / sample.split / f"{sample.id}.json"


def load_ocr(sample: CordSample, root: Path = DATA_DIR) -> Optional[dict[str, Any]]:
    """Cached OCR result of ``sample`` (``None`` when :func:`main` has not processed it yet)."""
    path = ocr_path(sample, root)
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _amount(value: Any) -> Optional[str]:
    """``Decimal`` -> plain string for JSON (``None`` stays ``None``)."""
    return None if value is None else f"{value:.2f}"


async def read_receipt(image_bytes: bytes) -> dict[str, Any]:
    """OCR + parse one image the way the API does; returns the JSON-ready record (without id)."""
    started = time.perf_counter()
    engine = get_ocr_engine()
    pre = await asyncio.to_thread(preprocess_receipt, image_bytes)
    ocr = await engine.recognize_async(pre.enhanced)
    parsed = parse_receipt(ocr)
    rotation: Optional[str] = None
    if needs_rotation_check(parsed):
        better = await recover_orientation(engine, pre.enhanced, pre.warped, ocr, parsed)
        ocr, parsed, rotation = better.ocr, better.parsed, better.rotation
    return {
        "text": ocr.text,
        "mean_confidence": round(ocr.mean_confidence, 4),
        "rotation": rotation,
        "parsed": {
            "subtotal_amount": _amount(parsed.subtotal_amount),
            "tax_amount": _amount(parsed.tax_amount),
            "total_amount": _amount(parsed.total_amount),
            "paid_amount": _amount(parsed.paid_amount),
            "subtotal_derived": parsed.subtotal_derived,
            "tax_rates": [f"{rate:f}" for rate in parsed.tax_rates],
            "locale": parsed.locale.value,
        },
        "seconds": round(time.perf_counter() - started, 3),
    }


async def _run(samples: list[CordSample], root: Path) -> None:
    """Process every sample that has no cached result yet."""
    todo = [sample for sample in samples if not ocr_path(sample, root).is_file()]
    print(f"{len(samples) - len(todo)} cached, {len(todo)} to read")
    for index, sample in enumerate(todo, 1):
        try:
            record = {"id": sample.id, **await read_receipt(sample.image_path.read_bytes())}
        except Exception as exc:  # one unreadable image must not stop the run
            print(f"! {sample.split}/{sample.id}: {exc}")
            continue
        path = ocr_path(sample, root)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[{index}/{len(todo)}] {sample.split}/{sample.id}: {record['seconds']:.1f} s", flush=True)


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", nargs="+", choices=SPLITS, default=list(SPLITS))
    parser.add_argument("--limit", type=int, help="only the first N receipts of each split")
    args = parser.parse_args()

    samples: list[CordSample] = []
    for split in args.split:
        samples += load_split(split)[: args.limit] if args.limit else load_split(split)
    asyncio.run(_run(samples, DATA_DIR))


if __name__ == "__main__":
    main()
