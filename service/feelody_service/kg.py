"""곡 카드 → 지식그래프 (RDF, rdflib). 스키마는 ontology/feelody.ttl (OWL + SKOS).

노드: 곡(2,242) · 가수 · 감정 단어 · 감정 묶음(11) · 연대
관계: 곡 -performedBy-> 가수, 곡 -expresses-> 감정 단어 -inGroup(skos:broader)-> 감정 묶음, 곡 -inDecade-> 연대

쓰임
- GET /graph/stats, /graph/related, /graph/artist: SPARQL 질의 (값은 initBindings로 넘긴다. 문자열을 질의에 이어 붙이지 않는다)
- /recommend 응답의 근거 경로: 일기 감정 단어 → 감정 묶음 ← 곡 감정 단어 (evidence_paths)
- scripts/kg_neo4j.py: 같은 그래프를 Neo4j로 옮겨 Cypher로 검사한다 (CI의 Neo4j 컨테이너)
곡 카드 파일만 쓴다(가사 없음). 시작할 때 메모리에 만든다(서버·비용 없음).
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from urllib.parse import quote

from rdflib import RDF, RDFS, Graph, Literal, Namespace, URIRef
from rdflib.namespace import SKOS, XSD

from .emotions import GROUPS, group_of

FE = Namespace("https://github.com/sihyeonseo/aws_feelody/ontology#")
BASE = "https://github.com/sihyeonseo/aws_feelody/kg/"
ONTOLOGY = Path(__file__).with_name("ontology") / "feelody.ttl"
GROUP_IDS = {g: f"g{i + 1:02d}" for i, g in enumerate(GROUPS)}


def song_iri(card_id: str) -> URIRef:
    return URIRef(f"{BASE}song/{card_id}")


def artist_iri(name: str) -> URIRef:
    return URIRef(f"{BASE}artist/{quote(name.strip(), safe='')}")


def emotion_iri(word: str) -> URIRef:
    return URIRef(f"{BASE}emotion/{quote(word.strip(), safe='')}")


def group_iri(group: str) -> URIRef:
    return URIRef(f"{BASE}group/{GROUP_IDS[group]}")


def decade_of(year: int | None) -> str | None:
    return f"{year // 10 * 10}s" if year else None


def build_graph(cards: list[dict]) -> Graph:
    g = Graph()
    g.bind("fe", FE)
    g.bind("skos", SKOS)
    g.parse(ONTOLOGY, format="turtle")
    for name, gid in GROUP_IDS.items():
        n = group_iri(name)
        g.add((n, RDF.type, FE.EmotionGroup))
        g.add((n, SKOS.prefLabel, Literal(name, lang="ko")))
        g.add((n, SKOS.inScheme, FE.EmotionScheme))
        g.add((n, SKOS.topConceptOf, FE.EmotionScheme))
    seen_emotions: set[str] = set()
    for c in cards:
        s = c["songs"][0]
        song = song_iri(c["id"])
        g.add((song, RDF.type, FE.Song))
        g.add((song, FE.title, Literal(s["title"])))
        g.add((song, RDFS.label, Literal(f"{s['title']} - {s['artist']}")))
        artist = artist_iri(s["artist"])
        g.add((artist, RDF.type, FE.Artist))
        g.add((artist, RDFS.label, Literal(s["artist"].strip())))
        g.add((song, FE.performedBy, artist))
        if s.get("year"):
            g.add((song, FE.year, Literal(int(s["year"]), datatype=XSD.integer)))
            dec = URIRef(f"{BASE}decade/{decade_of(int(s['year']))}")
            g.add((dec, RDF.type, FE.Decade))
            g.add((dec, RDFS.label, Literal(decade_of(int(s["year"])))))
            g.add((song, FE.inDecade, dec))
        for key in ("valence", "energy"):
            if c.get(key) is not None:
                g.add((song, FE[key], Literal(int(c[key]), datatype=XSD.integer)))
        g.add((song, FE.arc, Literal(c["arc"])))
        for w in c["emotions"]:
            w = w.strip()
            if not w:
                continue
            e = emotion_iri(w)
            g.add((song, FE.expresses, e))
            if w not in seen_emotions:
                seen_emotions.add(w)
                g.add((e, RDF.type, FE.Emotion))
                g.add((e, SKOS.prefLabel, Literal(w, lang="ko")))
                g.add((e, SKOS.inScheme, FE.EmotionScheme))
                grp = group_of(w)
                if grp:
                    g.add((e, FE.inGroup, group_iri(grp)))
                    g.add((e, SKOS.broader, group_iri(grp)))
    return g


Q_STATS = """
SELECT ?cls (COUNT(DISTINCT ?x) AS ?n) WHERE { ?x a ?cls . FILTER(STRSTARTS(STR(?cls), STR(fe:))) } GROUP BY ?cls
"""

# 같은 감정 묶음을 많이 공유하는 곡 (곡 → 감정 단어 → 묶음 ← 감정 단어 ← 다른 곡, 2단계 경로)
Q_RELATED = """
SELECT ?other ?label (COUNT(DISTINCT ?grp) AS ?shared) (GROUP_CONCAT(DISTINCT ?gl; separator="|") AS ?groups) WHERE {
  ?song fe:expresses/fe:inGroup ?grp .
  ?other fe:expresses/fe:inGroup ?grp ; rdfs:label ?label .
  ?grp skos:prefLabel ?gl .
  FILTER(?other != ?song)
} GROUP BY ?other ?label ORDER BY DESC(?shared) ?label
"""

# 가수의 감정 묶음 분포
Q_ARTIST = """
SELECT ?gl (COUNT(DISTINCT ?song) AS ?n) WHERE {
  ?song fe:performedBy ?artist ; fe:expresses/fe:inGroup ?grp .
  ?grp skos:prefLabel ?gl .
} GROUP BY ?gl ORDER BY DESC(?n) ?gl
"""

Q_ARTIST_SONGS = "SELECT (COUNT(DISTINCT ?song) AS ?n) WHERE { ?song fe:performedBy ?artist . }"

NS = {"fe": FE, "skos": SKOS, "rdfs": RDFS}


class SongGraph:
    def __init__(self, cards: list[dict]):
        self.g = build_graph(cards)
        self.cards = {c["id"]: c for c in cards}

    def stats(self) -> dict:
        counts = {str(r.cls).split("#")[-1]: int(r.n) for r in self.g.query(Q_STATS, initNs=NS)}
        return {"triples": len(self.g), "nodes": counts,
                "relations": {p: sum(1 for _ in self.g.triples((None, FE[p], None)))
                              for p in ("performedBy", "expresses", "inGroup", "inDecade")}}

    def related(self, card_id: str, limit: int = 10) -> list[dict]:
        if card_id not in self.cards:
            raise KeyError(card_id)
        mine = set(self.cards[card_id]["emotions"])
        rows = self.g.query(Q_RELATED, initNs=NS, initBindings={"song": song_iri(card_id)})
        out = []
        for r in rows:
            cid = str(r.other).rsplit("/", 1)[-1]
            exact = sorted(mine & set(self.cards[cid]["emotions"]))
            out.append({"card_id": cid, "label": str(r.label), "shared_groups": sorted(str(r.groups).split("|")),
                        "shared_emotions": exact})
        # 공유 묶음 수 → 같은 감정 단어 수 순서 (SPARQL은 묶음 수까지 정렬)
        out.sort(key=lambda x: (-len(x["shared_groups"]), -len(x["shared_emotions"]), x["label"]))
        return out[:limit]

    def artist_profile(self, artist: str) -> dict:
        a = artist_iri(artist)
        n = int(next(iter(self.g.query(Q_ARTIST_SONGS, initNs=NS, initBindings={"artist": a}))).n)
        if n == 0:
            raise KeyError(artist)
        groups = [{"group": str(r.gl), "songs": int(r.n)} for r in self.g.query(Q_ARTIST, initNs=NS,
                                                                                  initBindings={"artist": a})]
        return {"artist": artist.strip(), "songs": n, "groups": groups}

    def neo4j_rows(self) -> dict:
        """Neo4j로 옮길 노드·관계 (scripts/kg_neo4j.py). RDF의 IRI를 노드 id로 쓴다."""
        lab = {FE.Song: "Song", FE.Artist: "Artist", FE.Emotion: "Emotion", FE.EmotionGroup: "EmotionGroup",
               FE.Decade: "Decade"}
        nodes: dict[str, dict] = {}
        for cls, name in lab.items():
            for x in self.g.subjects(RDF.type, cls):
                props = {"id": str(x)}
                label = self.g.value(x, SKOS.prefLabel) or self.g.value(x, RDFS.label)
                props["name"] = str(label) if label is not None else str(x).rsplit("/", 1)[-1]
                if cls == FE.Song:
                    props["title"] = str(self.g.value(x, FE.title))
                    for k in ("year", "valence", "energy"):
                        v = self.g.value(x, FE[k])
                        if v is not None:
                            props[k] = int(v)
                nodes[str(x)] = {"label": name, "props": props}
        rels = [{"type": p.upper() if p != "inGroup" else "IN_GROUP", "src": str(s), "dst": str(o)}
                for p in ("performedBy", "expresses", "inGroup", "inDecade")
                for s, o in self.g.subject_objects(FE[p])]
        for r in rels:
            r["type"] = {"PERFORMEDBY": "PERFORMED_BY", "EXPRESSES": "EXPRESSES", "INDECADE": "IN_DECADE"}.get(
                r["type"], r["type"])
        return {"nodes": list(nodes.values()), "rels": rels}


def evidence_paths(diary_emotions: Iterable[str], song_emotions: Iterable[str], limit: int = 3) -> list[dict]:
    """추천 근거 경로: 일기 감정 단어 → 감정 묶음 ← 곡 감정 단어. 같은 단어면 묶음 없이 바로 잇는다."""
    song_by_group: dict[str, list[str]] = {}
    song_set = [w.strip() for w in song_emotions]
    for w in song_set:
        grp = group_of(w)
        if grp:
            song_by_group.setdefault(grp, []).append(w)
    paths, used = [], set()
    for d in diary_emotions:
        d = d.strip()
        if d in song_set:
            paths.append({"diary": d, "group": group_of(d), "song": d, "exact": True})
            used.add(d)
            continue
        grp = group_of(d)
        for w in song_by_group.get(grp, []):
            if (d, w) not in used:
                paths.append({"diary": d, "group": grp, "song": w, "exact": False})
                used.add((d, w))
                break
    paths.sort(key=lambda p: not p["exact"])
    return paths[:limit]


def group_distribution(cards: list[dict]) -> Counter:
    return Counter(group_of(w) for c in cards for w in c["emotions"] if group_of(w))
