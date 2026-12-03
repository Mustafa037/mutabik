"""CORD v2 benchmark: methods A-D on one split, scored against the gold labels.

Usage (from ``backend/``)::

    python -m eval.cord.download                      # once: images + labels
    python -m eval.cord.ocr                           # once: OCR text for A, B, D (CPU, ~15 min)
    python -m eval.cord --methods A,B,C,D --split validation --limit 5
    python -m eval.cord --methods A,B,C,D --split test
    python -m eval.cord.table --split test            # Markdown table from the results

Methods: ``A`` PaddleOCR + parser (no LLM), ``B`` OCR text -> Gemini, ``C`` image -> Gemini,
``D`` image + OCR text -> Gemini, ``B-open`` OCR text -> an open-weights model (``OPEN_MODEL``,
default Gemma 4 on the same Gemini API key), ``B-groq`` OCR text -> Groq (``GROQ_MODEL``).
Every answer is checked by the same rules (:func:`eval.cord.cord_rules`); a failing answer is retried once
with the violations, then marked suspicious.

Results go to ``eval/results/cord_<split>_<method>.json`` (``..._first<N>.json`` with ``--limit``).
The run is resumable: every LLM answer is cached on disk, so a run stopped by the daily quota
(exit code 3) continues where it stopped when started again; finished calls are not repeated.
``--offline`` answers from the cache only (CI).
"""

import argparse
import dataclasses
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Final, Optional

from app.schemas.itemized import ItemizedReceipt, Totals
from app.services.llm_client import CacheMiss, LLMClient, LLMConfig, LLMError, QuotaExhausted, load_env
from app.services.llm_extract import METHODS, extract
from eval.cord import BACKEND_DIR, DATA_DIR, SPLITS, cord_rules
from eval.cord.loader import CordSample, load_split
from eval.cord.metrics import score_receipt, summarize
from eval.cord.ocr import load_ocr

RESULTS_DIR: Final[Path] = BACKEND_DIR / "eval" / "results"
PRICES_FILE: Final[Path] = Path(__file__).resolve().parent / "prices.json"
#: method -> (LLM method, provider, model env variable or None for the provider default); A: no LLM.
METHOD_SPECS: Final[dict[str, Optional[tuple[str, str, Optional[str]]]]] = {
    "A": None,
    "B": ("B", "gemini", None),
    "C": ("C", "gemini", None),
    "D": ("D", "gemini", None),
    "B-open": ("B", "gemini", "OPEN_MODEL"),
    "B-groq": ("B", "groq", None),
}
DEFAULT_OPEN_MODEL: Final[str] = "gemma-4-26b-a4b-it"
MAX_CONSECUTIVE_ERRORS: Final[int] = 3
EXIT_INCOMPLETE: Final[int] = 3


class Incomplete(Exception):
    """The run had to stop early (daily quota, or a cache miss in offline mode)."""


def _decimal_text(value: Optional[str]) -> Optional[str]:
    return value if value not in (None, "") else None


def method_a(ocr: dict[str, Any]) -> tuple[ItemizedReceipt, float]:
    """Method A: the production pipeline's amounts as an :class:`ItemizedReceipt` (it reads no items)."""
    pipeline = ocr["pipeline"]
    parsed = pipeline["parsed"]
    totals = Totals(
        subtotal=_decimal_text(parsed.get("subtotal_amount")),
        tax=_decimal_text(parsed.get("tax_amount")),
        total=_decimal_text(parsed.get("total_amount")),
    )
    return ItemizedReceipt(items=[], totals=totals), float(pipeline.get("seconds", 0.0))


def load_prices() -> dict[str, dict[str, float]]:
    """Paid-tier prices per model ($ per million tokens), used for the equivalent-cost column."""
    if not PRICES_FILE.is_file():
        return {}
    return json.loads(PRICES_FILE.read_text(encoding="utf-8")).get("models", {})


def run_one(name: str, sample: CordSample, client: LLMClient, data_dir: Path) -> dict[str, Any]:
    """Run method ``name`` on one receipt and score it; returns the per-receipt record.

    Raises:
        Incomplete: Daily quota used up, or an offline cache miss.
        LLMError: Any other failed call (the caller counts them).
    """
    ocr = load_ocr(sample, data_dir)
    spec = METHOD_SPECS[name]
    gold_consistent = not cord_rules(sample.receipt)
    if spec is None:
        if ocr is None:
            return {"id": sample.id, "skipped": "no OCR cache; run python -m eval.cord.ocr"}
        receipt, seconds = method_a(ocr)
        violations = cord_rules(receipt)
        record: dict[str, Any] = {
            "id": sample.id,
            "method": name,
            "receipt": receipt.model_dump(mode="json"),
            "suspicious": bool(violations),
            "violations": [{"kind": v.kind.value, "message": v.message} for v in violations],
            "seconds": round(seconds, 3),
            "calls": 0,
            "prompt_tokens": 0,
            "output_tokens": 0,
        }
    else:
        method, provider, model_env = spec
        model = (os.environ.get(model_env) or DEFAULT_OPEN_MODEL) if model_env else None
        needs_image, needs_text = METHODS[method]
        if needs_text and ocr is None:
            return {"id": sample.id, "skipped": "no OCR cache; run python -m eval.cord.ocr"}
        try:
            result = extract(
                method,
                client,
                image=sample.image_path.read_bytes() if needs_image else None,
                ocr_text=ocr["text"] if needs_text else None,
                provider=provider,
                model=model,
                rules=cord_rules,
            )
        except (QuotaExhausted, CacheMiss) as exc:
            raise Incomplete(str(exc)) from exc
        receipt = result.receipt
        record = {"id": sample.id, **result.to_record()}
        ocr_seconds = float(ocr.get("seconds", 0.0)) if needs_text and ocr else 0.0
        record["seconds"] = round(ocr_seconds + result.latency_ms / 1000, 3)
        record["calls"] = len(result.calls)
    record["gold_consistent"] = gold_consistent
    record["score"] = score_receipt(
        ItemizedReceipt.model_validate(record["receipt"]) if record["receipt"] else None,
        sample.receipt,
        with_items=spec is not None,
    )
    return record


