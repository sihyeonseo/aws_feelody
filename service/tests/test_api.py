"""API 테스트 (가짜 모델)."""
import logging

import pytest
from fastapi.testclient import TestClient

from feelody_service.app import create_app
from feelody_service.config import Settings


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("FEELODY_MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("FEELODY_FAKE_MODELS", "1")
    monkeypatch.setenv("FEELODY_RATE_PER_MINUTE", "3")
    return TestClient(create_app(Settings()))


DIARY = "동작 확인용 문장입니다. 오늘은 시험이 끝나서 홀가분했지만 결과가 걱정된다."


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok"


def test_demo_page_has_privacy_notice(client):
    r = client.get("/")
    assert r.status_code == 200 and "입력한 일기는 저장하지 않습니다" in r.text and "{{MAX_CHARS}}" not in r.text


def test_recommend_ok_and_no_diary_in_logs(client, caplog):
    caplog.set_level(logging.INFO)
    r = client.post("/recommend", json={"diary": DIARY})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["top"]["title"] and len(j["others"]) == 2 and j["top"]["reason"]
    assert j["timings_ms"]["total"] > 0
    assert client.get("/health").json()["models_loaded"] is True
    assert "시험이 끝나서" not in caplog.text and "chars" in caplog.text


def test_length_limits(client):
    assert client.post("/recommend", json={"diary": "짧다"}).status_code == 422
    assert client.post("/recommend", json={"diary": "가" * 2001}).status_code == 413


def test_validation_error_does_not_echo_input(client):
    r = client.post("/recommend", json={"text": "비밀 일기 내용"})
    assert r.status_code == 422 and "비밀" not in r.text


def test_rate_limit(client):
    codes = [client.post("/recommend", json={"diary": DIARY}).status_code for _ in range(4)]
    assert codes[:3] == [200, 200, 200] and codes[3] == 429


def test_rate_limit_uses_last_forwarded_ip(client):
    """Function URL·Spaces 프록시가 붙인 맨 뒤 IP로 센다. 앞쪽 값을 바꿔도 제한을 피할 수 없다."""
    codes = [client.post("/recommend", json={"diary": DIARY},
                         headers={"x-forwarded-for": f"10.0.0.{i}, 203.0.113.7"}).status_code for i in range(4)]
    assert codes == [200, 200, 200, 429]
    other = client.post("/recommend", json={"diary": DIARY}, headers={"x-forwarded-for": "198.51.100.1"})
    assert other.status_code == 200


def test_daily_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("FEELODY_MODELS_DIR", str(tmp_path))
    monkeypatch.setenv("FEELODY_DAILY_LIMIT", "2")
    c = TestClient(create_app(Settings()))
    codes = [c.post("/recommend", json={"diary": DIARY}, headers={"x-forwarded-for": f"198.51.100.{i}"}).status_code
             for i in range(3)]
    assert codes == [200, 200, 429]


def test_invalid_input_does_not_consume_quota(client):
    for _ in range(5):
        assert client.post("/recommend", json={"diary": "짧다"}).status_code == 422
    assert client.post("/recommend", json={"diary": DIARY}).status_code == 200
