"""모델 파일을 불러오기 전에 큰 덩어리로, 여러 스레드가 나눠 읽어 둔다(페이지 캐시에 올린다).

Lambda는 컨테이너 이미지를 필요할 때 원격에서 조금씩 가져온다. llama.cpp는 GGUF를 mmap해서
쓰는 순간 4KB 페이지 단위로 읽기 때문에, 그대로 두면 첫 요청이 작은 원격 읽기 수십만 번이 된다
(배포 #6: 첫 요청 201초, 모델 1.3GB → 초당 약 6.5MB). 미리 순서대로 크게 읽으면 원격 요청이 적고 커진다.
메모리가 넉넉해야 한다: 읽은 내용이 페이지 캐시에 남아 있어야 효과가 있다(/health memory_mb로 확인).
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CHUNK = 16 << 20  # 16MB씩 한 작업
PIECE = 4 << 20   # 한 번에 읽는 크기


def _read_range(path: Path, start: int, end: int) -> int:
    n = 0
    with open(path, "rb", buffering=0) as f:
        f.seek(start)
        while n < end - start:
            b = f.read(min(PIECE, end - start - n))
            if not b:
                break
            n += len(b)
    return n


def prefetch(root: Path, threads: int = 8) -> dict:
    """root 아래 모든 파일을 읽는다. 읽은 크기(MB)와 걸린 시간(초)을 돌려준다."""
    files = sorted(p for p in Path(root).rglob("*") if p.is_file())
    jobs = [(p, off, min(off + CHUNK, p.stat().st_size)) for p in files for off in range(0, p.stat().st_size, CHUNK)]
    t = time.perf_counter()
    with ThreadPoolExecutor(max_workers=max(1, threads)) as ex:
        total = sum(ex.map(lambda j: _read_range(*j), jobs))
    s = time.perf_counter() - t
    return {"files": len(files), "mb": round(total / 2**20), "s": round(s, 2),
            "mb_per_s": round(total / 2**20 / s, 1) if s > 0 else None, "threads": threads}
