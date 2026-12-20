"""CI용: 실제 MCP 클라이언트로 feelody_mcp.py(stdio)를 띄워 도구 4개를 불러 본다. FEELODY_API_URL이 가리키는 서버가 떠 있어야 한다."""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main() -> None:
    params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).with_name("feelody_mcp.py"))],
                                   env={**os.environ})
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        await s.initialize()
        names = sorted(t.name for t in (await s.list_tools()).tools)
        assert names == ["health", "list_emotion_groups", "recommend_song", "search_songs"], names
        calls = {
            "health": {},
            "list_emotion_groups": {},
            "search_songs": {"emotion_group": "위로·감사", "year_from": 2010, "limit": 3},
            "recommend_song": {"diary": "동작 확인용 문장입니다. 일이 많아 지쳤지만 동료 덕분에 버텼다.", "year_from": 2010},
        }
        for name, args in calls.items():
            res = await s.call_tool(name, args)
            assert not res.isError, (name, res)
            text = res.content[0].text if res.content else ""
            print(name, "→", text[:200])
            if name == "recommend_song":
                assert len(json.loads(text)["songs"]) == 3
            if name == "search_songs":
                rows = json.loads(text)["songs"]
                assert rows and all(x["year"] >= 2010 for x in rows), rows


if __name__ == "__main__":
    asyncio.run(main())
