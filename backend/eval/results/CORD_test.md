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
