# kavram-grafi

Finans, iş dünyası, ekonomi ve politika merkezli kavram grafını IPTC Media Topics ve Wikidata'dan çıkarır.

## Nasıl çalışır?

1. **Tohumlar:** IPTC Media Topics'in "economy, business and finance" (04000000) ve "politics" (11000000) alt ağaçlarındaki Wikidata eşlemeleri alınır. 04000000'ın alt dalları `config.yaml`'daki anahtar kelime kurallarıyla finans, iş dünyası ve ekonomiye bölünür. Bunlara elle verilmiş ve etiketle aranan tohumlar eklenir.
2. **Genişletme:** Wikidata'da `depth` adım boyunca şu ilişkiler takip edilir: alt sınıfı (P279), yönü (P1269), parçası (P361) ve parçaları (P527).
3. **Budama:** Kişiler, kategori sayfaları, listeler, bilimsel makaleler ve yalnızca "akademik disiplin" olan kayıtlar `pruned` olarak işaretlenir. Bu kayıtlar silinmez ama genişletilmez.
4. **Bütçe:** Her adımda merkez başına en fazla `max_new_per_hop_per_hub` yeni düğüm tutulur. Seçimde Wikipedia dil sayısına (sitelinks) bakılır. Bütçeyi aşanlar `overflow` olarak işaretlenir.

## Çalıştırma

```bash
pip install -r requirements.txt
python kavram_grafi.py --selftest                    # ağ gerektirmeyen test
# user_agent config.yaml içinde repo adresiyle dolu
python kavram_grafi.py --config config.yaml --out out
```

IPTC indirmesi başarısız olursa https://cv.iptc.org/newscodes/mediatopic sayfasından Turtle dosyasını indirip `--iptc-file mediatopic.ttl` ile ver.

**GitHub Actions:** İş akışı `.github/workflows/kavram-grafi.yml` içinde. Actions sekmesinden "Run workflow" ile çalıştır. Çıktılar artifact olarak gelir. `HF_TOKEN` secret'ını ve `HF_DATASET` değişkenini tanımlarsan çıktılar özel bir Hugging Face veri setine de yüklenir.

## Çıktılar (`out/`)

| Dosya | İçerik |
|---|---|
| `seed_review.csv` | **İlk bakılacak dosya.** Tüm tohumlar ve kökenleri, etiket araması adayları, budama sınıflarının gerçek etiketleri. |
| `iptc_hub_review.csv` | IPTC kavramlarının hangi merkeze atandığı. Yanlış atananları `config.yaml > iptc.overrides` altında düzelt. |
| `nodes.csv` | Tüm düğümler. `d_<merkez>` merkeze uzaklık, `s_<merkez>` = 1/(1+uzaklık) üyelik skoru, `bridge=1` ise iki veya daha fazla merkeze bağlı köprü düğüm. `website` resmi site bilgisi (kaynak adayları için). |
| `edges.csv` | Wikidata ifadeleri (`src`, `prop`, `dst`). |
| `stats.json` | Adım ve merkez başına sayılar, budanan ve taşan düğümler. |

## İlk çalıştırmadan sonra

1. `seed_review.csv` dosyasında, `prune-class` satırlarının etiketlerinin beklediğin sınıflar olduğunu doğrula (akademik disiplin, bilim dalı...).
2. `label-search` satırlarında "finance" için seçilen kaydın faaliyet alanı olduğunu, bilim dalı olmadığını kontrol et. Yanlışsa doğru QID'yi `manual_seeds.finance` altına yaz ve `resolve_labels` satırını sil.
3. `stats.json`'da `overflow` sayısı yüksek olan merkez için bütçeyi artır ya da ilgili dalı incele.
