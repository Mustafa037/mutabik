# LLM ile kalem çıkarımı: CORD kıyası

*Model önerir, kurallar karar verir.* Bir LLM ürün satırlarını (kalemleri) ve toplamları okur; deterministik kurallar bunları denetler; kuralı bozan cevap ihlallerle birlikte bir kez daha sorulur, yine bozuksa nedeniyle birlikte şüpheli işaretlenir.

**Sonuç:** CORD v2'nin 100 test fişinde, görseli okuyan Gemini (C), kuralları kendisi geçen 93 fişin 91'ini doğru okudu (toplam F1 %96,0, kalem F1 %94,4). Model yalnızca OCR metnini gördüğünde kurallar aritmetiği bozan hataları yakalıyor: B'de 14 yanlış fişin 9'unu (yanlış alarm olmadan), B-open'da (Gemma 4 26B) 48 yanlışın 40'ını; böylece sessiz hata 8'e iniyor. C ve D'nin ikişer yanlış cevabı, tüm toplamları tutarlı bırakan ölçek hatalarıydı; bu yüzden hiçbiri işaretlenmedi.

<!-- cord-table:start -->
| Yöntem | Model | Toplam F1 | Kalem F1 | Doğru fiş | Şüpheli kesinlik / duyarlılık | Sessiz hata | sn / fiş | Token / fiş | $ / 1000 fiş* |
|---|---|---|---|---|---|---|---|---|---|
| **A** PaddleOCR + ayrıştırıcı, LLM yok | — | 1.8% | — | 1.1% | 98.9% / 100.0% | 0 | 7.1 | — | — |
| **B** OCR metni → LLM | gemini-3.1-flash-lite | 90.6% | 80.7% | 84.9% | 100.0% / 64.3% | 5 | 11.0 | 941 | 0.54 |
| **C** görsel → LLM | gemini-3.1-flash-lite | 96.0% | 94.4% | 97.8% | — / 0.0% | 2 | 21.1 | 1,711 | 0.70 |
| **D** görsel + OCR metni → LLM | gemini-3.1-flash-lite | 93.8% | 93.7% | 97.8% | — / 0.0% | 2 | 7.7 | 1,834 | 0.72 |
| **B-open** OCR metni → açık ağırlıklı LLM | gemma-4-26b-a4b-it | 63.5% | 44.6% | 48.4% | 97.6% / 83.3% | 8 | 19.9 | 1,690 | — |

CORD v2 `test` bölümü, 100 fiş. Her cevap aynı kurallarla denetlenir (aşağıdaki Kurallar bölümüne bakın); kuralı bozan cevap ihlallerle birlikte bir kez daha sorulur, yine bozuksa şüpheli işaretlenir.

