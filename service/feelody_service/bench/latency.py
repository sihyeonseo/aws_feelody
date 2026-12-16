"""노드별 지연 측정: 실제 모델로 그래프를 돌린다 (동작 확인용 문장, 품질 평가 아님).

    FEELODY_MODELS_DIR=/opt/models python -m feelody_service.bench.latency --out latency.json [--reranker onnx]
"""
from __future__ import annotations

import argparse
import json
import os
import resource
import statistics
import time
from dataclasses import replace

from ..config import Settings
from ..graph import Recommender, load_components
from .sanity_inputs import SANITY_INPUTS


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--reranker", default=None)
    ap.add_argument("--explain", default=None)
    a = ap.parse_args()
    s = Settings()
    if a.reranker:
        s = replace(s, reranker=a.reranker)
    if a.explain:
        s = replace(s, explain_mode=a.explain)
    t = time.perf_counter()
    rec = Recommender(load_components(s))
    load_s = time.perf_counter() - t
    runs = []
    for text in SANITY_INPUTS:
        out = rec.recommend(text)
        runs.append({"timings_ms": out["timings_ms"], "attempts": out["attempts"], "fallback": out["fallback"],
                     "top": [r["title"] + " - " + r["artist"] for r in out["results"]],
                     "card": out["card"].model_dump() if out["card"] else None,
                     "reasons": [r["reason"] for r in out["results"]]})
    nodes = ["analyze", "retrieve", "rerank", "explain", "total"]
    summ = {n: {"p50_ms": round(statistics.median([r["timings_ms"].get(n, 0) for r in runs])),
                "max_ms": round(max(r["timings_ms"].get(n, 0) for r in runs))} for n in nodes}
    res = {"cpus": os.cpu_count(), "load_s": round(load_s, 2), "llm": rec.c.llm.name,
           "reranker": rec.c.reranker.name, "explain": s.explain_mode, "nodes": summ,
           "fallback_count": sum(r["fallback"] for r in runs), "retries": sum(r["attempts"] - 1 for r in runs),
           "peak_rss_mb": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024), "runs": runs}
    open(a.out, "w", encoding="utf-8").write(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps({k: v for k, v in res.items() if k != "runs"}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
