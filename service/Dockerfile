# syntax=docker/dockerfile:1.7
# Feelody 서비스 이미지. 하나의 이미지가 세 곳에서 그대로 돈다.
#   - 로컬:              docker run -p 8080:8080 feelody
#   - AWS Lambda:        Lambda Web Adapter(/opt/extensions/lambda-adapter)가 Function URL 요청을 8080 포트로 넘긴다
#   - Hugging Face Spaces(Docker SDK): README 머리말의 app_port: 8080 으로 같은 포트를 연다
# 빌드 컨텍스트는 저장소 루트다.
#   docker build -f service/Dockerfile -t feelody .                                  # 실제 모델 (Hugging Face 접속 필요)
#   docker build -f service/Dockerfile --build-arg FAKE_MODELS=1 -t feelody:fake .   # 모델 없이 동작 확인
# 프록시 뒤에서 빌드할 때만: --secret id=ca,src=<CA 파일> (이미지에 남지 않는다)
ARG BUILD_IMAGE=python:3.12-bookworm
ARG PYTHON_IMAGE=python:3.12-slim-bookworm
ARG LWA_IMAGE=public.ecr.aws/awsguru/aws-lambda-adapter:0.9.1

# ---- 1. 파이썬 의존성 + llama.cpp(CPU, AVX2) 빌드 ----
FROM ${BUILD_IMAGE} AS deps
ENV VIRTUAL_ENV=/opt/venv PATH=/opt/venv/bin:$PATH PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ARG LLAMA_CPP_VERSION=0.3.38
# Lambda·Spaces x86_64 CPU는 AVX2를 지원한다. 빌드 머신 CPU에 맞추지 않도록 NATIVE=OFF.
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    pip install cmake==3.31.6 ninja && CMAKE_ARGS="-DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF" \
    pip install llama-cpp-python==${LLAMA_CPP_VERSION}
COPY service/requirements.txt /tmp/requirements.txt
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    pip install -r /tmp/requirements.txt
# 실행에 필요 없는 것 지우기: 빌드 도구, pip, 테스트 폴더, 바이트코드 캐시, 정적 라이브러리
RUN pip uninstall -y cmake ninja && \
    rm -rf /opt/venv/lib/python3.12/site-packages/pip* /opt/venv/bin/pip* && \
    find /opt/venv -depth \( -name __pycache__ -o -name tests -o -name test \) -type d -exec rm -rf {} + && \
    find /opt/venv \( -name '*.a' -o -name '*.pyi' \) -delete && \
    find /opt/venv -name '*.so*' -type f -exec strip --strip-unneeded {} + 2>/dev/null; true

# ---- 2. 모델 준비 (빌드 때 한 번): 다운로드, KoE5 → ONNX int8 + 검증, FAISS 인덱스 ----
FROM deps AS models
ARG FAKE_MODELS=0
ARG LLM_KEY=qwen3-1.7b
# 기본 재순위는 passthrough라 cross-encoder를 넣지 않는다(이미지가 작아야 ECR 저장 비용이 준다)
ARG WITH_RERANKER=0
# 비우면 품질 기준(평균 코사인 ≥ 0.98, 최소 ≥ 0.95)을 넘는 가장 작은 int8. Lambda용 배포는 int8_all_per_channel(537MB, README 표)로 강제한다
ARG KOE5_VARIANT=
COPY data/song_cards /src/data/song_cards
COPY service/feelody_service /src/service/feelody_service
COPY service/scripts /src/service/scripts
ENV FEELODY_SONG_CARDS=/src/data/song_cards/song_cards_gemma4_public.jsonl HF_HUB_DISABLE_PROGRESS_BARS=1
RUN --mount=type=secret,id=ca,required=false \
    if [ -f /run/secrets/ca ]; then export PIP_CERT=/run/secrets/ca; fi; \
    if [ "$FAKE_MODELS" = "1" ]; then \
        python /src/service/scripts/prepare_models.py --out /opt/models --fake; \
    else \
        python -m venv /opt/buildenv && \
        /opt/buildenv/bin/pip install torch==2.8.0 --index-url https://download.pytorch.org/whl/cpu && \
        /opt/buildenv/bin/pip install transformers==4.57.1 huggingface_hub onnx sentencepiece protobuf \
            -r /tmp/requirements.txt && \
        /opt/buildenv/bin/python /src/service/scripts/prepare_models.py --out /opt/models --llm "$LLM_KEY" --koe5-variant "$KOE5_VARIANT" \
            $( [ "$WITH_RERANKER" = "1" ] && echo --reranker ) && \
        rm -rf /opt/buildenv /root/.cache; \
    fi

FROM ${LWA_IMAGE} AS lwa

# ---- 3. 실행 이미지 (컴파일러·torch 없음) ----
FROM ${PYTHON_IMAGE} AS runtime
ARG FAKE_MODELS=0
COPY --from=lwa /lambda-adapter /opt/extensions/lambda-adapter
COPY --from=deps /opt/venv /opt/venv
COPY --from=models /opt/models /opt/models
COPY data/song_cards /var/task/data/song_cards
COPY service/feelody_service /var/task/feelody_service
# 실행 이미지에는 pip이 없어도 되므로 python 기본 pip도 지운다
RUN rm -rf /usr/local/lib/python3.12/site-packages/pip* /usr/local/bin/pip* && \
    python -m compileall -q /var/task/feelody_service
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp \
    FEELODY_MODELS_DIR=/opt/models FEELODY_FAKE_MODELS=${FAKE_MODELS} \
    FEELODY_SONG_CARDS=/var/task/data/song_cards/song_cards_gemma4_public.jsonl \
    PORT=8080 AWS_LWA_PORT=8080 AWS_LWA_READINESS_CHECK_PATH=/health
WORKDIR /var/task
EXPOSE 8080
# Lambda는 파일 시스템이 /tmp 말고는 읽기 전용이고, Spaces는 uid 1000으로 실행한다. 둘 다 그대로 동작한다.
CMD ["sh", "-c", "exec uvicorn feelody_service.app:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1 --no-access-log"]
