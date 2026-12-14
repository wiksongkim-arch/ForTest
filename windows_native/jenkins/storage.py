"""保留旧导入路径，全部业务共用桌面端原子存储。"""

from windows_native.json_store import AtomicJsonStore

__all__ = ["AtomicJsonStore"]
