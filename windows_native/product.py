"""ForTest-Fast 桌面端统一产品元数据。"""

from __future__ import annotations

import os
from collections.abc import Mapping

PRODUCT_NAME = "ForTest-Fast"
PRODUCT_VERSION = "0.2.21.261225005"
EXECUTABLE_NAME = "ForTest-Fast.exe"


def eim_feature_enabled(environment: Mapping[str, str] | None = None) -> bool:
    """EIM 默认开放；保留显式关闭开关供兼容和故障排查使用。"""

    source = os.environ if environment is None else environment
    return source.get("FORTEST_ENABLE_EIM", "").strip().casefold() not in {
        "0",
        "false",
        "no",
        "off",
    }
