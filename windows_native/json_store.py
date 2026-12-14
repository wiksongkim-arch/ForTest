"""桌面偏好、任务和部署共享的本地原子 JSON 存储。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from time import sleep
from uuid import uuid4

from filelock import FileLock


def retry_io(operation, *args, **kwargs):
    """只重试 Windows 短时共享冲突，不把持续拒绝访问当成损坏文件。"""
    for attempt in range(20):
        try:
            return operation(*args, **kwargs)
        except PermissionError:
            if attempt == 19:
                raise
            sleep(0.025)


class AtomicJsonStore:
    """同一实例的文件锁可重入，读改写在一把锁内完成。"""

    def __init__(self, path: Path, *, lock_path: Path | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = FileLock(str(lock_path or f"{self.path}.lock"))

    def read(self, *, strict: bool = False) -> dict:
        with self.lock:
            try:
                value = json.loads(retry_io(self.path.read_text, encoding="utf-8"))
                if isinstance(value, dict):
                    return value
                if strict:
                    raise ValueError("配置根节点必须是对象")
            except FileNotFoundError:
                return {}
            except (OSError, UnicodeError, json.JSONDecodeError):
                if strict:
                    raise
            return {}

    def write(self, value: dict, *, durable: bool = False) -> None:
        with self.lock:
            write_json(self.path, value, durable=durable)

    def clear(self) -> None:
        with self.lock:
            self.path.unlink(missing_ok=True)


def write_json(path: Path, value: dict, *, durable: bool = False) -> None:
    """原子提交单个文件。调用方管理事务锁，独立的运行时目录无需额外锁文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        # 紧凑编码由 JSON 原生加速器完成，避免在锁内逐行缩进大段历史日志。
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
            if durable:
                stream.flush()
                os.fsync(stream.fileno())
        retry_io(os.replace, temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
