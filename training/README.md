# 작은 재순위 모델 증류 (training/)

`distill_reranker.py`는 teacher(예: Gemma 4 12B)가 매긴 (일기, 곡) 점수로 작은 cross-encoder를 학습하고,
서비스의 rerank 노드가 바로 읽는 ONNX 폴더로 내보낸다. 실제 학습은 Colab에서 한다(이 저장소에는 일기 원문이 없다).

## 입력 형식

| 파일 | 형식 | 설명 |
| --- | --- | --- |
| `--labels` | CSV `diary_id,song_id,score[,split]` | `song_id`는 곡 카드 `id`(= 가사 그룹 ID, `lyric_group_id` 열 이름도 받는다). `score`는 0~3 정수 또는 실수. `split` 열이 있으면 `train`만 학습, `dev`로 검증한다. **teacher 점수는 train 일기에만 매긴다** (dev/test 누수 방지). |
| `--diary-cards` | JSONL `{"id", "emotions", "arc", "valence", "energy", "summary"}` | 서비스 analyze 노드가 만드는 것과 **같은 모델·같은 프롬프트**로 만든 일기 감정 카드. 질의 문장은 서비스와 똑같이 `card_text()`로 만든다. |
| `--song-cards` | JSONL | 기본값 `data/song_cards/song_cards_gemma4_public.jsonl` |
| `--base` | HF 모델 이름 | 시작 모델. 한국어를 읽는 작은 인코더나 cross-encoder (예: `nlpai-lab/KURE-Reranker-nano`). 라이선스를 확인하고 쓴다. |

학습 목표: 점수/3을 부드러운 정답으로 쓰는 BCE (teacher 점수 증류). 검증 지표는 일기별 예측 1위 곡의 teacher 점수가 2 이상인 비율(P@1).

## 출력과 서비스에 끼우기

```
<out>/model.onnx        int8 (torch 점수와 상관 0.98 미만이면 fp32로 저장)
<out>/tokenizer.json
<out>/reranker.json     {"name", "max_length", "pad_token", "output": "logit", "file"}
<out>/train_report.json 손실, dev P@1, ONNX↔torch 상관
```

서비스: 폴더를 이미지의 `/opt/models/reranker`에 두고(또는 `FEELODY_RERANKER_DIR`), `FEELODY_RERANKER=onnx`.
Lambda에서는 `infra/template.yaml`의 `Reranker` 파라미터를 `onnx`로 바꾼다. 코드 수정은 필요 없다.

## 동작 확인 (가짜 데이터)

```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install -r service/requirements.txt -r training/requirements.txt
python training/distill_reranker.py --fake --out /tmp/reranker
```

가짜 모드는 곡 카드를 일기 카드처럼 쓰고 감정 단어 겹침으로 점수를 만든 뒤, 인터넷 없이 만든 작은 무작위 모델을 학습한다.
**코드가 끝까지 도는지만 확인하며, 나온 수치는 의미가 없다.** 이 환경에서 한 번 실행했을 때 fp32 ONNX와 torch 점수의
상관은 1.0이었고, int8은 무작위 모델의 점수 차이가 너무 작아(표준편차 약 2e-5) 상관이 낮게 나와 fp32로 저장됐다.
