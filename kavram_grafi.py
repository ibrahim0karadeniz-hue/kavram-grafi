#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kavram_grafi.py
Dört merkezli (finans, iş dünyası, ekonomi, politika) kavram grafını
IPTC Media Topics + Wikidata'dan çıkarır.

Adımlar
  1. IPTC Media Topics (SKOS) indirilir. "economy, business and finance" (04000000)
     ve "politics" (11000000) alt ağaçlarındaki Wikidata eşlemeleri tohum olur.
     04000000'ın alt dalları anahtar kelimelerle finans / iş dünyası / ekonomi
     merkezlerine bölünür (iptc_hub_review.csv'den kontrol edip config'te düzeltebilirsin).
  2. config.yaml'daki elle verilmiş tohumlar ve etiketle aranacak tohumlar eklenir.
  3. Tüm tohumların etiket ve açıklamaları seed_review.csv'ye yazılır (insan kontrolü).
  4. Wikidata'da N adım genişletilir:
       içe doğru: ?yeni  P279 (alt sınıfı) / P1269 (yönü) / P361 (parçası)  ?bilinen
       dışa doğru: ?bilinen  P527 (parçaları)  ?yeni
  5. Gürültü budanır ama silinmez: kişi, kategori sayfası, liste, makale ve
     yalnızca "akademik disiplin" olan kayıtlar 'pruned' olarak işaretlenir,
     genişletilmez. Bütçeyi aşanlar 'overflow' olur (elle incelenecekler).
  6. nodes.csv, edges.csv, stats.json yazılır. Her düğüm dört merkeze olan
     uzaklığını ve 0-1 arası üyelik skorunu taşır; 2+ merkeze bağlanan düğüm köprüdür.

Kullanım
  python kavram_grafi.py --config config.yaml --out out/
  python kavram_grafi.py --config config.yaml --out out/ --iptc-file mediatopic.ttl
  python kavram_grafi.py --selftest        # ağ olmadan sahte veriyle test
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import requests
import yaml

HUBS = ("finance", "business", "economy", "politics")
WDQS = "https://query.wikidata.org/sparql"
WD_API = "https://www.wikidata.org/w/api.php"
IPTC_BASE = "https://cv.iptc.org/newscodes/mediatopic/"
BATCH = 150
WD_PREFIXES = """PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX wikibase: <http://wikiba.se/ontology#>
PREFIX schema: <http://schema.org/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
"""


# ----------------------------------------------------------------------------
# Veri yapıları
# ----------------------------------------------------------------------------
@dataclass
class Node:
    qid: str
    depth: dict = field(default_factory=dict)  # merkez -> en kısa adım sayısı
    origin: set = field(default_factory=set)   # iptc:medtop:..., manual, label-search, expand
    status: str = "kept"                       # seed | kept | leaf | pruned | overflow
    reason: str = ""
    expand: bool = True                        # tohumlar için: genişletilsin mi
    meta: dict = field(default_factory=dict)


def chunks(seq, n):
    seq = list(seq)
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def qid_of(uri: str) -> str:
    return uri.rstrip("/").rsplit("/", 1)[-1]


# ----------------------------------------------------------------------------
# Wikidata erişimi
# ----------------------------------------------------------------------------
def build_edge_query(batch, inbound, outbound):
    vals = " ".join(f"wd:{q}" for q in batch)
    parts = []
    if inbound:
        props = " ".join(f"wdt:{p}" for p in inbound)
        parts.append(f'{{ VALUES ?p {{ {props} }} ?child ?p ?parent . BIND("in" AS ?dir) }}')
    if outbound:
        props = " ".join(f"wdt:{p}" for p in outbound)
        parts.append(f'{{ VALUES ?p {{ {props} }} ?parent ?p ?child . BIND("out" AS ?dir) }}')
    return f"""SELECT ?parent ?child ?p ?dir WHERE {{
  VALUES ?parent {{ {vals} }}
  {" UNION ".join(parts)}
  FILTER(STRSTARTS(STR(?child), "http://www.wikidata.org/entity/Q"))
}} LIMIT 50000"""