def run_method(name: str, samples: list[CordSample], client: LLMClient, data_dir: Path) -> tuple[list[dict[str, Any]], Optional[str]]:
    """All receipts for one method; returns the records and the reason the run stopped early, if it did."""
    records: list[dict[str, Any]] = []
    errors_in_a_row = 0
    for index, sample in enumerate(samples, 1):
        try:
            record = run_one(name, sample, client, data_dir)
            errors_in_a_row = 0
        except Incomplete as exc:
            return records, str(exc)
        except LLMError as exc:
            errors_in_a_row += 1
            print(f"  ! [{name}] {sample.split}/{sample.id}: {exc}", flush=True)
            if errors_in_a_row >= MAX_CONSECUTIVE_ERRORS:
                return records, f"{MAX_CONSECUTIVE_ERRORS} errors in a row, last: {exc}"
            continue
        records.append(record)
        if "skipped" in record:
            print(f"  - [{name}] {sample.split}/{sample.id}: skipped ({record['skipped']})", flush=True)
            continue
        state = "SUSPICIOUS" if record["suspicious"] else "ok"
        wrong = ",".join(record["score"]["wrong"]) or "-"
        print(
            f"  [{name}] {index}/{len(samples)} {sample.split}/{sample.id}: {state:10} wrong={wrong:14} "
            f"calls={record['calls']} {record['seconds']:.1f}s",
            flush=True,
        )
    return records, None


def write_results(
    name: str, split: str, limit: Optional[int], records: list[dict[str, Any]], total: int, stopped: Optional[str], out_dir: Path
) -> Path:
    """Write ``cord_<split>_<method>[_first<N>].json`` with the summary and every record."""
    spec = METHOD_SPECS[name]
    models = sorted({r.get("model") for r in records if r.get("model")})
    prices = load_prices().get(models[0]) if models else None
    payload = {
        "split": split,
        "method": name,
        "provider": spec[1] if spec else None,
        "models": models,
        "complete": stopped is None and len(records) == total,
        "stopped": stopped,
        "n_total": total,
        "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rules": "item rules, tolerance 0.02, tax-included accepted, cash rounding 100/500 IDR",
        "metrics": summarize([r for r in records if "skipped" not in r], prices),
        "receipts": records,
    }
    suffix = f"_first{limit}" if limit else ""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"cord_{split}_{name}{suffix}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def _pct(value: Optional[float]) -> str:
    return "-" if value is None else f"{100 * value:.1f}%"


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--methods", default="A,B,C,D", help="comma separated: " + ",".join(METHOD_SPECS))
    parser.add_argument("--split", choices=SPLITS, default="validation")
    parser.add_argument("--limit", type=int, help="only the first N receipts")
    parser.add_argument("--offline", action="store_true", help="answer from the LLM cache only")
    parser.add_argument("--data-dir", type=Path, default=DATA_DIR, help="CORD data root (labels, images, ocr/)")
    parser.add_argument("--cache-dir", type=Path, help="LLM cache folder (default: LLM_CACHE_DIR or data/llm_cache)")
    parser.add_argument("--out-dir", type=Path, default=RESULTS_DIR)
    args = parser.parse_args()

    methods = [m.strip() for m in args.methods.split(",") if m.strip()]
    unknown = [m for m in methods if m not in METHOD_SPECS]
    if unknown:
        parser.error(f"unknown method(s): {', '.join(unknown)}")
    load_env()
    config = LLMConfig.from_env()
    overrides: dict[str, Any] = {}
    if args.offline:
        overrides["offline"] = True
    if args.cache_dir:
        overrides["cache_dir"] = args.cache_dir
    client = LLMClient(dataclasses.replace(config, **overrides))

    samples = load_split(args.split, args.data_dir)
    if args.limit:
        samples = samples[: args.limit]
    incomplete = False
    for name in methods:
        print(f"== method {name} on {args.split} ({len(samples)} receipts)", flush=True)
        records, stopped = run_method(name, samples, client, args.data_dir)
        path = write_results(name, args.split, args.limit, records, len(samples), stopped, args.out_dir)
        metrics = json.loads(path.read_text(encoding="utf-8"))["metrics"]
        items = metrics["items"]["f1"] if metrics["items"] else None
        print(
            f"   {name}: totals F1 {_pct(metrics['totals']['micro']['f1'])}, item F1 {_pct(items)}, "
            f"suspicious P {_pct(metrics['suspicious']['precision'])} R {_pct(metrics['suspicious']['recall'])}, "
            f"silent errors {len(metrics['suspicious']['silent_errors'])} -> {path.name}",
            flush=True,
        )
        if stopped:
            incomplete = True
            print(f"   stopped early: {stopped}", flush=True)
            if "quota" in stopped.lower():
                print("   Daily quota is used up: run the same command again after it resets (11:00 Istanbul).")
                break
    print(f"LLM requests sent this run: {client.api_calls}")
    if incomplete:
        sys.exit(EXIT_INCOMPLETE)


if __name__ == "__main__":
    main()
