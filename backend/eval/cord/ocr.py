"""Run OCR once per CORD image and cache what methods A, B and D need.

Usage (from ``backend/``)::

    python -m eval.cord.ocr                       # validation + test
    python -m eval.cord.ocr --split validation --limit 5

``data/cord/ocr/<split>/<id>.json`` holds two readings:

* ``text`` / ``seconds`` - PaddleOCR on the original image: the input of methods B and D
  ("PaddleOCR text -> LLM"). CORD images are upright receipt crops, so no warp or rotation.
* ``pipeline`` - the full production pipeline the API uses (pre-process -> PaddleOCR -> parse ->
  orientation recovery, as :func:`eval.evaluate.read_image`): method A. It was built for phone
  photos of Turkish / English receipts; on CORD its rotation heuristic fires on about a fifth of
  the (upright) images because the parser finds no total, which is why B and D do not use it.

Existing files are completed, not recomputed, so an interrupted run continues where it stopped.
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
from app.services.preprocessor import decode_image, preprocess_receipt
from eval.cord import DATA_DIR, SPLITS
from eval.cord.loader import CordSample, load_split

__all__ = ["ocr_path", "load_ocr", "read_pipeline", "read_raw", "main"]

_PIPELINE_KEYS = ("text", "mean_confidence", "rotation", "parsed", "seconds")


def ocr_path(sample: CordSample, root: Path = DATA_DIR) -> Path:
    """Where the cached OCR result of ``sample`` lives."""
    return root / "ocr" / sample.split / f"{sample.id}.json"


def load_ocr(sample: CordSample, root: Path = DATA_DIR) -> Optional[dict[str, Any]]:
    """Cached OCR result of ``sample`` (``None`` until :func:`main` has processed it completely)."""
    path = ocr_path(sample, root)
    if not path.is_file():
        return None
    record = json.loads(path.read_text(encoding="utf-8"))
    return record if "pipeline" in record else None


def _amount(value: Any) -> Optional[str]:
    """``Decimal`` -> plain string for JSON (``None`` stays ``None``)."""
    return None if value is None else f"{value:.2f}"


async def read_pipeline(image_bytes: bytes) -> dict[str, Any]:
    """Production pipeline (method A): text, rotation, parsed amounts and time."""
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


async def read_raw(image_bytes: bytes) -> dict[str, Any]:
    """PaddleOCR on the original image (methods B and D): text in reading order and time."""
    started = time.perf_counter()
    image = await asyncio.to_thread(decode_image, image_bytes)
    ocr = await get_ocr_engine().recognize_async(image)
    return {
        "text": ocr.text,
        "mean_confidence": round(ocr.mean_confidence, 4),
        "seconds": round(time.perf_counter() - started, 3),
    }


async def _complete(sample: CordSample, root: Path) -> Optional[dict[str, Any]]:
    """Add whatever reading is missing from the cached record; ``None`` when nothing was missing."""
    path = ocr_path(sample, root)
    record: dict[str, Any] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"id": sample.id}
    if "pipeline" not in record and "parsed" in record:  # first version of this cache: pipeline only
        record = {"id": sample.id, "pipeline": {key: record.get(key) for key in _PIPELINE_KEYS}}
    elif "pipeline" in record and "text" in record:
        return None
    image_bytes = sample.image_path.read_bytes()
    if "pipeline" not in record:
        record["pipeline"] = await read_pipeline(image_bytes)
    record.update(await read_raw(image_bytes))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    return record


async def _run(samples: list[CordSample], root: Path) -> None:
    """Complete the cache for every sample (one unreadable image does not stop the run)."""
    for index, sample in enumerate(samples, 1):
        try:
            record = await _complete(sample, root)
        except Exception as exc:  # keep going; the receipt is reported as skipped later
            print(f"! {sample.split}/{sample.id}: {exc}", flush=True)
            continue
        if record is not None:
            print(f"[{index}/{len(samples)}] {sample.split}/{sample.id}: {record['seconds']:.1f} s", flush=True)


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
