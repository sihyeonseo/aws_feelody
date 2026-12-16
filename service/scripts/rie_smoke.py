"""Lambda Runtime Interface Emulator(RIE)로 띄운 컨테이너에 Function URL 이벤트를 보내 본다.

    # 앱은 8000 포트, Lambda Web Adapter(/opt/extensions)가 RIE의 이벤트를 앱으로 넘긴다
    docker run -d -p 9000:8080 -e PORT=8000 -e AWS_LWA_PORT=8000 -v $PWD/aws-lambda-rie:/rie:ro --entrypoint /rie <image> \
        sh -c 'exec uvicorn feelody_service.app:app --host 0.0.0.0 --port 8000'
    python service/scripts/rie_smoke.py --url http://localhost:9000 --out rie.json [--started <epoch>]

출력: /health·/recommend 응답 코드, 첫 요청(콜드 스타트)과 이후 요청 시간. 입력은 동작 확인용 문장.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from feelody_service.bench.sanity_inputs import SANITY_INPUTS  # noqa: E402


def event(method: str, path: str, body: dict | None = None) -> dict:
    return {"version": "2.0", "routeKey": "$default", "rawPath": path, "rawQueryString": "",
            "headers": {"host": "local.lambda-url.ap-northeast-2.on.aws", "content-type": "application/json"},
            "requestContext": {"http": {"method": method, "path": path, "protocol": "HTTP/1.1", "sourceIp": "127.0.0.1",
                                        "userAgent": "rie-smoke"}, "domainName": "local.lambda-url.ap-northeast-2.on.aws",
                               "requestId": "smoke", "stage": "$default"},
            "body": json.dumps(body, ensure_ascii=False) if body else None, "isBase64Encoded": False}


def invoke(url: str, ev: dict, timeout: float = 600) -> tuple[dict, float]:
    req = urllib.request.Request(url + "/2015-03-31/functions/function/invocations",
                                 data=json.dumps(ev).encode(), method="POST")
    t = time.perf_counter()
    with urllib.request.urlopen(req, timeout=timeout) as r:
        out = json.loads(r.read())
    return out, time.perf_counter() - t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:9000")
    ap.add_argument("--out")
    ap.add_argument("--started", type=float, help="docker run 직전 time.time() (콜드 스타트 측정)")
    ap.add_argument("--n", type=int, default=3)
    a = ap.parse_args()
    for _ in range(120):  # RIE가 뜰 때까지
        try:
            urllib.request.urlopen(a.url, timeout=1)
        except urllib.error.HTTPError:
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.5)
    res = {}
    h, dt = invoke(a.url, event("GET", "/health"))
    res["health"] = {"status": h["statusCode"], "body": json.loads(h["body"]), "s": round(dt, 2)}
    if a.started:
        res["health"]["since_container_start_s"] = round(time.time() - a.started, 2)
    runs = []
    for i, text in enumerate(SANITY_INPUTS[: a.n]):
        r, dt = invoke(a.url, event("POST", "/recommend", {"diary": text}))
        body = json.loads(r["body"])
        runs.append({"status": r["statusCode"], "s": round(dt, 2), "top": body.get("top", {}).get("title"),
                     "timings_ms": body.get("timings_ms"), "fallback": body.get("fallback_raw_search")})
        if i == 0 and a.started:
            res["first_recommend_since_container_start_s"] = round(time.time() - a.started, 2)
    res["recommend"] = runs
    bad = [r for r in runs if r["status"] != 200]
    res["ok"] = res["health"]["status"] == 200 and not bad
    print(json.dumps(res, ensure_ascii=False, indent=1))
    if a.out:
        Path(a.out).write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    sys.exit(0 if res["ok"] else 1)


if __name__ == "__main__":
    main()
