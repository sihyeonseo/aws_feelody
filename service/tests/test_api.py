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


def test_lambda_handler_function_url_event(tmp_path, monkeypatch):
    """Function URL(페이로드 2.0) 이벤트를 Mangum 핸들러가 처리하는지."""
    import json

    import feelody_service.app as appmod
    monkeypatch.setenv("FEELODY_MODELS_DIR", str(tmp_path))
    monkeypatch.setattr(appmod, "app", create_app(Settings()))
    if hasattr(appmod, "_mangum"):
        monkeypatch.delattr(appmod, "_mangum")
    ev = {"version": "2.0", "rawPath": "/health", "rawQueryString": "", "headers": {"host": "x.lambda-url.aws"},
          "requestContext": {"http": {"method": "GET", "path": "/health", "sourceIp": "1.2.3.4", "protocol": "HTTP/1.1"},
                             "domainName": "x.lambda-url.aws", "requestId": "r"}, "isBase64Encoded": False}
    out = appmod.handler(ev, type("C", (), {"aws_request_id": "r"})())
    assert out["statusCode"] == 200 and json.loads(out["body"])["status"] == "ok"
