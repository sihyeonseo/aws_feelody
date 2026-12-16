# syntax=docker/dockerfile:1.7
# Feelody 서비스 이미지 (AWS Lambda 컨테이너 / 로컬 공용). 빌드 컨텍스트는 저장소 루트다.
#   docker build -f service/Dockerfile -t feelody .                       # 실제 모델 (Hugging Face 접속 필요)
#   docker build -f service/Dockerfile --build-arg FAKE_MODELS=1 -t feelody:fake .   # 모델 없이 동작 확인
# 빌드용(컴파일러 포함)과 실행용(slim)은 같은 Debian bookworm이라 glibc가 같다.
ARG BUILD_IMAGE=python:3.12-bookworm
ARG PYTHON_IMAGE=python:3.12-slim-bookworm

# ---- 1. 파이썬 의존성 + llama.cpp(CPU, AVX2) 빌드 ----
FROM ${BUILD_IMAGE} AS deps
ENV VIRTUAL_ENV=/opt/venv PATH=/opt/venv/bin:$PATH PIP_NO_CACHE_DIR=1
RUN python -m venv /opt/venv
ARG LLAMA_CPP_VERSION=0.3.38
# Lambda x86_64 CPU는 AVX2를 지원한다. 빌드 머신 CPU에 맞추지 않도록 NATIVE=OFF.
RUN pip install cmake==3.31.6 ninja && CMAKE_ARGS="-DGGML_NATIVE=OFF -DGGML_AVX=ON -DGGML_AVX2=ON -DGGML_FMA=ON -DGGML_F16C=ON -DGGML_OPENMP=OFF -DLLAMA_CURL=OFF" \
    pip install llama-cpp-python==${LLAMA_CPP_VERSION}
COPY service/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt awslambdaric==3.1.1

# ---- 2. 모델 준비 (빌드 때 한 번): 다운로드, KoE5 → ONNX int8 + 검증, FAISS 인덱스 ----
FROM deps AS models
ARG FAKE_MODELS=0
ARG LLM_KEY=qwen3-1.7b
ARG WITH_RERANKER=1
COPY data/song_cards /src/data/song_cards
COPY service/feelody_service /src/service/feelody_service
COPY service/scripts /src/service/scripts
ENV FEELODY_SONG_CARDS=/src/data/song_cards/song_cards_gemma4_public.jsonl HF_HUB_DISABLE_PROGRESS_BARS=1
RUN if [ "$FAKE_MODELS" = "1" ]; then \
        python /src/service/scripts/prepare_models.py --out /opt/models --fake; \
    else \
        python -m venv /opt/buildenv && \
        /opt/buildenv/bin/pip install torch==2.8.0 --index-url https://download.pytorch.org/whl/cpu && \
        /opt/buildenv/bin/pip install transformers==4.57.1 huggingface_hub onnx sentencepiece protobuf \
            -r /tmp/requirements.txt && \
        /opt/buildenv/bin/python /src/service/scripts/prepare_models.py --out /opt/models --llm "$LLM_KEY" \
            $( [ "$WITH_RERANKER" = "1" ] && echo --reranker ) && \
        rm -rf /opt/buildenv /root/.cache; \
    fi

# ---- 3. 실행 이미지 ----
FROM ${PYTHON_IMAGE} AS runtime
ARG FAKE_MODELS=0
COPY --from=deps /opt/venv /opt/venv
COPY --from=models /opt/models /opt/models
COPY data/song_cards /var/task/data/song_cards
COPY service/feelody_service /var/task/feelody_service
COPY service/tests /var/task/tests
COPY service/pytest.ini /var/task/pytest.ini
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp \
    FEELODY_MODELS_DIR=/opt/models FEELODY_FAKE_MODELS=${FAKE_MODELS} \
    FEELODY_SONG_CARDS=/var/task/data/song_cards/song_cards_gemma4_public.jsonl
WORKDIR /var/task
RUN python -m compileall -q /var/task/feelody_service
# Lambda: awslambdaric가 Runtime API와 통신하고 Mangum이 Function URL 이벤트를 FastAPI로 넘긴다.
# 로컬: docker run -p 8080:8080 --entrypoint uvicorn <image> feelody_service.app:app --host 0.0.0.0 --port 8080
ENTRYPOINT ["/opt/venv/bin/python", "-m", "awslambdaric"]
CMD ["feelody_service.app.handler"]
