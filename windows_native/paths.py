"""原生桌面端路径约定。"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from backend.settings.paths import user_data_root


def project_root() -> Path:
    """返回源码项目根目录；打包后用于诊断显示。"""

    return Path(__file__).resolve().parents[1]


def app_data_root() -> Path:
    """返回 ForTest-Fast 统一用户数据根目录。"""

    return user_data_root()


def checked_profile() -> Path:
    """卸载时仅接受默认 Fast 目录，拒绝重定向到常规版或其他目录。"""

    from backend.settings.paths import USER_DATA_ROOT_ENV

    environment = os.environ.copy()
    environment.pop(USER_DATA_ROOT_ENV, None)
    expected = user_data_root(environment)
    base = expected.parents[1].resolve()
    target = app_data_root()
    if target != expected or target.resolve() != base / "ForTest-Fast" / "UserData":
        raise RuntimeError("拒绝删除未通过安全校验的用户数据目录")
    return target


def remove_user_data() -> None:
    """只删除经用户确认的当前版本数据，绝不遍历历史品牌目录。"""

    target = checked_profile()
    if target.exists():
        os.chdir(target.parents[1])
        shutil.rmtree(target)
        try:
            target.parent.rmdir()
        except OSError:
            pass


def prepare_runtime(root_override: Path | None = None) -> Path:
    """创建运行目录并切换工作目录，保证相对输出路径稳定。

    ``root_override`` 仅供打包启动自检使用，使诊断过程不会读取或改写正式
    用户数据；正常启动仍固定使用 ``app_data_root()``。
    """

    root = Path(root_override) if root_override is not None else app_data_root()
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "logs").mkdir(parents=True, exist_ok=True)
    (root / "output").mkdir(parents=True, exist_ok=True)
    os.chdir(root)
    if not getattr(sys, "frozen", False):
        source_root = str(project_root())
        if source_root not in sys.path:
            sys.path.insert(0, source_root)
    return root
