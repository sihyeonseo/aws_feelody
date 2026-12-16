"""Hugging Face에서 GGUF 한 파일 또는 저장소 전체를 받는다. 라이선스도 모델 카드에서 읽어 둔다."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from feelody_service.bench.candidates import LLM_CANDIDATES, by_key  # noqa: E402


def model_license(repo: str) -> str:
    from huggingface_hub import HfApi
    try:
        info = HfApi().model_info(repo)
        lic = (info.card_data or {}).get("license") if info.card_data else None
        base = (info.card_data or {}).get("base_model") if info.card_data else None
        return f"{lic or '?'}" + (f" (base: {base if isinstance(base, str) else ','.join(base)})" if base else "")
    except Exception as e:  # noqa: BLE001
        return f"? ({type(e).__name__})"


def fetch_gguf(cand: dict, out_dir: Path) -> dict:
    from huggingface_hub import HfApi, hf_hub_download
    errors = []
    repos = list(cand["repos"])
    if cand.get("search"):  # 정해 둔 저장소가 없을 때: 이름으로 GGUF 저장소를 찾아 내려받기 많은 순으로 시도
        try:
            repos += [m.id for m in HfApi().list_models(search=cand["search"], filter="gguf", sort="downloads",
                                                        limit=8) if m.id not in repos]
        except Exception as e:  # noqa: BLE001
            errors.append(f"search: {type(e).__name__}")
    for repo in repos:
        try:
            files = [f for f in HfApi().list_repo_files(repo) if f.endswith(".gguf") and "mmproj" not in f.lower()
                     and cand["pattern"].lower() in f.lower()]
            if not files:
                errors.append(f"{repo}: {cand['pattern']} 없음")
                continue
            f = sorted(files, key=len)[0]
            path = hf_hub_download(repo, f, local_dir=str(out_dir / cand["key"]))
            return {"key": cand["key"], "repo": repo, "file": f, "path": path, "license": model_license(repo),
                    "origin": cand.get("origin"),
                    "origin_license": model_license(cand["origin"]) if cand.get("origin") else None,
                    "size_mb": round(Path(path).stat().st_size / 2**20)}
        except Exception as e:  # noqa: BLE001 - 다음 저장소 시도
            errors.append(f"{repo}: {type(e).__name__}: {str(e)[:120]}")
    return {"key": cand["key"], "error": errors}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--keys", nargs="*", help="LLM 후보 키 (없으면 전부)")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cands = [by_key(k) for k in a.keys] if a.keys else LLM_CANDIDATES
    res = [fetch_gguf(c, out) for c in cands]
    (out / "fetched.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(res, ensure_ascii=False, indent=1))