def build_meta_query(batch, langs):
    vals = " ".join(f"wd:{q}" for q in batch)
    sel = " ".join(f"(SAMPLE(?l_{l}) AS ?label_{l})" for l in langs)
    opt = "\n  ".join(
        f'OPTIONAL {{ ?item rdfs:label ?l_{l} FILTER(LANG(?l_{l})="{l}") }}' for l in langs)
    return f"""SELECT ?item {sel} (SAMPLE(?de) AS ?desc_en) (SAMPLE(?sl) AS ?sitelinks)
       (SAMPLE(?web) AS ?website)
       (GROUP_CONCAT(DISTINCT STRAFTER(STR(?inst), "entity/"); separator="|") AS ?p31)
WHERE {{
  VALUES ?item {{ {vals} }}
  {opt}
  OPTIONAL {{ ?item schema:description ?de FILTER(LANG(?de)="en") }}
  OPTIONAL {{ ?item wikibase:sitelinks ?sl }}
  OPTIONAL {{ ?item wdt:P31 ?inst }}
  OPTIONAL {{ ?item wdt:P856 ?web }}
}} GROUP BY ?item"""


class Wikidata:
    """Gerçek Wikidata istemcisi. Wikimedia politikası gereği User-Agent zorunlu."""

    def __init__(self, ua: str, pause: float = 1.0):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = ua
        self.pause = pause

    def _sparql(self, query):
        for attempt in range(4):
            r = self.s.post(WDQS, data={"query": query},
                            headers={"Accept": "application/sparql-results+json"},
                            timeout=120)
            if r.status_code == 200:
                time.sleep(self.pause)
                return r.json()["results"]["bindings"]
            if r.status_code in (429, 500, 502, 503, 504):
                try:
                    wait = int(r.headers.get("Retry-After", "0"))
                except ValueError:
                    wait = 0
                wait = wait or 10 * (attempt + 1)
                print(f"  WDQS {r.status_code}, {wait} sn bekleniyor...", file=sys.stderr)
                time.sleep(wait)
                continue
            r.raise_for_status()
        raise RuntimeError("WDQS art arda başarısız oldu")

    def edges(self, batch, inbound, outbound):
        try:
            rows = self._sparql(build_edge_query(batch, inbound, outbound))
        except (RuntimeError, requests.RequestException) as e:
            # Büyük sınıflarda zaman aşımı olursa grubu ikiye bölüp tekrar dene
            if len(batch) == 1:
                print(f"  UYARI: {batch[0]} genişletilemedi ({e}), atlanıyor", file=sys.stderr)
                return []
            mid = len(batch) // 2
            return (self.edges(batch[:mid], inbound, outbound) +
                    self.edges(batch[mid:], inbound, outbound))
        out = []
        for row in rows:
            out.append((qid_of(row["parent"]["value"]), qid_of(row["child"]["value"]),
                        qid_of(row["p"]["value"]), row["dir"]["value"]))
        return out

    def meta(self, batch, langs):
        res = {}
        for row in self._sparql(build_meta_query(batch, langs)):
            q = qid_of(row["item"]["value"])
            g = lambda k: row.get(k, {}).get("value", "")  # noqa: E731
            res[q] = {
                **{f"label_{l}": g(f"label_{l}") for l in langs},
                "desc_en": g("desc_en"),
                "sitelinks": int(g("sitelinks") or 0),
                "website": g("website"),
                "p31": [x for x in g("p31").split("|") if x],
            }
        return res

    def search(self, text, lang="en", limit=5):
        r = self.s.get(WD_API, params={
            "action": "wbsearchentities", "search": text, "language": lang,
            "uselang": lang, "type": "item", "limit": limit, "format": "json"}, timeout=60)
        r.raise_for_status()
        time.sleep(self.pause)
        return [(h["id"], h.get("label", ""), h.get("description", ""))
                for h in r.json().get("search", [])]


