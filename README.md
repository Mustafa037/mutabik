# Mutabık

**Okuduğunu aritmetik kurallarla doğrulayan fiş okuma sistemi.** Yerel OCR hattı (OpenCV + PaddleOCR, CPU) Türkçe ve İngilizce fiş fotoğraflarından toplamları okur, sonucu **Matrah + KDV = Toplam** ve **Nakit − Para Üstü = Toplam** kurallarıyla kontrol eder; tutmayan fişi sessizce kaydetmek yerine nedeniyle birlikte "şüpheli" işaretler. İsteğe bağlı LLM katmanı (Gemini API ücretsiz katmanı ve Gemma 4) ise fişteki ürün satırlarını (kalemleri) çıkarır ve aynı kural denetiminden geçirir: hesap tutmazsa modele hatayla birlikte bir kez daha sorulur, yine tutmazsa şüpheli işaretlenir.

*English: a receipt reading system that verifies every reading with deterministic arithmetic rules. The local pipeline (Python, FastAPI, OpenCV, PaddleOCR on CPU, SQLite, Streamlit, mobile PWA) reads totals and checks `subtotal + tax = total` and `cash − change = total`, flagging only the receipts that don't add up. An optional LLM layer (Gemini API free tier and Gemma 4) extracts individual line items under the same rule check — a failing answer is retried once with the violations, then flagged as suspicious: see the [CORD benchmark](#llm-line-item-extraction-cord-benchmark).*

## Ekran görüntüleri

Fişler kurgusaldır (işletmeler, tutarlar ve tarihler uydurma).

**Okuma, mutabakat ve düzeltme.** Matrah 100 + KDV 20 = 120 ama toplam 130 okundu: fiş "incelenecek" olur, neden yazılır, kullanıcı tek formda düzeltir.

![Mutabakat sonucu ve düzeltme formu](docs/screenshots/masaustu-sonuc.png)

**Harcama özeti.** Para birimleri toplanmaz; "matrah kaynağı" sütunu her fişin hangi yöntemle doğrulandığını gösterir.

![Harcama özeti](docs/screenshots/masaustu-dashboard.png)

**Telefon (PWA): çek, şüphelileri incele, düzelt.**

![Mobil akış](docs/screenshots/mobil-akis.png)

## Nasıl çalışır

```mermaid
flowchart LR
    A[Fiş fotoğrafı] --> B[OpenCV ön işleme]
    B --> C[PaddleOCR]
    C --> D[Ayrıştırıcı]
    D --> E{Mutabakat}
    E -->|tutuyor| F[Mutabık]
    E -->|tutmuyor / eksik| G[Şüpheli + neden]
    F --> H[(SQLite)]
    G --> H
    G -.->|kullanıcı düzeltir| E
```

1. **Ön işleme:** kağıdın kenarları bulunup perspektif düzeltilir, kontrast artırılır. Yan ya da ters çekilmişse 4 yön denenir.
2. **OCR:** PaddleOCR her satırı kutu ve güvenle verir. OCR hata yapabilir (`Ş` → `$`, `*94,00` → `494,00`).
3. **Ayrıştırma:** kurallar ve satır düzeni ile işletme, tarih, matrah, KDV, toplam, KDV oranı ve ödeme bulunur.
4. **Mutabakat:** `Matrah + KDV = Toplam` kontrol edilir. Matrah basılı değilse `KDV %10 9,68` satırından toplamdan bağımsız türetilir. İkinci kontrol ödemedir (`nakit − para üstü = toplam`); `*94,00`'ı `494,00` okuyan bir hata böyle yakalanır. Kanıt tutmazsa fiş şüpheli olur, tutarı sessizce değiştirmez.

