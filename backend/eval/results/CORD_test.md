| Method | Model | Totals F1 | Item F1 | Correct receipts | Suspicious precision / recall | Silent errors | s / receipt | Tokens / receipt | $ / 1k receipts* |
|---|---|---|---|---|---|---|---|---|---|
| **A** PaddleOCR + parser, no LLM | — | 1.8% | — | 1.1% | 98.9% / 100.0% | 0 | 7.1 | — | — |
| **B** OCR text → LLM (partial: 35/100) | gemini-3.1-flash-lite | 87.3% | 82.1% | 78.1% | 100.0% / 57.1% | 3 | 13.5 | 991 | 0.57 |
| **C** image → LLM | gemini-3.1-flash-lite | 96.0% | 94.4% | 97.8% | — / 0.0% | 2 | 21.1 | 1,711 | 0.70 |
| **D** image + OCR text → LLM | gemini-3.1-flash-lite | 93.8% | 93.7% | 97.8% | — / 0.0% | 2 | 7.7 | 1,834 | 0.72 |

CORD v2 `test` split, 100 receipts. Every answer is checked by the same rules (item rules, tolerance 0.02, tax-included accepted, cash rounding 100/500 IDR); a failing answer is retried once with the violations, then flagged as suspicious.

- *Correct receipts* and *suspicious precision / recall* use the 93 receipts whose gold labels pass the rules themselves. A receipt is wrong when total, tax, service, discount or the line amounts differ from the gold label (item names are scored only in Item F1).
- *Silent errors*: wrong answers that were not flagged.
- *s / receipt*: OCR time on a laptop CPU plus the latency of the LLM calls that answered (rate-limit and retry waits excluded); free-tier latency varies with load.
- \* Paid-tier equivalent from token counts (`eval/cord/prices.json`); the runs used the free tier. A has no item extraction.
