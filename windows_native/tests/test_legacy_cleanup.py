"""独立安装版不会抢占旧进程，也不会删除旧品牌数据。"""

from pathlib import Path

import pytest
from PySide6.QtCore import QLockFile

from windows_native.single_instance import SingleInstance


def test_fast_does_not_include_legacy_process_termination():
    root = Path(__file__).resolve().parents[1]
    assert not (root / "legacy_cleanup.py").exists()
    source = (root / "main.py").read_text(encoding="utf-8")
    assert "legacy_cleanup" not in source
    assert "process_iter" not in source


@pytest.mark.parametrize("brand", ["ForTest", "QAQ", "ForTester", "PRDtoCASE"])
def test_fast_allows_parallel_legacy_instances(monkeypatch, tmp_path, brand):
    # 在同一用户目录中持有真实旧版锁，Fast 只能争用自己的锁。
    other = tmp_path / brand / "UserData"
    other.mkdir(parents=True)
    old_lock = QLockFile(str(other / "prd-to-case-native.lock"))
    fast = tmp_path / "ForTest-Fast" / "UserData"
    fast.mkdir(parents=True)
    monkeypatch.setenv("FORTEST_FAST_USER_DATA_DIR", str(fast))
    first, second = SingleInstance(), SingleInstance()
    assert old_lock.tryLock(0)
    try:
        assert first.acquire()
        assert not second.acquire()
        assert old_lock.isLocked()
        first.release()
        assert second.acquire()
        assert old_lock.isLocked()
    finally:
        first.release()
        second.release()
        old_lock.unlock()
