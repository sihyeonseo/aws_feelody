# Feelody MCP 서버

AI 에이전트가 Feelody를 **도구(tool)** 로 부르게 하는 [MCP](https://modelcontextprotocol.io) 서버입니다. 서버 자체는 배포된 Feelody HTTP API를 부르기만 하고 모델을 들고 있지 않습니다.

| 도구 | 하는 일 | 부르는 API |
|---|---|---|
| `recommend_song(diary, year_from?, year_to?)` | 일기 → 감정 카드 → 하이브리드 검색 → 추천 3곡과 이유 | `POST /recommend` |
| `search_songs(emotion_group?, year_from?, year_to?, artist?, limit?)` | 감정 묶음·연도·가수 조건 검색 (서버 쪽 SQLite, 바인딩 변수) | `GET /songs` |
| `list_emotion_groups()` | 감정 묶음 11개와 곡 수 | `GET /emotion-groups` |
| `health()` | 모델을 불러왔는지, 메모리 | `GET /health` |

## Claude Desktop에 붙이기

`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "feelody": {
      "command": "python",
      "args": ["/path/to/aws_feelody/mcp/feelody_mcp.py"],
      "env": {"FEELODY_API_URL": "https://<Function URL>"}
    }
  }
}
```

필요한 패키지는 `mcp` 하나입니다(`pip install "mcp>=1.10"`). 예: "요즘 일이 많아 지쳤어. 2010년대 노래로 위로가 되는 곡 찾아줘" → 에이전트가 `recommend_song(diary, year_from=2010, year_to=2019)`을 부르고, 더 원하면 `search_songs("위로·감사", 2010, 2019)`로 넓힙니다.

Lambda 첫 요청은 모델을 불러오느라 40~90초 걸립니다(README "AWS Lambda 실측"). 그래서 도구 제한 시간 기본값이 180초입니다(`FEELODY_API_TIMEOUT`).

CI(`ci.yml`)는 가짜 모델 서버를 띄워 네 도구를 실제 MCP 클라이언트로 불러 봅니다.
