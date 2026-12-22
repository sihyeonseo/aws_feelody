"""상장기업 지식그래프 (RDF, rdflib) + SPARQL 질의 + Neo4j 적재용 행.

노드: 기업 · 시장 · 업종 · 대분류 · 지역 · 제품 키워드(MIN_KEYWORD_COMPANIES곳 이상에 나온 것만)
관계: 기업 -listedOn-> 시장, -inIndustry-> 업종 -inSector(skos:broader)-> 대분류, -locatedIn-> 지역, -mentions-> 키워드
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from urllib.parse import quote

from rdflib import RDF, RDFS, Graph, Literal, Namespace, URIRef
from rdflib.namespace import SKOS, XSD

from .kind import Company

FK = Namespace("https://github.com/sihyeonseo/aws_feelody/finance_kg/ontology#")
BASE = "https://github.com/sihyeonseo/aws_feelody/finance_kg/kg/"
ONTOLOGY = Path(__file__).with_name("ontology.ttl")
MIN_KEYWORD_COMPANIES = 3
NS = {"fk": FK, "skos": SKOS, "rdfs": RDFS}
LABELS = {FK.Company: "Company", FK.Market: "Market", FK.Industry: "Industry", FK.Sector: "Sector",
          FK.Region: "Region", FK.Keyword: "Keyword"}
RELS = {"listedOn": "LISTED_ON", "inIndustry": "IN_INDUSTRY", "inSector": "IN_SECTOR", "locatedIn": "LOCATED_IN",
        "mentions": "MENTIONS"}


def iri(kind: str, key: str) -> URIRef:
    return URIRef(f"{BASE}{kind}/{quote(key, safe='')}")


def shared_keywords(companies: list[Company]) -> set[str]:
    cnt = Counter(k for c in companies for k in c.keywords)
    return {k for k, v in cnt.items() if v >= MIN_KEYWORD_COMPANIES}


def build_graph(companies: list[Company]) -> Graph:
    g = Graph()
    g.bind("fk", FK)
    g.bind("skos", SKOS)
    g.parse(ONTOLOGY, format="turtle")
    keep = shared_keywords(companies)
    for c in companies:
        co = iri("company", c.ticker)
        g.add((co, RDF.type, FK.Company))
        g.add((co, FK.ticker, Literal(c.ticker)))
        g.add((co, FK.name, Literal(c.name)))
        g.add((co, RDFS.label, Literal(c.name)))
        g.add((co, FK.listingDate, Literal(c.listed, datatype=XSD.date)))
        if c.fiscal_month:
            g.add((co, FK.fiscalMonth, Literal(c.fiscal_month, datatype=XSD.integer)))
        g.add((co, FK.products, Literal(c.products)))
        for kind, key, cls, pred in (("market", c.market, FK.Market, FK.listedOn),
                                     ("industry", c.industry, FK.Industry, FK.inIndustry),
                                     ("region", c.region, FK.Region, FK.locatedIn)):
            n = iri(kind, key)
            g.add((n, RDF.type, cls))
            g.add((n, RDFS.label, Literal(key)))
            g.add((co, pred, n))
        ind, sec = iri("industry", c.industry), iri("sector", c.sector)
        g.add((ind, SKOS.prefLabel, Literal(c.industry, lang="ko")))
        g.add((ind, SKOS.inScheme, FK.IndustryScheme))
        g.add((sec, RDF.type, FK.Sector))
        g.add((sec, RDFS.label, Literal(c.sector)))
        g.add((sec, SKOS.prefLabel, Literal(c.sector, lang="ko")))
        g.add((sec, SKOS.topConceptOf, FK.IndustryScheme))
        g.add((ind, FK.inSector, sec))
        g.add((ind, SKOS.broader, sec))
        for k in c.keywords:
            if k in keep:
                kw = iri("keyword", k)
                g.add((kw, RDF.type, FK.Keyword))
                g.add((kw, RDFS.label, Literal(k)))
                g.add((co, FK.mentions, kw))
    return g


Q_STATS = "SELECT ?cls (COUNT(DISTINCT ?x) AS ?n) WHERE { ?x a ?cls . FILTER(STRSTARTS(STR(?cls), STR(fk:))) } GROUP BY ?cls"

# 키워드를 언급한 기업의 대분류 · 시장 분포 (기업 → 키워드, 기업 → 업종 → 대분류)
Q_KEYWORD_PROFILE = """
SELECT ?sec ?mkt (COUNT(DISTINCT ?co) AS ?n) WHERE {
  ?co fk:mentions ?kw ; fk:inIndustry/fk:inSector ?s ; fk:listedOn ?m .
  ?s rdfs:label ?sec . ?m rdfs:label ?mkt .
} GROUP BY ?sec ?mkt ORDER BY DESC(?n) ?sec ?mkt
"""

# 같은 제품 키워드를 공유하지만 업종이 다른 기업 쌍의 수 (업종 분류로는 안 보이는 연결)
Q_CROSS_INDUSTRY = """
SELECT ?kl (COUNT(DISTINCT ?ia) AS ?industries) (COUNT(DISTINCT ?a) AS ?companies) WHERE {
  ?a fk:mentions ?kw ; fk:inIndustry ?ia .
  ?kw rdfs:label ?kl .
} GROUP BY ?kl HAVING (COUNT(DISTINCT ?a) >= 10) ORDER BY DESC(?industries) DESC(?companies) ?kl LIMIT 10
"""


class CompanyGraph:
    def __init__(self, companies: list[Company]):
        self.companies = companies
        self.g = build_graph(companies)

    def stats(self) -> dict:
        nodes = {str(r.cls).split("#")[-1]: int(r.n) for r in self.g.query(Q_STATS, initNs=NS)}
        rels = {p: sum(1 for _ in self.g.triples((None, FK[p], None))) for p in RELS}
        return {"triples": len(self.g), "nodes": nodes, "relations": rels}

    def keyword_profile(self, keyword: str) -> list[dict]:
        rows = self.g.query(Q_KEYWORD_PROFILE, initNs=NS, initBindings={"kw": iri("keyword", keyword)})
        return [{"sector": str(r.sec), "market": str(r.mkt), "companies": int(r.n)} for r in rows]

    def cross_industry_keywords(self) -> list[dict]:
        return [{"keyword": str(r.kl), "industries": int(r.industries), "companies": int(r.companies)}
                for r in self.g.query(Q_CROSS_INDUSTRY, initNs=NS)]

    def neo4j_rows(self) -> dict:
        nodes = []
        for cls, lab in LABELS.items():
            for x in self.g.subjects(RDF.type, cls):
                props = {"id": str(x), "name": str(self.g.value(x, RDFS.label))}
                if cls == FK.Company:
                    props["ticker"] = str(self.g.value(x, FK.ticker))
                    props["listed"] = str(self.g.value(x, FK.listingDate))
                nodes.append({"label": lab, "props": props})
        rels = [{"type": t, "src": str(s), "dst": str(o)} for p, t in RELS.items()
                for s, o in self.g.subject_objects(FK[p])]
        return {"nodes": nodes, "rels": rels}
