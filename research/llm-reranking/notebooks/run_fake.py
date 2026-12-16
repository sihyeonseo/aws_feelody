"""07 노트북을 가짜 데이터로 끝까지 실행해 본다 (CI용). 저장소의 노트북 파일은 바꾸지 않는다.

    FEELODY_NOTEBOOK_FAKE=1 python research/llm-reranking/notebooks/run_fake.py
"""
import os
import sys
import tempfile
from pathlib import Path

import nbformat
from nbclient import NotebookClient

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
os.environ["FEELODY_NOTEBOOK_FAKE"] = "1"
os.environ.setdefault("FEELODY_REPO", str(REPO))
os.environ.setdefault("FEELODY_FAKE_OUT", tempfile.mkdtemp(prefix="feelody_nb_"))
nb = nbformat.read(HERE / "07_service_eval.ipynb", as_version=4)
NotebookClient(nb, timeout=600, kernel_name="python3", resources={"metadata": {"path": str(REPO)}}).execute()
outs = "\n".join(o.get("text", "") for c in nb.cells if c.cell_type == "code" for o in c.get("outputs", []))
print(outs[-2500:])
# 일기 원문(여기서는 동작 확인용 문장)이 출력이나 저장 파일에 나오면 안 된다
sys.path.insert(0, str(REPO / "service"))
from feelody_service.bench.sanity_inputs import SANITY_INPUTS  # noqa: E402

files = "".join(p.read_text(encoding="utf-8") for p in Path(os.environ["FEELODY_FAKE_OUT"]).rglob("*")
                if p.is_file() and p.suffix in (".jsonl", ".csv"))
leaks = [s[:15] for s in SANITY_INPUTS if s[:15] in outs or s[:15] in files]
if leaks:
    sys.exit(f"원문이 출력/파일에 남았습니다: {leaks}")
print("OK: 노트북 실행 완료, 출력과 저장 파일에 입력 원문 없음")
