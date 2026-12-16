---
title: Feelody
emoji: 🎵
colorFrom: indigo
colorTo: pink
sdk: docker
app_port: 8080
pinned: false
short_description: 한국어 일기의 감정에 맞는 K-pop 한 곡 추천 (CPU 데모)
---

# Feelody 데모 (Hugging Face Spaces)

한국어 일기를 쓰면 감정을 읽고 어울리는 K-pop 한 곡을 추천합니다. **입력한 일기는 저장하지 않습니다.**

- 소스: https://github.com/sihyeonseo/aws_feelody (이 Space는 그 저장소의 `service/Dockerfile`을 그대로 빌드합니다)
- 연구: https://github.com/sihyeonseo/feelody-recommender
- 무료 CPU에서 돌아서 첫 요청은 모델을 불러오느라 오래 걸릴 수 있습니다.
- 실제 일기 기준 추천 품질은 아직 측정하지 않았습니다.