# ----------------------------------------------------------------------------
# IPTC Media Topics
# ----------------------------------------------------------------------------
def load_iptc_graph(ua: str, cache_dir: Path, local_file: str | None = None):
    from rdflib import Graph
    g = Graph()
    if local_file:
        g.parse(local_file)
        return g
    attempts = [
        (IPTC_BASE, {"Accept": "text/turtle"}, "turtle", ".ttl"),
        (IPTC_BASE + "?format=rdfxml", {"Accept": "application/rdf+xml"}, "xml", ".rdf"),
    ]
    last = None
    for url, hdr, fmt, ext in attempts:
        try:
            r = requests.get(url, headers={**hdr, "User-Agent": ua}, timeout=180)
            r.raise_for_status()
            g = Graph()
            g.parse(data=r.text, format=fmt)
            if len(g) > 1000:
                (cache_dir / f"iptc_mediatopic{ext}").write_text(r.text, encoding="utf-8")
                return g
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(
        f"IPTC Media Topics indirilemedi ({last}). https://cv.iptc.org/newscodes/mediatopic "
        "sayfasından Turtle dosyasını indirip --iptc-file ile ver.")


def classify_label(label: str, rules: dict, default: str) -> str:
    """Dal (2. seviye) ataması: ilk eşleşen merkez kazanır."""
    low = label.lower()
    for hub, kws in rules.items():
        if any(k in low for k in kws):
            return hub
    return default


def concept_hubs(label: str, compiled: dict) -> list:
    """Kavram düzeyi ek merkezler: kavramın kendi etiketi eşleşen TÜM merkezleri ekler."""
    low = label.lower()
    return [hub for hub, pats in compiled.items() if any(p.search(low) for p in pats)]


def iptc_seeds(g, icfg: dict):
    """IPTC alt ağaçlarındaki Wikidata eşlemelerini merkezlere ayırır.

    Her kavram önce dalının merkezini miras alır, sonra kendi etiketi
    concept_rules'taki kalıplarla eşleşen merkezleri EK olarak alır
    (ör. 'central bank' ekonomi dalında ama finans da eklenir -> köprü tohum).
    no_expand_branches'taki dallarda yalnızca ek merkez kazanmış kavramlar genişletilir.
    """
    import re
    from rdflib.namespace import SKOS

    def code(u):
        s = str(u)
        return s.rstrip("/").rsplit("/", 1)[-1] if "/mediatopic/" in s else None

    children = defaultdict(set)
    labels = defaultdict(dict)
    wd = defaultdict(set)
    for s, _, o in g.triples((None, SKOS.broader, None)):
        c, pa = code(s), code(o)
        if c and pa:
            children[pa].add(c)
    for s, _, o in g.triples((None, SKOS.narrower, None)):
        pa, c = code(s), code(o)
        if c and pa:
            children[pa].add(c)
    for s, _, o in g.triples((None, SKOS.prefLabel, None)):
        c = code(s)
        if c:
            labels[c][getattr(o, "language", None) or ""] = str(o)
    for pred, kind in ((SKOS.exactMatch, "exact"), (SKOS.closeMatch, "close")):
        for s, _, o in g.triples((None, pred, None)):
            c, o = code(s), str(o)
            if c and "wikidata.org/entity/Q" in o:
                wd[c].add((qid_of(o), kind))

    def label(c):
        d = labels.get(c, {})
        for lang in ("en-GB", "en-US", "en", ""):
            if lang in d:
                return d[lang]
        return ""

    def as_list(v):
        return list(v) if isinstance(v, (list, tuple)) else [v]

    rules = icfg.get("keyword_rules", {})
    compiled = {h: [re.compile(p) for p in pats]
                for h, pats in (icfg.get("concept_rules") or {}).items()}
    overrides = {str(k): as_list(v) for k, v in (icfg.get("overrides") or {}).items()}
    no_expand = {str(x) for x in (icfg.get("no_expand_branches") or [])}
    default = icfg.get("default_for_auto", "economy")
    seeds, review = [], []
    for root, mode in icfg["roots"].items():
        root = str(root)
        if root not in labels and root not in children:
            print(f"  UYARI: IPTC kökü {root} dosyada bulunamadı", file=sys.stderr)
        stack, seen = [(root, None, 0)], set()
        while stack:
            c, l2, level = stack.pop()
            if c in seen:
                continue
            seen.add(c)
            extra = []
            if c in overrides:
                hubs = overrides[c]
            else:
                if mode == "auto":
                    if c == root:
                        base = ["finance", "business", "economy"]
                    elif l2 in overrides:
                        base = overrides[l2]
                    else:
                        base = [classify_label(label(l2), rules, default)]
                else:
                    base = [mode]
                extra = [h for h in concept_hubs(label(c), compiled) if h not in base]
                hubs = base + extra
            in_no_expand = c in no_expand or (l2 in no_expand)
            expandable = not in_no_expand or bool(extra) or c in overrides
            matches = sorted(wd.get(c, ()))
            for q, kind in matches:
                seeds.append((q, hubs, f"iptc:medtop:{c}", kind, label(c), expandable))
            review.append({
                "medtop": c, "label": label(c), "level": level,
                "level2_branch": f"{l2} {label(l2)}" if l2 else "",
                "hubs": "|".join(hubs), "added_by_label": "|".join(extra),
                "expand": int(expandable),
                "wikidata": "|".join(f"{q}({k})" for q, k in matches)})
            for ch in children.get(c, ()):
                stack.append((ch, ch if c == root else l2, level + 1))
    return seeds, review


