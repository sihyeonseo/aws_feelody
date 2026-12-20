"""retrieve 노드: 곡 카드에 대한 하이브리드 검색 (BM25 + KoE5/FAISS, LangChain EnsembleRetriever).

- 곡 카드 문장(감정 단어 + 흐름 + 요약)을 문서로 쓴다. 가사는 쓰지 않는다.
- FAISS 인덱스는 이미지를 만들 때 미리 만든다(scripts/build_index.py). 실행 중에는 읽기만 한다.
- BM25는 한국어 어절 안의 글자 bigram으로 토큰화한다(이전 Hybrid 연구와 같은 방식). 2,242개라 시작할 때 만든다.
- 두 순위를 가중 RRF(EnsembleRetriever)로 합쳐 상위 20곡을 넘긴다.
"""
from __future__ import annotations

import json
import re
import warnings
from pathlib import Path

from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings

with warnings.catch_warnings():
    warnings.simplefilter("ignore", DeprecationWarning)
    from langchain_classic.retrievers import EnsembleRetriever
    from langchain_community.retrievers import BM25Retriever
    from langchain_community.vectorstores import FAISS
    from langchain_community.vectorstores.utils import DistanceStrategy

from .schemas import card_text

_WORD = re.compile(r"[0-9A-Za-z가-힣]+")


def bigram_tokens(text: str) -> list[str]:
    toks = []
    for w in _WORD.findall(text.lower()):
        toks.extend([w] if len(w) < 2 else [w[i:i + 2] for i in range(len(w) - 1)])
    return toks


def song_documents(cards: list[dict]) -> list[Document]:
    docs = []
    for c in cards:
        s = c["songs"][0]
        docs.append(Document(page_content=card_text(c), id=c["id"], metadata={
            "card_id": c["id"], "title": s["title"], "artist": s["artist"], "year": s.get("year"),
            "emotions": c["emotions"], "arc": c["arc"], "valence": c["valence"], "energy": c["energy"]}))
    return docs


def build_faiss(docs: list[Document], embeddings: Embeddings, out_dir: Path) -> FAISS:
    vs = FAISS.from_documents(docs, embeddings, distance_strategy=DistanceStrategy.MAX_INNER_PRODUCT,
                              ids=[d.id for d in docs])
    out_dir.mkdir(parents=True, exist_ok=True)
    vs.save_local(str(out_dir))
    (out_dir / "meta.json").write_text(json.dumps({"n_docs": len(docs), "embeddings": getattr(
        embeddings, "name", type(embeddings).__name__)}, ensure_ascii=False), encoding="utf-8")
    return vs


def load_faiss(index_dir: Path, embeddings: Embeddings) -> FAISS:
    # 직접 만든 인덱스만 읽는다(docstore가 pickle이라 외부 파일은 읽지 않는다).
    return FAISS.load_local(str(index_dir), embeddings, allow_dangerous_deserialization=True,
                            distance_strategy=DistanceStrategy.MAX_INNER_PRODUCT)


class HybridSongRetriever:
    """BM25와 밀집 검색을 묶은 EnsembleRetriever. 결과에 RRF 점수와 각 검색의 순위를 붙인다."""

    def __init__(self, docs: list[Document], vectorstore: FAISS, k: int = 20, per_retriever_k: int = 50,
                 bm25_weight: float = 0.3, rrf_c: int = 60):
        self.k, self.rrf_c = k, rrf_c
        self.weights = [bm25_weight, 1.0 - bm25_weight]
        self.bm25 = BM25Retriever.from_documents(docs, preprocess_func=bigram_tokens, k=per_retriever_k)
        self.dense = vectorstore.as_retriever(search_kwargs={"k": per_retriever_k})
        self.ensemble = EnsembleRetriever(retrievers=[self.bm25, self.dense], weights=self.weights, c=rrf_c,
                                          id_key="card_id")

    def search(self, query: str, allowed: set[str] | None = None) -> list[dict]:
        """allowed가 있으면 그 곡 id만 남긴다(SQL 연도 조건, songs_db.py). 거른 뒤 상위 k곡을 자른다."""
        bm = [d.metadata["card_id"] for d in self.bm25.invoke(query)]
        de = [d.metadata["card_id"] for d in self.dense.invoke(query)]
        fused = [d for d in self.ensemble.invoke(query) if allowed is None or d.metadata["card_id"] in allowed]
        fused = fused[: self.k]
        out = []
        for d in fused:
            cid = d.metadata["card_id"]
            score = sum(w / (r.index(cid) + 1 + self.rrf_c) for w, r in zip(self.weights, (bm, de)) if cid in r)
            out.append({**d.metadata, "text": d.page_content, "retrieval_score": round(score, 6),
                        "bm25_rank": bm.index(cid) + 1 if cid in bm else None,
                        "dense_rank": de.index(cid) + 1 if cid in de else None})
        return out

    def search_single(self, query: str, which: str) -> list[dict]:
        """평가용: BM25만 또는 밀집 검색만의 상위 k곡 (rag_eval.py에서 하이브리드와 비교)."""
        r = {"bm25": self.bm25, "dense": self.dense}[which]
        return [{**d.metadata, "text": d.page_content} for d in r.invoke(query)[: self.k]]
