"""그래프 전체 통합 테스트 (실제 모델). 모델이 있는 컨테이너 안이나 모델 폴더를 지정했을 때만 돈다.

    docker run --rm --entrypoint python <image> -m pytest -q -m integration /var/task/tests
"""
import os
from pathlib import Path

import pytest

from feelody_service.bench.sanity_inputs import SANITY_INPUTS

MODELS = Path(os.environ.get("FEELODY_MODELS_DIR", "/opt/models"))
pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not (MODELS / "koe5-onnx" / "model_int8.onnx").exists(), reason="실제 모델 없음")]


@pytest.fixture(scope="module")
def rec():
    os.environ["FEELODY_FAKE_MODELS"] = "0"
    from feelody_service.config import Settings
    from feelody_service.graph import Recommender, load_components
    return Recommender(load_components(Settings()))


def test_real_graph_end_to_end(rec):
    for text in SANITY_INPUTS[:2]:
        out = rec.recommend(text)
        assert len(out["results"]) == 3
        assert len({r["card_id"] for r in out["results"]}) == 3
        assert all(r["reason"] for r in out["results"])
        assert out["card"] is not None or out["fallback"]
        assert out["timings_ms"]["total"] < 120_000


def test_koe5_query_matches_related_card(rec):
    """의미 모델이 실제로 동작하는지만 본다: '그리움' 질의의 상위 20곡 카드에 '그리움'이 많아야 한다."""
    cands = rec.c.retriever.search("그리움, 미련. 헤어진 사람을 잊지 못하고 계속 기다린다.")
    assert sum("그리움" in c["emotions"] for c in cands) >= 5
