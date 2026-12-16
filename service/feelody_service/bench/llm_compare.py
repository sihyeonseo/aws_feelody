"""analyze 노드 후보 LLM 비교: 동작 확인용 문장으로 지연과 JSON 성공률을 잰다 (품질 평가가 아니다).

    python -m feelody_service.bench.llm_compare --models <dir with */*.gguf> --out results.json

모드
  schema : 서비스와 같은 설정 (JSON 스키마 제약 디코딩 + pydantic 검증)
  free   : 제약 없이 생성 (모델 자체의 JSON 준수 능력 참고용, Qwen3 하이브리드는 /no_think)
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import time
from pathlib import Path

from ..llm import LlamaCppLLM, build_card_prompt, parse_card
from ..schemas import CARD_JSON_SCHEMA
from .candidates import LLM_CANDIDATES
from .sanity_inputs import SANITY_INPUTS


def hangul_only(words: list[str]) -> bool:
    return all(w and all("가" <= ch <= "힣" or ch == " " for ch in w) for w in words)


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(round(q * (len(xs) - 1))))] if xs else None


def run_one(path: Path, cand: dict, modes: list[str], threads: int) -> dict:
    llm = LlamaCppLLM(path, n_ctx=2048, n_threads=threads)
    res = {"key": cand["key"], "file": path.name, "size_mb": round(path.stat().st_size / 2**20),
           "params_b": cand["params_b"], "load_s": round(llm.load_s, 2), "modes": {}}
    for mode in modes:
        rows = []
        for i, text in enumerate(SANITY_INPUTS):
            prompt = build_card_prompt(text, 2000)
            if mode == "free" and cand.get("no_think"):
                prompt += "\n/no_think"
            t = time.perf_counter()
            out = llm.llm.create_chat_completion(
                messages=[{"role": "user", "content": prompt}], temperature=0.2, top_p=0.9, max_tokens=400,
                **({"response_format": {"type": "json_object", "schema": CARD_JSON_SCHEMA}} if mode == "schema" else {}))
            dt = time.perf_counter() - t
            content = out["choices"][0]["message"]["content"] or ""
            card = parse_card(content)
            rows.append({"i": i, "latency_s": round(dt, 2), "ok": card is not None,
                         "prompt_tokens": out["usage"]["prompt_tokens"], "completion_tokens": out["usage"]["completion_tokens"],
                         "card": card.model_dump() if card else None, "raw_head": None if card else content[:200]})
        lat = [r["latency_s"] for r in rows]
        ok = [r for r in rows if r["ok"]]
        gen_tps = [r["completion_tokens"] / r["latency_s"] for r in rows if r["latency_s"] > 0]
        res["modes"][mode] = {
            "json_ok": f"{len(ok)}/{len(rows)}", "json_ok_rate": round(len(ok) / len(rows), 3),
            "latency_p50_s": round(statistics.median(lat), 2), "latency_p90_s": pct(lat, 0.9),
            "latency_max_s": max(lat), "tokens_per_s": round(statistics.median(gen_tps), 1),
            "emotions_hangul_only": f"{sum(hangul_only(r['card']['emotions']) for r in ok)}/{len(ok)}",
            "rows": rows}
    del llm
    return res


def choose(results: list[dict], p90_limit: float = 15.0) -> dict:
    """candidates.py 맨 위에 적은 규칙 그대로."""
    ok = [r for r in results if "modes" in r and r["modes"]["schema"]["json_ok_rate"] == 1.0
          and r["modes"]["schema"]["latency_p90_s"] <= p90_limit]
    if not ok:
        return {"chosen": None, "rule": f"조건(JSON 100%, p90 ≤ {p90_limit}s)을 만족하는 모델 없음"}
    best = sorted(ok, key=lambda r: (-r["params_b"], r["modes"]["schema"]["latency_p50_s"]))[0]
    return {"chosen": best["key"], "rule": f"JSON 100% & analyze p90 ≤ {p90_limit}s 중 가장 큰 모델"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, help="hf_fetch.py --out 폴더")
    ap.add_argument("--out", required=True)
    ap.add_argument("--modes", nargs="+", default=["schema", "free"])
    ap.add_argument("--threads", type=int, default=0)
    a = ap.parse_args()
    root = Path(a.models)
    fetched = {f["key"]: f for f in json.loads((root / "fetched.json").read_text())} if (root / "fetched.json").exists() else {}
    results = []
    for cand in LLM_CANDIDATES:
        files = sorted((root / cand["key"]).rglob("*.gguf"))
        if not files:
            results.append({"key": cand["key"], "error": fetched.get(cand["key"], {}).get("error", "파일 없음")})
            continue
        print("==", cand["key"], flush=True)
        try:
            r = run_one(files[0], cand, a.modes, a.threads)
        except Exception as e:  # noqa: BLE001
            r = {"key": cand["key"], "error": f"{type(e).__name__}: {e}"[:300]}
        r.update({k: fetched[cand["key"]][k] for k in ("repo", "license", "origin", "origin_license") if k in fetched.get(cand["key"], {})})
        results.append(r)
        print(json.dumps({k: v for k, v in r.items() if k != "modes"}, ensure_ascii=False),
              {m: {k: v for k, v in x.items() if k != "rows"} for m, x in r.get("modes", {}).items()}, flush=True)
    summary = {"machine": {"cpus": os.cpu_count(), "platform": platform.platform(), "processor": platform.processor()},
               "inputs": f"동작 확인용 직접 쓴 문장 {len(SANITY_INPUTS)}개 (실제 일기 아님)",
               "results": results, **choose(results)}
    Path(a.out).write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print(table(summary))


def table(summary: dict) -> str:
    lines = ["| 모델 | 크기 | 원본 라이선스 | 로드 | schema JSON | schema p50/p90 | free JSON | free p50 | 생성 tok/s | 감정어 한글 |",
             "|---|---:|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in summary["results"]:
        if "modes" not in r:
            lines.append(f"| {r['key']} | – | – | – | 실패: {str(r.get('error'))[:80]} | | | | | |")
            continue
        s, f = r["modes"].get("schema", {}), r["modes"].get("free", {})
        lines.append(f"| {r['key']} | {r['size_mb']}MB | {r.get('origin_license') or r.get('license', '?')} | {r['load_s']}s | {s.get('json_ok')} | "
                     f"{s.get('latency_p50_s')}s / {s.get('latency_p90_s')}s | {f.get('json_ok', '–')} | "
                     f"{f.get('latency_p50_s', '–')}s | {s.get('tokens_per_s')} | {s.get('emotions_hangul_only')} |")
    lines.append(f"\n선택: **{summary.get('chosen')}** — {summary.get('rule')}")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