# ----------------------------------------------------------------------------
# Genişletme
# ----------------------------------------------------------------------------
def prune_reason(meta: dict, any_set: set, only_set: set) -> str:
    p31 = set(meta.get("p31") or [])
    hit = p31 & any_set
    if hit:
        return "p31:" + "|".join(sorted(hit))
    if p31 and p31 <= only_set:
        return "only-p31:" + "|".join(sorted(p31))
    return ""


def fetch_meta(wd, qids, langs, cache):
    todo = [q for q in qids if q not in cache]
    for b in chunks(todo, BATCH):
        got = wd.meta(b, langs)
        for q in b:
            cache[q] = got.get(q, {"p31": [], "sitelinks": 0})
    return {q: cache[q] for q in qids}


def expand(wd, nodes: dict, cfg: dict, depth: int, log=print):
    inbound = cfg["relations"].get("inbound") or []
    outbound = cfg["relations"].get("outbound") or []
    budget = int(cfg.get("max_new_per_hop_per_hub", 5000))
    fanout_cap = int(cfg.get("fanout_cap", 0) or 0)
    langs = cfg.get("languages", ["en", "tr"])
    any_set = set(cfg.get("prune_if_any_instance_of") or [])
    only_set = set(cfg.get("prune_if_only_instance_of") or [])
    meta_cache = {q: n.meta for q, n in nodes.items() if n.meta}
    edges = set()
    stats = []

    def expandable(n):
        return n.status == "kept" or (n.status == "seed" and n.expand)

    frontier = {q for q, n in nodes.items() if n.status == "seed" and n.expand}
    log(f"Genişletilmeyen tohum: {sum(1 for n in nodes.values() if n.status == 'seed' and not n.expand)}")
    for hop in range(1, depth + 1):
        if not frontier:
            break
        log(f"Adım {hop}: {len(frontier)} düğümden genişletiliyor...")
        cand = defaultdict(dict)        # child -> hub -> depth
        via = defaultdict(set)          # child -> {(parent, prop, dir)}
        fan = defaultdict(int)          # (parent, prop, dir) -> çocuk sayısı
        for b in chunks(sorted(frontier), BATCH):
            for parent, child, prop, direction in wd.edges(b, inbound, outbound):
                if direction == "in":
                    edges.add((child, prop, parent))
                else:
                    edges.add((parent, prop, child))
                key = (parent, prop, direction)
                if child not in via or key not in via[child]:
                    fan[key] += 1
                via[child].add(key)
                for hub, d in nodes[parent].depth.items():
                    if d + 1 < cand[child].get(hub, 10 ** 9):
                        cand[child][hub] = d + 1
        capped = {k for k, v in fan.items() if fanout_cap and v > fanout_cap}

        new_frontier = set()
        new_children = [c for c in cand if c not in nodes]
        meta = fetch_meta(wd, new_children, langs, meta_cache)

        # Var olan düğümlerde daha kısa yol bulunduysa güncelle
        improved = 0
        for c, hd in cand.items():
            if c in nodes:
                n = nodes[c]
                changed = False
                for hub, d in hd.items():
                    if d < n.depth.get(hub, 10 ** 9):
                        n.depth[hub] = d
                        changed = True
                if changed:
                    improved += 1
                    if expandable(n):
                        new_frontier.add(c)

        # Yeni düğümler: budama -> yaprak (sınırı aşan ebeveynden gelen) -> bütçe
        pruned = leaf = 0
        per_hub = defaultdict(list)
        leaf_hub = defaultdict(int)
        for c in new_children:
            m = meta.get(c, {})
            n = Node(qid=c, depth=dict(cand[c]), origin={"expand"}, meta=m)
            reason = prune_reason(m, any_set, only_set)
            if reason:
                n.status, n.reason = "pruned", reason
                pruned += 1
            elif capped and via[c] and via[c] <= capped:
                k = sorted(via[c])[0]
                n.status, n.reason = "leaf", f"fanout>{fanout_cap}:{k[0]}:{k[1]}"
                leaf += 1
                for hub in n.depth:
                    leaf_hub[hub] += 1
            nodes[c] = n
            if n.status not in ("pruned", "leaf"):
                for hub in n.depth:
                    per_hub[hub].append(c)

        within = set()
        hop_stat = {"hop": hop, "frontier": len(frontier), "candidates": len(cand),
                    "new": len(new_children), "pruned": pruned, "leaf": leaf,
                    "improved": improved,
                    "capped_parents": sorted(f"{k[0]}:{k[1]}:{fan[k]}" for k in capped),
                    "per_hub": {}}
        for hub in HUBS:
            ranked = sorted(per_hub.get(hub, []),
                            key=lambda q: (-(nodes[q].meta.get("sitelinks") or 0), q))
            keep = ranked[:budget]
            within.update(keep)
            hop_stat["per_hub"][hub] = {"new": len(ranked), "kept": len(keep),
                                        "overflow": max(0, len(ranked) - budget),
                                        "leaf": leaf_hub.get(hub, 0)}
        overflow = 0
        for c in new_children:
            n = nodes[c]
            if n.status in ("pruned", "leaf"):
                continue
            if c in within:
                n.status = "kept"
                new_frontier.add(c)
            else:
                n.status, n.reason = "overflow", f"budget>{budget}"
                overflow += 1
        hop_stat["overflow"] = overflow
        stats.append(hop_stat)
        log(f"  yeni={len(new_children)} budanan={pruned} yaprak={leaf} taşan={overflow} "
            f"güncellenen={improved} sınırı aşan ebeveyn={len(capped)} | " +
            " ".join(f"{h}={hop_stat['per_hub'][h]['kept']}" for h in HUBS))
        frontier = new_frontier
    return edges, stats


