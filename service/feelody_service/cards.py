"""공개 곡 감정 카드(가사 없음)를 읽는다."""
from __future__ import annotations

import json
from pathlib import Path


def load_song_cards(path: Path) -> list[dict]:
    rows = []
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                rows.append(json.loads(line))
    rows.sort(key=lambda r: r["id"])
    return rows
