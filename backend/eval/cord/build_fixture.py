"""Copy a few CORD receipts with their OCR text and cached LLM answers into ``eval/cord/fixture``.

The fixture lets CI and the app's LLM page run without the dataset download, without OCR and
without an API key (usage from ``backend/``)::

    python -m eval.cord.build_fixture --split test --limit 20
    python -m eval.cord --methods A,B,C,D --split test --data-dir eval/cord/fixture \\
        --cache-dir eval/cord/fixture/llm_cache --offline --out-dir <somewhere>

It never calls an API: answers are read from the LLM cache (offline). A method whose answers are
not all cached is left out and reported.
"""

import argparse
import dataclasses
import json
import shutil
from pathlib import Path
from typing import Final

from app.services.llm_client import LLMClient, LLMConfig, LLMRequest, LLMResponse, load_env
from eval.cord import DATA_DIR, SPLITS
from eval.cord.__main__ import METHOD_SPECS, Incomplete, run_one
from eval.cord.loader import load_split
from eval.cord.ocr import load_ocr, ocr_path

FIXTURE_DIR: Final[Path] = Path(__file__).resolve().parent / "fixture"
README: Final[str] = """# CORD fixture

{count} receipts of the CORD v2 `{split}` split for the CI smoke job and the app's LLM page
(`python -m eval.cord.build_fixture --split {split} --limit {count}`; do not edit by hand).

- `{split}/`: images and gold labels from https://huggingface.co/datasets/naver-clova-ix/cord-v2,
  CC-BY-4.0 (Park et al., "CORD: A Consolidated Receipt Dataset for Post-OCR Parsing", 2019).
- `ocr/`: PaddleOCR text (methods B and D) and the production pipeline's reading (method A).
- `llm_cache/`: the cached model answers of the benchmark runs ({methods}).
"""


class Recorder:
    """Wraps an offline client and remembers which cache entries were read."""

    def __init__(self, client: LLMClient) -> None:
        self.client = client
        self.keys: list[str] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Answer from the cache (offline) and note the entry."""
        response = self.client.generate(request)
        self.keys.append(response.key)
        return response


def main() -> None:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--split", choices=SPLITS, default="test")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--methods", default="B,C,D,B-open", help="LLM methods whose cached answers are copied")
    parser.add_argument("--out", type=Path, default=FIXTURE_DIR)
    args = parser.parse_args()

    load_env()  # model names only; offline, so no key is used
    config = dataclasses.replace(LLMConfig.from_env(), offline=True)
    samples = load_split(args.split)[: args.limit]
    for folder in (args.out / args.split, args.out / "ocr", args.out / "llm_cache"):
        shutil.rmtree(folder, ignore_errors=True)  # generated content only: rebuilt below
    (args.out / args.split).mkdir(parents=True)
    (args.out / "llm_cache").mkdir()

    labels = []
    for sample in samples:
        if load_ocr(sample) is None:
            raise SystemExit(f"No OCR cache for {sample.split}/{sample.id}: run python -m eval.cord.ocr first.")
        shutil.copy2(sample.image_path, args.out / args.split / sample.image_path.name)
        target = ocr_path(sample, args.out)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ocr_path(sample), target)
        labels.append({"id": sample.id, "file": sample.image_path.name, "gt_parse": sample.gt_parse})
    (args.out / args.split / "labels.jsonl").write_text(
        "".join(json.dumps(label, ensure_ascii=False) + "\n" for label in labels), encoding="utf-8"
    )

    keys: set[str] = set()
    copied: list[str] = []
    for name in (m.strip() for m in args.methods.split(",") if m.strip()):
        if METHOD_SPECS.get(name) is None:
            raise SystemExit(f"{name!r} is not an LLM method ({', '.join(m for m, s in METHOD_SPECS.items() if s)}).")
        recorder = Recorder(LLMClient(config))
        try:
            for sample in samples:
                run_one(name, sample, recorder, DATA_DIR)  # type: ignore[arg-type]  # duck-typed client
        except Incomplete as exc:
            print(f"- {name}: left out, not every answer is cached ({exc})")
            continue
        keys.update(recorder.keys)
        copied.append(name)
        print(f"+ {name}: {len(recorder.keys)} cached answers")
    for key in sorted(keys):
        shutil.copy2(config.cache_dir / f"{key}.json", args.out / "llm_cache" / f"{key}.json")
    readme = README.format(count=len(samples), split=args.split, methods=", ".join(copied) or "none")
    (args.out / "README.md").write_text(readme, encoding="utf-8")
    print(f"{len(samples)} receipts, {len(keys)} cached answers -> {args.out}")


if __name__ == "__main__":
    main()
