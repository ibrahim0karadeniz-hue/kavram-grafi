# kavram-grafi

Finans, iş dünyası, ekonomi ve politika merkezli kavram grafını IPTC Media Topics ve Wikidata'dan çıkarır.

## Nasıl çalışır?

1. **Tohumlar:** IPTC Media Topics'in "economy, business and finance" (04000000) ve "politics" (11000000) alt ağaçlarındaki Wikidata eşlemeleri alınır. Her kavram önce dalının merkezini miras alır. Sonra kendi etiketi `concept_rules` kalıplarıyla eşleşen merkezleri **ek olarak** alır. Örneğin "central bank" ekonomi dalında olduğu halde finansı da alır ve köprü tohum olur. Bunlara elle verilmiş tohumlar eklenir.
   - `no_expand_branches` altındaki dallar (varsayılan: ürünler ve hizmetler) grafta kalır ama genişletilmez; gıda, giyim, yazılım gibi ürünlerin alt türleri gürültü üretiyor. Bu dallarda etiketiyle ek merkez kazanan kavramlar (bankacılık, sigorta, kredi) yine genişletilir.
2. **Genişletme:** Wikidata'da `depth` adım boyunca şu ilişkiler takip edilir: alt sınıfı (P279), yönü (P1269), parçası (P361) ve parçaları (P527).
3. **Budama:** Kişiler, kategori sayfaları, listeler, bilimsel makaleler ve yalnızca "akademik disiplin" olan kayıtlar `pruned` olarak işaretlenir. Bu kayıtlar silinmez ama genişletilmez.
4. **Yaprak:** Tek bir ebeveynden aynı ilişkiyle `fanout_cap`'ten fazla çocuk geliyorsa ("X ülkesinin siyaseti", yerel yönetim türleri gibi sayımlar), bu çocuklar `leaf` olarak işaretlenir. Grafta kalırlar ama genişletilmezler. Başka sınırsız bir yoldan da gelen düğüm normal kalır.
5. **Bütçe:** Her adımda merkez başına en fazla `max_new_per_hop_per_hub` yeni düğüm tutulur. Seçimde Wikipedia dil sayısına (sitelinks) bakılır. Bütçeyi aşanlar `overflow` olarak işaretlenir.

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
| `iptc_hub_review.csv` | IPTC kavramlarının hangi merkeze atandığı (`added_by_label`: etiketten gelen ek merkez, `expand`: genişletilecek mi). Yanlış atananları `config.yaml > iptc.overrides` altında düzelt; değer tek merkez ya da liste olabilir. |
| `nodes.csv` | Tüm düğümler. `d_<merkez>` merkeze uzaklık, `s_<merkez>` = 1/(1+uzaklık) üyelik skoru, `bridge=1` ise iki veya daha fazla merkeze bağlı köprü düğüm. `website` resmi site bilgisi (kaynak adayları için). |
| `edges.csv` | Wikidata ifadeleri (`src`, `prop`, `dst`). |
| `stats.json` | Adım ve merkez başına sayılar: budanan, yaprak ve taşan düğümler, sınırı aşan ebeveynler (`capped_parents`). |
| `p31_top.csv` | En sık "örneği" (P31) sınıfları, etiketleri ve durumlara göre dağılımı. Yeni budama kuralı yazmak için buna bak. |

## Her çalıştırmadan sonra

1. `stats.json`: merkezler arasında denge, `overflow` ve `leaf` sayıları, `capped_parents` listesi.
2. `p31_top.csv`: çok sayıda gürültü düğüm üreten sınıf varsa `prune_if_any_instance_of` listesine ekle.
3. `iptc_hub_review.csv`: yanlış merkez atamalarını `iptc.overrides` ile düzelt.

## Değişiklik geçmişi

- **v0.2:** İlk çalıştırmada finans 9 tohumda kalmıştı (bankacılık, sigorta, merkez bankası gibi 50 finans kavramı dal mirası yüzünden başka merkezlere gitmişti). İş dünyası, ürün alt türleri yüzünden (yalnızca gıda 3.059 alt kavram üretti) 12.856 düğüme şişmişti. Kavram düzeyi ek merkez, `no_expand_branches`, `fanout_cap`/`leaf` ve `p31_top.csv` eklendi. "finance" etiket araması bilim dalı tanımlı kaydı (Q43015) getirdiği için finans tohumları artık elle veriliyor.