# ----------------------------------------------------------------------------
# Tohumlar
# ----------------------------------------------------------------------------
def collect_seeds(wd, cfg, iptc_graph):
    nodes: dict[str, Node] = {}
    review_rows = []

    def add(q, hubs, origin, expand=True):
        n = nodes.setdefault(q, Node(qid=q, status="seed", expand=False))
        for h in hubs:
            n.depth[h] = 0
        n.origin.add(origin)
        n.expand = n.expand or expand  # bir kökenden genişletilebilirse genişletilir

    iptc_review = []
    icfg = cfg.get("iptc") or {}
    if icfg.get("enabled", True) and iptc_graph is not None:
        seeds, iptc_review = iptc_seeds(iptc_graph, icfg)
        for q, hubs, origin, kind, lab, exp in seeds:
            if kind == "close" and not icfg.get("use_close_match", True):
                continue
            add(q, hubs, f"{origin}({kind})", exp)

    for hub, qids in (cfg.get("manual_seeds") or {}).items():
        for q in qids or []:
            add(q, [hub], "manual")

    for hub, texts in (cfg.get("resolve_labels") or {}).items():
        for t in texts or []:
            hits = wd.search(t)
            for i, (q, lab, desc) in enumerate(hits):
                review_rows.append({"role": "label-search", "query": t, "hub": hub,
                                    "rank": i + 1, "qid": q, "label": lab,
                                    "description": desc, "chosen": "yes" if i == 0 else ""})
            if hits:
                add(hits[0][0], [hub], f"label-search:{t}")
    return nodes, iptc_review, review_rows


