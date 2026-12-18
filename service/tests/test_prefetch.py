from feelody_service.prefetch import prefetch


def test_prefetch_reads_every_file(tmp_path):
    (tmp_path / "a.bin").write_bytes(b"\x01" * (16 << 20 | 7))  # 16MB 덩어리 경계를 넘는 크기
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.bin").write_bytes(b"\x02" * 1000)
    r = prefetch(tmp_path, threads=3)
    assert r["files"] == 2
    assert r["mb"] == 16
