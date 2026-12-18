# -*- coding: utf-8 -*-
"""Ağ gerektirmeyen test: sahte IPTC dosyası + sahte Wikidata ile tüm akışı çalıştırır.
python kavram_grafi.py --selftest
"""
import csv
import json
import tempfile
from pathlib import Path

import yaml

import kavram_grafi as kg

IPTC_TTL = """
@prefix skos: <http://www.w3.org/2004/02/skos/core#> .
@prefix m: <http://cv.iptc.org/newscodes/mediatopic/> .
m:04000000 skos:prefLabel "economy, business and finance"@en-GB .
m:20000349 skos:prefLabel "business enterprise"@en-GB ; skos:broader m:04000000 ;
    skos:exactMatch <http://www.wikidata.org/entity/Q4830453> .
m:20000385 skos:prefLabel "market and exchange"@en-GB ; skos:broader m:04000000 ;
    skos:exactMatch <http://www.wikidata.org/entity/Q900> .
m:20000390 skos:prefLabel "stocks"@en-GB ; skos:broader m:20000385 ;
    skos:closeMatch <http://www.wikidata.org/entity/Q901> .
m:20000344 skos:prefLabel "economy"@en-GB ; skos:broader m:04000000 ;
    skos:exactMatch <http://www.wikidata.org/entity/Q159810> .
m:11000000 skos:prefLabel "politics"@en-GB ;
    skos:exactMatch <http://www.wikidata.org/entity/Q7163> .
"""

# (özne, özellik, nesne) — Wikidata ifadeleri
STATEMENTS = [
    ("Q100", "P279", "Q159810"),   # planlı ekonomi -> ekonomi
    ("Q101", "P279", "Q100"),      # komuta ekonomisi -> planlı ekonomi (2. adım)
    ("Q200", "P1269", "Q7163"),    # Türkiye siyaseti -> politika
    ("Q300", "P279", "Q4830453"),  # şirket -> işletme
    ("Q301", "P279", "Q300"),      # anonim şirket -> şirket (2. adım)
    ("Q400", "P361", "Q159810"),   # para politikası -> ekonominin parçası
    ("Q400", "P1269", "Q7163"),    # para politikası -> politikanın yönü  => KÖPRÜ
    ("Q500", "P361", "Q159810"),   # makroekonomi (yalnızca akademik disiplin) => budanır
    ("Q600", "P1269", "Q7163"),    # Kategori:Politika => budanır
    ("Q900", "P527", "Q902"),      # piyasa -> parçası: likidite
    ("Q902", "P279", "Q159810"),   # (kısa yol kontrolü için ekstra kenar yok)
]
META = {
    "Q159810": ("economy", "ekonomi", 200, ["Q1"]),
    "Q7163": ("politics", "politika", 220, ["Q1"]),
    "Q4830453": ("business", "işletme", 150, ["Q1"]),
    "Q900": ("market", "piyasa", 120, ["Q1"]),
    "Q901": ("stock", "hisse", 90, ["Q1"]),
    "Q43015": ("finance", "finans", 180, ["Q1"]),
    "Q100": ("planned economy", "planlı ekonomi", 60, ["Q2"]),
    "Q101": ("command economy", "komuta ekonomisi", 30, ["Q2"]),
    "Q200": ("politics of Turkey", "Türkiye siyaseti", 40, ["Q3"]),
    "Q300": ("company", "şirket", 170, ["Q2"]),
    "Q301": ("joint-stock company", "anonim şirket", 80, ["Q2"]),
    "Q400": ("monetary policy", "para politikası", 100, ["Q4"]),
    "Q500": ("macroeconomics", "makroekonomi", 110, ["Q11862829"]),
    "Q600": ("Category:Politics", "", 50, ["Q4167836"]),
    "Q902": ("market liquidity", "piyasa likiditesi", 20, ["Q4"]),
    "Q11862829": ("academic discipline", "akademik disiplin", 0, []),
}


class FakeWD:
    def __init__(self):
        self.edge_calls = 0

    def edges(self, batch, inbound, outbound):
        self.edge_calls += 1
        b = set(batch)
        out = []
        for s, p, o in STATEMENTS:
            if p in inbound and o in b:
                out.append((o, s, p, "in"))
            if p in outbound and s in b:
                out.append((s, o, p, "out"))
        return out

    def meta(self, batch, langs):
        res = {}
        for q in batch:
            if q in META:
                en, tr, sl, p31 = META[q]
                res[q] = {"label_en": en, "label_tr": tr, "desc_en": "", "sitelinks": sl,
                          "website": "", "p31": p31}
        return res

    def search(self, text, lang="en", limit=5):
        return [("Q43015", "finance", "study of money"), ("Q999", "Finance", "film")]


