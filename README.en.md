# Mutabık

[Türkçe](README.md) · **English**

**A receipt reader that checks what it reads.** A local OCR pipeline (OpenCV + PaddleOCR on CPU) reads totals from Turkish and English receipt photos and checks them with two rules: **subtotal + VAT = total** and **cash − change = total**. A receipt that doesn't add up is flagged as suspicious with the reason, instead of being saved silently. An optional LLM layer also extracts line items and passes them through the same kind of rules.

*The model proposes, the rules decide.*

![Reconciliation result and correction form](docs/screenshots/masaustu-sonuc.png)

## Results: line-item extraction on CORD v2

100 receipts from the CORD v2 test split (Indonesian receipts; not a claim about Turkish receipts). The prompt was tuned on the first 30 validation receipts; the test split was run once.

| Method | Model | Total F1 | Item F1 | Correct receipts | Silent errors | s / receipt | $ / 1,000 receipts* |
|---|---|---|---|---|---|---|---|
| A: PaddleOCR + parser, no LLM | — | 1.8% | — | 1.1% | 0 | 7.1 | — |
| B: OCR text → LLM | gemini-3.1-flash-lite | 90.6% | 80.7% | 84.9% | 5 | 11.0 | 0.54 |
| C: image → VLM | gemini-3.1-flash-lite | **96.0%** | **94.4%** | **97.8%** | 2 | 21.1 | 0.70 |
| D: image + OCR text → VLM | gemini-3.1-flash-lite | 93.8% | 93.7% | **97.8%** | 2 | 7.7 | 0.72 |
| B-open: OCR text → open-weights LLM | gemma-4-26b-a4b-it | 63.5% | 44.6% | 48.4% | 8 | 19.9 | — |

- *Correct receipts* is computed on the 93 receipts whose own labels pass the rules.
- *Silent errors* are wrong answers that were not flagged.
- *s / receipt*: OCR time on a laptop CPU plus LLM call latency (free tier, varies with load).
- \* Paid-tier equivalent computed from token counts; all runs used the free tier.

**What the rules catch.** When the model only sees OCR text, the rules catch most arithmetic-breaking errors: 9 of B's 14 wrong receipts with no false alarms, and 40 of the open-weights model's 48. The remaining errors in C and D are scale errors (a `.` thousands separator read as a decimal point): every amount shrinks by the same factor, so all totals still add up and nothing is flagged.

Full method, rules, error analysis and limits (in Turkish): [`docs/CORD_KIYASI.md`](docs/CORD_KIYASI.md)

## How it works

```mermaid
flowchart LR
    A[Receipt photo] --> B[OpenCV preprocessing]
    B --> C[PaddleOCR]
    C --> D[Parser]
    D --> E{Reconciliation}
    E -->|adds up| F[Reconciled]
    E -->|does not add up / missing| G[Suspicious + reason]
    F --> H[(SQLite)]
    G --> H
    G -.->|user corrects| E
```

1. **Preprocessing:** find the paper edges, correct perspective, boost contrast; try 4 orientations if the photo is rotated.
2. **OCR:** PaddleOCR returns each line with a box and confidence.
3. **Parsing:** rules and line layout find merchant, date, subtotal, VAT, total, VAT rate and payment.
4. **Reconciliation:** check `subtotal + VAT = total`; if no subtotal is printed, derive it from the VAT line independently of the total. The second check is payment (`cash − change = total`), which catches errors like `*94,00` read as `494,00`.

LLM path: the model returns JSON constrained by a schema (items, totals); deterministic rules check `qty × unit price = line total` and `Σ lines − discount + service + tax = total`. A failing answer is re-prompted once with the violations; if it still fails, the receipt is flagged.

## Run

```bash
docker compose up --build
```

UI: http://localhost:8501 · API docs: http://localhost:8000/docs

## Tests

367 tests (278 backend, 89 frontend). Backend tests use a fake OCR engine; database, preprocessing and HTTP layers are real. LLM calls use a fake client and never hit the network. CI also re-runs a 20-receipt slice of the CORD benchmark offline from cached answers.

## Tech

Python 3.11 · FastAPI · SQLAlchemy 2 (async) + SQLite · Pydantic v2 · OpenCV · PaddleOCR · Gemini API + Gemma 4 · Streamlit · pytest · Docker Compose · GitHub Actions

## License

[MIT](LICENSE)
