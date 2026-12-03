"""Download CORD v2 splits (images + ground truth) from Hugging Face.

Usage (from ``backend/``)::

    python -m eval.cord.download                  # validation + test
    python -m eval.cord.download --split test

The rows are read through the Hugging Face datasets-server JSON API, so no extra package
(``datasets`` / ``pyarrow``) is needed. Images are the server's renditions at the original
resolution. Re-running skips images that already exist.

Layout::

    data/cord/<split>/<row>.jpg
    data/cord/<split>/labels.jsonl      one {"id", "file", "gt_parse"} object per line

After downloading, the field names found in ``gt_parse`` are counted and printed, so the
loader's mapping can be checked against the data instead of documentation.
"""

import argparse
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from typing import Any, Final, Iterable, Optional

from eval.cord import DATA_DIR, SPLITS

ROWS_URL: Final[str] = "https://datasets-server.huggingface.co/rows"
DATASET: Final[str] = "naver-clova-ix/cord-v2"
PAGE_SIZE: Final[int] = 25  # the API caps how many parquet bytes one page may scan (100 rows fail)
USER_AGENT: Final[str] = "cord-eval-downloader/1.0"
TIMEOUT_S: Final[float] = 60.0
RETRIES: Final[int] = 4


def _get(url: str) -> bytes:
    """GET ``url`` with a few retries (exponential back-off on network errors and 429/5xx).

    Raises:
        RuntimeError: When every attempt failed.
    """
    last_error: Optional[Exception] = None
    for attempt in range(RETRIES):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code != 429 and exc.code < 500:
                break  # a 4xx other than 429 will not get better by retrying
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last_error = exc
        time.sleep(2**attempt)
    raise RuntimeError(f"GET failed: {url.split('?')[0]} ({last_error})")


def _image_extension(data: bytes) -> str:
    """``.jpg`` / ``.png`` / ``.webp`` from the magic bytes (the server sends octet-stream)."""
    if data.startswith(b"\xff\xd8"):
        return ".jpg"
    if data.startswith(b"\x89PNG"):
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    raise ValueError("unknown image format")


def fetch_rows(split: str) -> list[dict[str, Any]]:
    """All rows of ``split`` as returned by the datasets-server (image URLs expire, use them soon)."""
    rows: list[dict[str, Any]] = []
    offset = 0
    while True:
        query = urllib.parse.urlencode(
            {"dataset": DATASET, "config": "default", "split": split, "offset": offset, "length": PAGE_SIZE}
        )
        page = json.loads(_get(f"{ROWS_URL}?{query}"))
        batch = page.get("rows", [])
        rows.extend(batch)
        offset += len(batch)
        if not batch or offset >= int(page.get("num_rows_total", 0)):
            return rows


def download_split(split: str, root: Path = DATA_DIR) -> Path:
    """Download one split into ``root/<split>`` and write ``labels.jsonl`` (the ground truth is re-read each run).

    Returns:
        Path of the written ``labels.jsonl``.
    """
    target = root / split
    target.mkdir(parents=True, exist_ok=True)
    rows = fetch_rows(split)
    records: list[dict[str, Any]] = []
    for entry in rows:
        index = int(entry["row_idx"])
        row = entry["row"]
        stem = f"{index:03d}"
        existing = sorted(target.glob(f"{stem}.*"))
        existing = [path for path in existing if path.suffix in (".jpg", ".png", ".webp")]
        if existing:
            file_name = existing[0].name
        else:
            data = _get(row["image"]["src"])
            file_name = stem + _image_extension(data)
            (target / file_name).write_bytes(data)
        ground_truth = json.loads(row["ground_truth"])
        records.append({"id": stem, "file": file_name, "gt_parse": ground_truth["gt_parse"]})
    labels = target / "labels.jsonl"
    labels.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")
    print(f"{split}: {len(records)} receipts -> {target}")
    return labels


def _as_list(value: Any) -> list[Any]:
    """CORD stores a single entry as a dict and several as a list."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def field_census(gt_parses: Iterable[dict[str, Any]]) -> dict[str, Counter[str]]:
    """Count the keys used in every part of ``gt_parse`` (top level, menu, sub, sub_total, total...)."""
    census: dict[str, Counter[str]] = {}

    def count(section: str, mapping: Any) -> None:
        if isinstance(mapping, dict):
            census.setdefault(section, Counter()).update(mapping.keys())

    for gt in gt_parses:
        count("gt_parse", gt)
        for section in ("menu", "void_menu"):
            for item in _as_list(gt.get(section)):
                count(section, item)
                for sub in _as_list(item.get("sub") if isinstance(item, dict) else None):
                    count(f"{section}.sub", sub)
        for section in ("sub_total", "total"):
            for block in _as_list(gt.get(section)):
                count(section, block)
    return census


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", nargs="+", choices=SPLITS, default=list(SPLITS))
    parser.add_argument("--root", type=Path, default=DATA_DIR, help="download folder (default: data/cord)")
    args = parser.parse_args()

    gts: list[dict[str, Any]] = []
    for split in args.split:
        labels = download_split(split, args.root)
        gts += [json.loads(line)["gt_parse"] for line in labels.read_text(encoding="utf-8").splitlines() if line]
    print("\nField names in gt_parse (receipts or entries using them):")
    for section, counter in field_census(gts).items():
        print(f"  {section}: " + ", ".join(f"{key}={n}" for key, n in counter.most_common()))


if __name__ == "__main__":
    main()