İsteğe bağlı **LLM ile kalem çıkarımı** yolunda ürün satırlarını (`adet × birim fiyat = satır tutarı`) ve toplamları model okur; aynı deterministik kurallar cevabı denetler, tutmayan cevabı hatasıyla birlikte bir kez daha sorar ([CORD kıyası](#llm-line-item-extraction-cord-benchmark)).

Ayrıntılar: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)

## Özellikler

- Kamera, dosya veya örnek fiş; okunan kutular güven rengiyle çizilir
- Mutabık / şüpheli kartı, düzeltme formu, kategori seçimi
- Otomatik kategori; düzeltince işletme için hatırlanır
- Aynı işletmenin farklı yazılışları (`A.S` / `A.Ş.`) tek işletme sayılır
- Harcama paneli: para birimine göre toplamlar, kategori / ay / işletme grafikleri
- Excel uyumlu CSV dışa aktarma
- Açık/koyu tema, telefonda da çalışan arayüz ([tasarım](docs/DESIGN.md))
- Mobil PWA: art arda çekim, arkada okuma, yalnızca şüphelileri sırayla düzeltme
- LLM ile kalem çıkarımı sayfası: CORD örneği ya da onay verilen kendi fişin; kalem tablosu, toplamlar ve hangi kuralın tuttuğu
- Docker ile tek komutla kurulum

## Kurulum

**Docker**

```bash
docker compose up --build
```

Arayüz: http://localhost:8501 · API dokümanı: http://localhost:8000/docs

**Elle (Python 3.10/3.11)**

```bash
cd backend
python -m venv .venv && .venv/Scripts/activate      # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python -m app.main                                   # http://127.0.0.1:8000
```

```bash
cd frontend
python -m venv .venv && .venv/Scripts/activate
pip install -r requirements.txt
streamlit run app.py                                 # http://localhost:8501
```

## Telefondan kullanım

Mobil PWA `http://<bilgisayar-IP>:8000/m/` adresinden açılır. "Uygulamayı yükle" ve çevrimdışı kabuk için HTTPS gerekir; [Tailscale](https://tailscale.com) ile:

```bash
tailscale serve --bg 8000      # https://<bilgisayar>.<tailnet>.ts.net/m/
```

Uygulamada kimlik doğrulama olmadığı için herkese açık tünel yerine yalnızca kendi cihazlarınıza açılan Tailscale kullanılır.

## Testler

```bash
cd backend && pip install -r requirements-dev.txt && python -m pytest
cd frontend && python -m pytest
```

367 test (278 backend, 89 frontend). Backend testleri sahte OCR motoruyla çalışır; veritabanı, ön işleme ve HTTP katmanı gerçektir. LLM çağrıları sahte istemciyle test edilir, ağa çıkılmaz.

## Doğruluk ölçümü

```bash
cd backend
python -m eval.evaluate --out eval/RESULTS.md      # örnek fişler + sentetik bozulmalar
python -m eval.evaluate --dir benim_fislerim       # kendi fişleriniz + labels.json
```

3 kurgusal fiş × 8 varyasyonda (döndürme, bulanıklık, gürültü, loş ışık, eğiklik) alan bazında %96–100 doğruluk, fiş başına ortalama 2 sn (CPU): [`eval/RESULTS.md`](backend/eval/RESULTS.md). Bu sentetik bir deneme; gerçek fişlerle kapsamlı ölçüm yapılmadı.

## LLM line-item extraction (CORD benchmark)

*The model proposes, the rules decide.* An LLM reads the line items and totals; deterministic rules check them; an answer that breaks a rule is asked once more with the violations, then flagged as suspicious with the reason.

**Result:** on the 100 CORD v2 test receipts, Gemini reading the image (C) got 91 of the 93 judged receipts right (totals F1 96.0%, item F1 94.4%). When the model sees only OCR text, the rules catch the errors that break the arithmetic: 9 of 14 wrong receipts in B (no false alarms) and 40 of 48 in B-open (Gemma 4 26B, cutting 48 wrong readings down to 8 silent errors). C's and D's wrong answers (two each) were scale errors that keep every sum intact, so none of them was flagged.

<!-- cord-table:start -->
| Method | Model | Totals F1 | Item F1 | Correct receipts | Suspicious precision / recall | Silent errors | s / receipt | Tokens / receipt | $ / 1k receipts* |
|---|---|---|---|---|---|---|---|---|---|
| **A** PaddleOCR + parser, no LLM | — | 1.8% | — | 1.1% | 98.9% / 100.0% | 0 | 7.1 | — | — |
| **B** OCR text → LLM | gemini-3.1-flash-lite | 90.6% | 80.7% | 84.9% | 100.0% / 64.3% | 5 | 11.0 | 941 | 0.54 |
| **C** image → LLM | gemini-3.1-flash-lite | 96.0% | 94.4% | 97.8% | — / 0.0% | 2 | 21.1 | 1,711 | 0.70 |
| **D** image + OCR text → LLM | gemini-3.1-flash-lite | 93.8% | 93.7% | 97.8% | — / 0.0% | 2 | 7.7 | 1,834 | 0.72 |
| **B-open** OCR text → open-weights LLM | gemma-4-26b-a4b-it | 63.5% | 44.6% | 48.4% | 97.6% / 83.3% | 8 | 19.9 | 1,690 | — |

CORD v2 `test` split, 100 receipts. Every answer is checked by the same rules (item rules, tolerance 0.02, tax-included accepted, cash rounding 100/500 IDR); a failing answer is retried once with the violations, then flagged as suspicious.

- *Correct receipts* and *suspicious precision / recall* use the 93 receipts whose gold labels pass the rules themselves. A receipt is wrong when total, tax, service, discount or the line amounts differ from the gold label (item names are scored only in Item F1).
- *Silent errors*: wrong answers that were not flagged.
- *s / receipt*: OCR time on a laptop CPU plus the latency of the LLM calls that answered (rate-limit and retry waits excluded); free-tier latency varies with load.
- \* Paid-tier equivalent from token counts (`eval/cord/prices.json`); the runs used the free tier. A has no item extraction.
<!-- cord-table:end -->

**Methods.** A: the existing PaddleOCR + Turkish/English parser (no LLM, totals only). B: PaddleOCR text → LLM. C: receipt image → LLM. D: image + OCR text → LLM. B-open: B with an open-weights model. Every LLM answer must follow a JSON schema (items: name, qty, unit price, line total; totals: subtotal, discount, service, tax, total).

```mermaid
flowchart LR
    I[Receipt image] --> O[PaddleOCR]
    O -->|text| B["B: text → LLM"]
    I --> C["C: image → LLM"]
    I --> D["D: image + text → LLM"]
    O -->|text| D
    B --> J[JSON: items + totals]
    C --> J
    D --> J
    J --> R{"Rules"}
    R -->|hold| OK[Accepted]
    R -->|broken| X[Ask once more with the violations]
    X --> R2{"Rules"}
    R2 -->|hold| OK
    R2 -->|broken| S[Suspicious + reason]
```

**Rules** (`backend/app/services/item_rules.py`, tolerance 0.02): `qty × unit price = line total` for every line that prints all three; `Σ line amounts − discount + service + tax = total`, also accepted with tax-included prices and, on CORD, with cash rounding to 100 / 500 rupiah; a missing total breaks the rules. The CORD gold labels themselves pass them on 190 of 200 receipts ([`cord_rules_gold.md`](backend/eval/results/cord_rules_gold.md)). Seven of the other 10 have no labelled total; all 10 are left out of the suspicious precision / recall, because there the label cannot tell a right answer from a wrong one.

**Error analysis.** Every wrong, flagged or retried answer of B, C and D on the test split falls into one of five kinds (numbers are CORD test receipt ids):

1. **Scale errors pass every rule.** Many CORD receipts print `.` as the thousands separator, and the model sometimes reads it as a decimal point: `28.182` becomes 28.18 (005). Every amount on the receipt shrinks by the same factor, so all sums still hold and nothing is flagged. These are all of C's and D's wrong answers on the judged receipts (C: 005, 079; D: 005, 078). A currency check (rupiah amounts have no cents) would catch them; it was found on the test split, so it is left as the next step instead of being tuned on the test set.

   ![Receipt lines: TRAD KY TOAST CARTE 28.182, SUBTTL 28.182, PB-1 10% 2.818, TOTAL 31.000](docs/cord_errors/test-005.jpg)

2. **The right amount in the wrong field (B).** OCR text loses the layout. `Pajak (10%)` (tax), read by OCR as `Palak10`, became an item "Palak, 10 × 850" (034); the restaurant tax `PB1`, read as `F81`, was filed as service (030), and so was `P.Rest10` (042). The receipt still adds up either way, because the rules add service and tax the same way. C and D read all three receipts correctly. On 095 B took the cash paid (`TUNAI 62,000`) for the grand total (`61,799`); CORD's cash rounding lets that pass.

   ![Receipt lines: Subtotal 85.000, Pajak (10%) 8.500, Total 93.500](docs/cord_errors/test-034.jpg)

3. **Caught by the rules.** A broken rule sends the answer back once with the violation. On 014 the model took the `Coupon 100,000` payment line for a discount; the total was off by exactly 100,000, and C and D dropped it on the retry, while B kept it and was flagged. In B the retry also fixed a line total read as the unit price (017), a quantity that OCR read as `11` instead of `1` (029) or as `4` (087), and a missing total (071). B's other flags are OCR misreads: a wrong total (020: `377,859` read as `377059`; 035 and 055: `54,000` read as `5000` and `5,000`; 056: `8,999` read as `8909`), amounts cut short (013: `43.636` read as `43.6`) or lost (085: `?.000`), and line amounts shifted to the wrong lines (061, 098).

   ![Receipt lines: TOTAL 281,435, then Coupon 100,000, CASH 200,000, Change 18,565](docs/cord_errors/test-014.jpg)

4. **False alarms.** The rules do not model line discounts: 012 sells a shopping bag `@880` at 100 % off for 0, so `qty × unit price ≠ line total` is flagged on a correct reading. 000 does not add up as printed. Both gold labels break the rules too, so these receipts are outside the precision / recall.

   ![Receipt lines: SHOPPING BAG, 1 @880 100%, 0](docs/cord_errors/test-012.jpg)

5. **Label conventions, not model errors.** They cost Item F1 only. Gold names leave out item codes (`0571-1854 BLUS WANITA` is `BLUS WANITA`), size lines such as `=*LARGE*==` are separate gold lines, package contents that the model lists at 0 are not gold lines, and one gold name has a typo (`IVINERAL WATER`). Five gold labels have no total (009, 037, 039, 057, 076), so a total the model reads there counts as a false positive in Totals F1.

The images are crops of CORD v2 test receipts (CC BY 4.0, Park et al., 2019).

**Limits.**

- *Small, Indonesian test set.* The CORD v2 test split has 100 receipts from Indonesian shops (rupiah, `.` or `,` as the thousands separator). 93 of them have gold labels that pass the rules, so one receipt moves *Correct receipts* by about one point. The prompt was tuned on the first 30 validation receipts, then the test split was run once.
- *A is outside its language.* The production parser was written for Turkish and English receipts and finds almost no CORD totals. Its row shows that the rules flag what it cannot read (no silent errors); it says nothing about Turkish receipts.
- *Free tier.* Gemini `gemini-3.1-flash-lite` (the free tier of `gemini-3.5-flash` allows 20 requests a day) and Gemma 4 26B (`gemma-4-26b-a4b-it`; the 31B model kept answering "high demand") on the same key, temperature 0, one run per method: a fresh run can differ on a few receipts. Costs are paid-tier equivalents computed from the token counts; nothing was paid. Gemma ends some answers with a stray closing code fence, which the parser drops; under schema-constrained decoding at temperature 0 it also fell into token-repetition loops inside item names, so output is capped at 2,048 tokens. On 15 receipts an answer could not be read as JSON (mostly cut off at the cap); the retry fixed 082, and the other 14 are flagged. Neither change affects any Gemini answer.
- *What the rules cannot see.* Any error that keeps the sums intact: a misread item name, a scale error, tax filed as service or as an item, a tax line left out of a tax-included receipt. With CORD's cash rounding, a sum within 250 rupiah (under 2 US cents) of the total also passes, so a wrong last digit can slip through (095). A line whose amount OCR lost is not checked either (019).
- *Images* are the Hugging Face datasets-server renditions at the original resolution, not the original files.

**Run it** (from `backend/`):

```bash
python -m eval.cord.download              # CORD v2 validation + test: 200 receipts and labels -> data/cord/
python -m eval.cord.rules_report          # how many gold labels pass the rules
python -m eval.cord.ocr                   # PaddleOCR text once per image, for A, B and D (CPU)
cp ../.env.example ../.env                # then set GEMINI_API_KEY (free key: https://aistudio.google.com/apikey)
python -m eval.cord --methods A,B,C,D,B-open --split test     # resumable: cached answers are never sent again
python -m eval.cord.table --split test --out eval/results/CORD_test.md --readme ../README.md
```

Without a key, the 20 bundled test receipts and their cached answers reproduce their share of the table; this is the CI smoke job. Keep `--out-dir` outside `eval/results`, or the full results are overwritten:

```bash
python -m eval.cord --methods A,B,C,D --split test --offline --data-dir eval/cord/fixture --cache-dir eval/cord/fixture/llm_cache --out-dir /tmp/cord-smoke
```

The Streamlit app has a second page, **LLM ile kalem çıkarımı** (`/llm`). It runs B, C or D on a bundled CORD receipt, which needs no key, or on your own photo. A photo is sent to Gemini only after you tick the consent box. It is re-encoded without EXIF and the image is not kept, but like every LLM call the answer is cached on disk (for B and D together with the OCR text).

## Teknoloji

Python 3.11 · FastAPI · SQLAlchemy 2 (async) + SQLite · Pydantic v2 · OpenCV · PaddleOCR · Gemini API (ücretsiz katman) + Gemma 4 · Streamlit · pytest · Docker Compose · GitHub Actions

## Kapsam

OCR hattı toplamları okur; kalemler (ürün satırları) yalnızca LLM yolunda okunur ve veritabanına kaydedilmez. Kimlik doğrulama yoktur; tek kullanıcılı çalışır. Diğer sınırlar: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md#8-sınırlar).

## Lisans

[MIT](LICENSE)