# ----------------------------------------------------------------------------
# Çıktılar
# ----------------------------------------------------------------------------
def write_csv(path: Path, rows, fields):
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)


def write_outputs(out: Path, nodes, edges, stats, iptc_review, search_rows, cfg, excl_meta):
    langs = cfg.get("languages", ["en", "tr"])
    rows = []
    for q, n in sorted(nodes.items()):
        r = {"qid": q, "status": n.status, "reason": n.reason,
             "expand": int(n.expand) if n.status == "seed" else "",
             **{f"label_{l}": n.meta.get(f"label_{l}", "") for l in langs},
             "desc_en": n.meta.get("desc_en", ""), "sitelinks": n.meta.get("sitelinks", 0),
             "website": n.meta.get("website", ""), "p31": "|".join(n.meta.get("p31") or []),
             "origin": "|".join(sorted(n.origin))}
        hubs_hit = 0
        for h in HUBS:
            d = n.depth.get(h)
            r[f"d_{h}"] = "" if d is None else d
            r[f"s_{h}"] = 0 if d is None else round(1 / (1 + d), 3)
            hubs_hit += d is not None
        r["n_hubs"] = hubs_hit
        r["bridge"] = int(hubs_hit >= 2)
        rows.append(r)
    fields = (["qid", "status", "reason", "expand"] + [f"label_{l}" for l in langs] +
              ["desc_en", "sitelinks", "website", "p31", "origin"] +
              [f"d_{h}" for h in HUBS] + [f"s_{h}" for h in HUBS] + ["n_hubs", "bridge"])
    write_csv(out / "nodes.csv", rows, fields)
    write_csv(out / "edges.csv",
              [{"src": s, "prop": p, "dst": d} for s, p, d in sorted(edges)],
              ["src", "prop", "dst"])

    seed_rows = [r for r in rows if r["status"] == "seed"]
    seed_review = [{"role": "seed", "qid": r["qid"],
                    "hubs": "|".join(h for h in HUBS if r[f"d_{h}"] == 0),
                    "origin": r["origin"], "expand": r["expand"], "label": r.get("label_en", ""),
                    "description": r["desc_en"], "p31": r["p31"]} for r in seed_rows]
    for q, m in excl_meta.items():
        seed_review.append({"role": "prune-class", "qid": q, "label": m.get("label_en", ""),
                            "description": m.get("desc_en", "")})
    seed_review += search_rows
    write_csv(out / "seed_review.csv", seed_review,
              ["role", "qid", "hubs", "origin", "expand", "label", "description", "p31",
               "query", "hub", "rank", "chosen"])
    if iptc_review:
        write_csv(out / "iptc_hub_review.csv", iptc_review,
                  ["medtop", "label", "level", "level2_branch", "hubs", "added_by_label",
                   "expand", "wikidata"])

    summary = {
        "nodes_total": len(rows),
        "by_status": {s: sum(r["status"] == s for r in rows)
                      for s in ("seed", "kept", "leaf", "pruned", "overflow")},
        "by_hub_kept_or_seed": {h: sum(1 for r in rows if r[f"d_{h}"] != ""
                                       and r["status"] in ("seed", "kept", "leaf")) for h in HUBS},
        "bridges_kept": sum(1 for r in rows if r["bridge"] and r["status"] in ("seed", "kept", "leaf")),
        "edges": len(edges),
        "hops": stats,
    }
    (out / "stats.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                    encoding="utf-8")
    return summary


def write_p31_top(out: Path, nodes, wd, langs, cache, top=60):
    """En sık P31 (örneği) sınıflarını etiketleriyle raporlar: budama/varlık kuralı yazmak için."""
    from collections import Counter
    cnt = defaultdict(Counter)
    for n in nodes.values():
        for c in n.meta.get("p31") or ["(yok)"]:
            cnt[c][n.status] += 1
    order = sorted(cnt, key=lambda c: -sum(v for k, v in cnt[c].items() if k != "seed"))[:top]
    labs = fetch_meta(wd, [c for c in order if c.startswith("Q")], langs, cache)
    rows = [{"p31": c, "label_en": labs.get(c, {}).get("label_en", ""),
             "desc_en": labs.get(c, {}).get("desc_en", ""),
             "total": sum(cnt[c].values()), **{s: cnt[c].get(s, 0) for s in
                                                ("seed", "kept", "leaf", "pruned", "overflow")}}
            for c in order]
    write_csv(out / "p31_top.csv", rows, ["p31", "label_en", "desc_en", "total", "seed", "kept",
                                          "leaf", "pruned", "overflow"])


# ----------------------------------------------------------------------------
# Ana akış
# ----------------------------------------------------------------------------
def run(cfg, out: Path, depth: int, wd, iptc_graph, log=print):
    out.mkdir(parents=True, exist_ok=True)
    nodes, iptc_review, search_rows = collect_seeds(wd, cfg, iptc_graph)
    log(f"Tohum: {len(nodes)} kayıt " +
        " ".join(f"{h}={sum(1 for n in nodes.values() if n.depth.get(h) == 0)}" for h in HUBS))
    langs = cfg.get("languages", ["en", "tr"])
    cache = {}
    seed_meta = fetch_meta(wd, list(nodes), langs, cache)
    for q, m in seed_meta.items():
        nodes[q].meta = m
    excl = list(dict.fromkeys((cfg.get("prune_if_any_instance_of") or []) +
                              (cfg.get("prune_if_only_instance_of") or [])))
    excl_meta = fetch_meta(wd, excl, langs, cache)
    edges, stats = expand(wd, nodes, cfg, depth, log=log)
    summary = write_outputs(out, nodes, edges, stats, iptc_review, search_rows, cfg, excl_meta)
    write_p31_top(out, nodes, wd, langs, cache, top=int(cfg.get("p31_report_top", 60)))
    log(json.dumps({k: v for k, v in summary.items() if k != "hops"}, ensure_ascii=False))
    return summary


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--out", default="out")
    ap.add_argument("--depth", type=int, default=None)
    ap.add_argument("--iptc-file", default=None, help="Yerel IPTC Media Topics (ttl/rdf)")
    ap.add_argument("--no-iptc", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        import selftest
        sys.exit(selftest.main())
    cfg = yaml.safe_load(Path(a.config).read_text(encoding="utf-8"))
    ua = cfg.get("user_agent", "")
    if not ua or "KULLANICI" in ua:
        sys.exit("config.yaml içindeki user_agent alanına kendi repo adresini/e-postanı yaz "
                 "(Wikimedia bunu zorunlu tutuyor).")
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    depth = a.depth if a.depth is not None else int(cfg.get("depth", 2))
    wd = Wikidata(ua, pause=float(cfg.get("pause_seconds", 1.0)))
    g = None
    if not a.no_iptc and (cfg.get("iptc") or {}).get("enabled", True):
        g = load_iptc_graph(ua, out, a.iptc_file)
    run(cfg, out, depth, wd, g)


if __name__ == "__main__":
    main()