- *Doğru fiş* ile *şüpheli kesinlik / duyarlılık*, etiketi kuralları kendisi geçen 93 fişle hesaplanır. Toplam, vergi, servis, indirim ya da satır tutarları etiketten farklıysa fiş yanlış sayılır (kalem adları yalnızca Kalem F1'de puanlanır).
- *Sessiz hata*: şüpheli işaretlenmeyen yanlış cevaplar.
- *sn / fiş*: dizüstü CPU'da OCR süresi ile cevabı veren LLM çağrılarının gecikmesi (hız sınırı ve yeniden deneme beklemeleri hariç); ücretsiz katmanda gecikme yüke göre değişir.
- \* Token sayılarından hesaplanan ücretli katman karşılığı (`eval/cord/prices.json`); koşular ücretsiz katmanda yapıldı. A kalem çıkarmaz.
<!-- cord-table:end -->

**Yöntemler.** A: mevcut PaddleOCR + Türkçe/İngilizce ayrıştırıcı (LLM yok, yalnızca toplamlar). B: PaddleOCR metni → LLM. C: fiş görseli → LLM. D: görsel + OCR metni → LLM. B-open: açık ağırlıklı modelle B. Her LLM cevabı bir JSON şemasına uymak zorundadır (kalemler: ad, adet, birim fiyat, satır tutarı; toplamlar: ara toplam, indirim, servis, vergi, toplam).

```mermaid
flowchart LR
    I[Fiş görseli] --> O[PaddleOCR]
    O -->|metin| B["B: metin → LLM"]
    I --> C["C: görsel → LLM"]
    I --> D["D: görsel + metin → LLM"]
    O -->|metin| D
    B --> J[JSON: kalemler + toplamlar]
    C --> J
    D --> J
    J --> R{"Kurallar"}
    R -->|tutuyor| OK[Kabul]
    R -->|bozuk| X[İhlallerle bir kez daha sor]
    X --> R2{"Kurallar"}
    R2 -->|tutuyor| OK
    R2 -->|bozuk| S[Şüpheli + neden]
```

**Kurallar** (`backend/app/services/item_rules.py`, tolerans 0,02):
- Adet, birim fiyat ve satır tutarının üçü de basılıysa `adet × birim fiyat = satır tutarı`.
- `Σ satır tutarları − indirim + servis + vergi = toplam`. Vergi dahil fiyatlarda da, CORD'da ise 100 / 500 rupi nakit yuvarlamasıyla da kabul edilir.
- Eksik toplam kuralı bozmuş sayılır.

CORD'un etiketleri kuralları 200 fişin 190'ında kendileri geçiyor ([`cord_rules_gold.md`](../backend/eval/results/cord_rules_gold.md)). Geri kalan 10'un 7'sinde etiketli toplam yok. Bu 10 fiş şüpheli kesinlik / duyarlılık hesabının dışında tutuldu, çünkü orada etiket doğru cevabı yanlıştan ayıramıyor.

## Hata analizi

B, C ve D'nin test bölümündeki her yanlış, işaretlenen ya da yeniden sorulan cevabı beş türden birine giriyor (numaralar CORD test fişi kimlikleri):

1. **Ölçek hataları tüm kuralları geçer.** Birçok CORD fişi binlik ayracı olarak `.` basar; model bazen bunu ondalık noktası okur: `28.182`, 28,18 olur (005). Fişteki her tutar aynı oranda küçülür, bu yüzden toplamlar yine tutar ve hiçbir şey işaretlenmez. Yargılanan fişlerde C ve D'nin tüm yanlışları bunlardır (C: 005, 079; D: 005, 078). Para birimi denetimi (rupi tutarlarında kuruş olmaz) bunları yakalardı; ancak bu test bölümünde bulunduğu için ayarlanmadı, sıradaki adım olarak bırakıldı.

   ![Fiş satırları: TRAD KY TOAST CARTE 28.182, SUBTTL 28.182, PB-1 10% 2.818, TOTAL 31.000](cord_errors/test-005.jpg)

2. **Doğru tutar yanlış alanda (B).** OCR metni düzeni kaybediyor. OCR'ın `Palak10` okuduğu `Pajak (10%)` (vergi), "Palak, 10 × 850" adlı bir kalem oldu (034). Restoran vergisi `PB1`, `F81` okunup servis sayıldı (030); `P.Rest10` da öyle (042). Servis ve vergi aynı şekilde toplandığı için fiş her iki durumda da tutuyor. C ve D bu üç fişi doğru okudu. 095'te B, genel toplam (`61,799`) yerine ödenen nakdi (`TUNAI 62,000`) aldı; CORD'un nakit yuvarlaması buna izin veriyor.

   ![Fiş satırları: Subtotal 85.000, Pajak (10%) 8.500, Total 93.500](cord_errors/test-034.jpg)

3. **Kurallarla yakalananlar.** Kuralı bozan cevap ihlalle birlikte bir kez daha sorulur. 014'te model `Coupon 100,000` ödeme satırını indirim sandı; toplam tam 100.000 sapıyordu. C ve D yeniden sormada bu satırı bıraktı, B tuttu ve işaretlendi. B'de yeniden sorma ayrıca birim fiyat diye okunan satır tutarını (017), OCR'ın `1` yerine `11` (029) ya da `4` (087) okuduğu adedi ve eksik toplamı (071) düzeltti. B'nin diğer işaretleri OCR okuma hatalarıdır: yanlış toplam (020: `377,859` → `377059`; 035 ve 055: `54,000` → `5000` ve `5,000`; 056: `8,999` → `8909`), kesik tutarlar (013: `43.636` → `43.6`), kayıp tutarlar (085: `?.000`) ve yanlış satıra kayan tutarlar (061, 098).

   ![Fiş satırları: TOTAL 281,435, ardından Coupon 100,000, CASH 200,000, Change 18,565](cord_errors/test-014.jpg)

4. **Yanlış alarmlar.** Kurallar satır indirimini modellemiyor: 012'de bir alışveriş poşeti `@880` fiyatla %100 indirimle 0'a satılıyor, bu yüzden doğru okumada bile `adet × birim fiyat ≠ satır tutarı` uyarısı çıkıyor. 000 basıldığı hâliyle tutmuyor. İkisinin etiketi de kuralları bozduğu için bu fişler kesinlik / duyarlılığın dışında.

   ![Fiş satırları: SHOPPING BAG, 1 @880 100%, 0](cord_errors/test-012.jpg)

5. **Model hatası olmayan etiket kuralları.** Yalnızca Kalem F1'e mal olurlar. Etiketler ürün kodlarını atar (`0571-1854 BLUS WANITA`, `BLUS WANITA` olur), `=*LARGE*==` gibi boyut satırları ayrı etiket satırıdır, modelin 0 diye listelediği paket içerikleri etikette yoktur ve bir etiket adında yazım hatası vardır (`IVINERAL WATER`). Beş etiketin toplamı yoktur (009, 037, 039, 057, 076); modelin orada okuduğu toplam, Toplam F1'de yanlış pozitif sayılır.

Görseller, CORD v2 test fişlerinden kırpılmıştır (CC BY 4.0, Park vd., 2019).

## Sınırlar

- **Küçük, Endonezya fişlerinden oluşan test seti.** CORD v2 test bölümünde Endonezya mağazalarından 100 fiş var (rupi, binlik ayracı `.` ya da `,`). Bunların 93'ünün etiketi kuralları geçiyor; yani tek bir fiş *Doğru fiş* oranını yaklaşık bir puan oynatır. İstem (prompt) doğrulama bölümünün ilk 30 fişinde ayarlandı, test bölümü bir kez koşuldu.
- **A kendi dilinin dışında.** Üretimdeki ayrıştırıcı Türkçe ve İngilizce fişler için yazıldı ve CORD toplamlarının neredeyse hiçbirini bulamıyor. Satırı, bulamadığını kuralların işaretlediğini gösterir (sessiz hata yok); Türkçe fişler hakkında bir şey söylemez.
- **Ücretsiz katman.** Gemini `gemini-3.1-flash-lite` (`gemini-3.5-flash`'ın ücretsiz katmanı günde 20 isteğe izin veriyor) ve aynı anahtarla Gemma 4 26B (`gemma-4-26b-a4b-it`; 31B model sürekli "yoğun talep" cevabı verdi), sıcaklık 0, her yöntem için tek koşu: yeni bir koşu birkaç fişte farklı çıkabilir. Maliyetler token sayılarından hesaplanan ücretli katman karşılığıdır, hiçbir şey ödenmedi. Gemma bazı cevapları fazladan bir kapanış kod çitiyle bitiriyor, ayrıştırıcı bunu atar; şemayla kısıtlı çözümlemede ve sıcaklık 0'da kalem adlarında token tekrar döngülerine de girdi, bu yüzden çıktı 2.048 token ile sınırlandı. 15 fişte cevap JSON olarak okunamadı (çoğu sınırda kesilmişti); yeniden sorma 082'yi düzeltti, kalan 14'ü işaretlendi. Bu iki değişiklik hiçbir Gemini cevabını etkilemez.
- **Kuralların göremedikleri.** Toplamları bozmayan her hata: yanlış okunmuş kalem adı, ölçek hatası, servis ya da kalem olarak yazılmış vergi, vergi dahil fişte atlanmış vergi satırı. CORD'un nakit yuvarlamasıyla toplamdan 250 rupi (2 ABD senti altı) içinde kalan bir toplam da geçer; yani yanlış son hane kaçabilir (095). OCR'ın tutarını kaybettiği bir satır da denetlenmez (019).
- **Görseller**, Hugging Face datasets-server'ın özgün çözünürlükteki sürümleridir; özgün dosyalar değil.

## Çalıştırma

`backend/` klasöründen:

```bash
python -m eval.cord.download              # CORD v2 doğrulama + test: 200 fiş ve etiket -> data/cord/
python -m eval.cord.rules_report          # kaç etiket kuralları geçiyor
python -m eval.cord.ocr                   # A, B ve D için her görselde bir kez PaddleOCR metni (CPU)
cp ../.env.example ../.env                # sonra GEMINI_API_KEY girin (ücretsiz anahtar: https://aistudio.google.com/apikey)
python -m eval.cord --methods A,B,C,D,B-open --split test     # kaldığı yerden sürer: önbellekteki cevaplar bir daha gönderilmez
python -m eval.cord.table --split test --out eval/results/CORD_test.md --readme ../docs/CORD_KIYASI.md
```

Anahtar olmadan, pakete dahil 20 test fişi ve önbellekteki cevapları tablonun kendi payını yeniden üretir; CI smoke işi budur. `--out-dir`'i `eval/results` dışında tutun, yoksa tam sonuçların üzerine yazılır:

```bash
python -m eval.cord --methods A,B,C,D --split test --offline --data-dir eval/cord/fixture --cache-dir eval/cord/fixture/llm_cache --out-dir /tmp/cord-smoke
```

Streamlit uygulamasının ikinci sayfası **LLM ile kalem çıkarımı** (`/llm`) B, C ya da D yöntemini pakete dahil bir CORD fişinde (anahtar gerekmez) ya da kendi fotoğrafınızda çalıştırır. Fotoğraf Gemini'ye yalnızca onay kutusunu işaretledikten sonra gönderilir. EXIF'siz yeniden kodlanır ve görsel saklanmaz; ancak her LLM çağrısı gibi cevap diske önbelleğe alınır (B ve D için OCR metniyle birlikte).
