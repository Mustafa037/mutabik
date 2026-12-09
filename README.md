# Mutabık

**Türkçe** · [English](README.en.md)

**Okuduğunu doğrulayan fiş okuma sistemi.** Yerel OCR hattı (OpenCV + PaddleOCR, CPU) Türkçe ve İngilizce fiş fotoğraflarından toplamları okur, sonucu **Matrah + KDV = Toplam** ve **Nakit − Para Üstü = Toplam** kurallarıyla kontrol eder; tutmayan fişi sessizce kaydetmek yerine nedeniyle birlikte "şüpheli" işaretler. İsteğe bağlı LLM katmanı ürün satırlarını da çıkarır ve aynı kurallardan geçirir.

*English: a receipt reader that checks every reading with arithmetic rules (subtotal + tax = total, cash − change = total) and flags only the receipts that don't add up. Local pipeline (Python, FastAPI, OpenCV, PaddleOCR on CPU, SQLite, Streamlit, mobile PWA) plus an optional LLM line-item layer under the same rules.*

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

İsteğe bağlı [LLM ile kalem çıkarımı](#llm-ile-kalem-çıkarımı) yolunda ürün satırlarını model okur, aynı kurallar denetler.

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
- LLM ile kalem çıkarımı sayfası: kalem tablosu, toplamlar ve hangi kuralın tuttuğu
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

## LLM ile kalem çıkarımı

OCR hattına ek, isteğe bağlı bir katman: bir LLM (Gemini API ücretsiz katmanı, açık ağırlıklı Gemma 4) ürün satırlarını ve toplamları okur, **aynı aritmetik kurallar** cevabı denetler. Kural tutmazsa model hatayla birlikte bir kez daha sorulur, yine tutmazsa fiş nedeniyle birlikte şüpheli işaretlenir. Model önerir, kurallar karar verir.

CORD v2'nin 100 test fişinde ölçüldü (Endonezya fişleri; Türkçe fişler için doğruluk iddiası değildir):

| Yöntem | Model | Toplam F1 | Kalem F1 | Doğru fiş | Sessiz hata |
|---|---|---|---|---|---|
| Görsel → LLM | gemini-3.1-flash-lite | %96,0 | %94,4 | %97,8 | 2 |
| Görsel + OCR metni → LLM | gemini-3.1-flash-lite | %93,8 | %93,7 | %97,8 | 2 |
| OCR metni → LLM | gemini-3.1-flash-lite | %90,6 | %80,7 | %84,9 | 5 |
| OCR metni → açık ağırlıklı LLM | gemma-4-26b-a4b-it | %63,5 | %44,6 | %48,4 | 8 |

Model yalnızca OCR metnini gördüğünde kurallar hataların önemli kısmını yakalıyor (Gemma'da 48 yanlışın 40'ı). Sessiz kalan hatalar toplamları bozmayan hatalardır (ör. binlik ayracının ondalık okunması). Yöntemler, kurallar, hata analizi ve sınırlar: [`docs/CORD_KIYASI.md`](docs/CORD_KIYASI.md).

Streamlit uygulamasındaki ikinci sayfa (**LLM ile kalem çıkarımı**) paketle gelen CORD fişlerinde anahtarsız çalışır; kendi fotoğrafınız Gemini'ye yalnızca onay kutusunu işaretlerseniz gönderilir.

## Teknoloji

Python 3.11 · FastAPI · SQLAlchemy 2 (async) + SQLite · Pydantic v2 · OpenCV · PaddleOCR · Gemini API (ücretsiz katman) + Gemma 4 · Streamlit · pytest · Docker Compose · GitHub Actions

## Kapsam

OCR hattı toplamları okur; kalemler (ürün satırları) yalnızca LLM yolunda okunur ve veritabanına kaydedilmez. Kimlik doğrulama yoktur; tek kullanıcılı çalışır. Diğer sınırlar: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md#8-sınırlar).

## Lisans

[MIT](LICENSE)