def check(cond, msg):
    print(("  OK   " if cond else "  HATA ") + msg)
    return bool(cond)


def run_case(cfg, budget=None):
    from rdflib import Graph
    g = Graph()
    g.parse(data=IPTC_TTL, format="turtle")
    c = json.loads(json.dumps(cfg))
    if budget is not None:
        c["max_new_per_hop_per_hub"] = budget
    tmp = Path(tempfile.mkdtemp())
    summary = kg.run(c, tmp, 2, FakeWD(), g, log=lambda *a: None)
    with (tmp / "nodes.csv").open(encoding="utf-8") as f:
        nodes = {r["qid"]: r for r in csv.DictReader(f)}
    return summary, nodes, tmp


def main():
    here = Path(__file__).parent
    cfg = yaml.safe_load((here / "config.yaml").read_text(encoding="utf-8"))
    ok = True
    print("1) SPARQL sözdizimi (rdflib ile ayrıştırma)")
    from rdflib.plugins.sparql import prepareQuery
    for name, q in (("kenar", kg.build_edge_query(["Q1", "Q2"], ["P279", "P1269", "P361"], ["P527"])),
                    ("meta", kg.build_meta_query(["Q1", "Q2"], ["en", "tr"]))):
        try:
            prepareQuery(kg.WD_PREFIXES + q)
            ok &= check(True, f"{name} sorgusu geçerli")
        except Exception as e:  # noqa: BLE001
            ok &= check(False, f"{name} sorgusu: {e}")

    print("2) Tam akış (bütçe yeterli)")
    s, n, tmp = run_case(cfg)
    ok &= check(n["Q900"]["d_finance"] == "0", "IPTC 'market and exchange' -> finans tohumu")
    ok &= check(n["Q901"]["d_finance"] == "0" and "close" in n["Q901"]["origin"],
                "3. seviye closeMatch dalın merkezini miras alıyor")
    ok &= check(n["Q4830453"]["d_business"] == "0", "işletme -> iş dünyası tohumu")
    ok &= check(n["Q43015"]["status"] == "seed" and n["Q43015"]["d_finance"] == "0",
                "etiket aramasıyla finans tohumu eklendi")
    ok &= check(n["Q101"]["d_economy"] == "2", "2. adımda komuta ekonomisi bulundu")
    ok &= check(n["Q301"]["d_business"] == "2", "2. adımda anonim şirket bulundu")
    ok &= check(n["Q400"]["bridge"] == "1" and n["Q400"]["d_politics"] == "1"
                and n["Q400"]["d_economy"] == "1", "para politikası köprü düğüm")
    ok &= check(n["Q500"]["status"] == "pruned", "yalnızca akademik disiplin olan budandı")
    ok &= check(n["Q600"]["status"] == "pruned", "Wikimedia kategorisi budandı")
    ok &= check("Q500" in n and n["Q500"]["reason"].startswith("only-p31"),
                "budanan silinmedi, nedeniyle kayıtlı")
    ok &= check(n["Q902"]["d_finance"] == "1" and n["Q902"]["d_economy"] == "1",
                "P527 dışa doğru ve P279 içe doğru kenarlar birlikte çalışıyor")
    ok &= check((tmp / "seed_review.csv").exists() and (tmp / "iptc_hub_review.csv").exists(),
                "inceleme dosyaları yazıldı")
    with (tmp / "seed_review.csv").open(encoding="utf-8") as f:
        sr = list(csv.DictReader(f))
    ok &= check(any(r["role"] == "prune-class" and r["qid"] == "Q11862829"
                    and r["label"] == "academic discipline" for r in sr),
                "budama sınıflarının etiketleri inceleme dosyasında")
    ok &= check(any(r["role"] == "label-search" and r["qid"] == "Q999" for r in sr),
                "etiket aramasının tüm adayları listelendi")

    print("3) Bütçe aşımı (merkez başına 1)")
    s1, n1, _ = run_case(cfg, budget=1)
    ok &= check(any(r["status"] == "overflow" for r in n1.values()), "taşan düğümler 'overflow'")
    ok &= check(n1["Q300"]["status"] == "kept", "en çok bağlantılı aday (şirket) tutuldu")

    print("\nÖzet (2. durum):", json.dumps({k: v for k, v in s.items() if k != "hops"},
                                           ensure_ascii=False))
    print("Sonuç:", "TÜM TESTLER GEÇTİ" if ok else "BAŞARISIZ TEST VAR")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
