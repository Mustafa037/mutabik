# CORD fixture

20 receipts of the CORD v2 `test` split for the CI smoke job and the app's LLM page
(`python -m eval.cord.build_fixture --split test --limit 20`; do not edit by hand).

- `test/`: images and gold labels from https://huggingface.co/datasets/naver-clova-ix/cord-v2,
  CC-BY-4.0 (Park et al., "CORD: A Consolidated Receipt Dataset for Post-OCR Parsing", 2019).
- `ocr/`: PaddleOCR text (methods B and D) and the production pipeline's reading (method A).
- `llm_cache/`: the cached model answers of the benchmark runs (B, C, D).
