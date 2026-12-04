"""统一产品版本解析、升级排序与 Windows 数字资源映射。"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from datetime import date


_PATTERN = re.compile(
    r"^v?(\d+)\.(\d+)\.(\d+)(?:\.(\d{9}))?(?:-([0-9A-Za-z.-]+))?$"
)


@dataclass(frozen=True)
class ReleaseVersion:
    major: int
    minor: int
    patch: int
    build: str = ""
    prerelease: str = ""

    @property
    def normalized(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        return base + (f".{self.build}" if self.build else "") + (
            f"-{self.prerelease}" if self.prerelease else ""
        )

    @property
    def windows_parts(self) -> tuple[int, int, int, int]:
        # Windows 每段仅有 16 位；日期保留在完整文本版本，数字资源使用当天迭代数。
        return self.major, self.minor, self.patch, int(self.build[-3:] or 0)

    @property
    def sort_key(self) -> tuple:
        # 先比较基础版本与完整日期迭代，兼容旧三段版本并保留预发布排序语义。
        prerelease = (
            tuple((0, int(part), "") if part.isdigit() else (1, 0, part.casefold())
                  for part in self.prerelease.split("."))
            if self.prerelease else ((2, 0, ""),)
        )
        return self.major, self.minor, self.patch, int(self.build or 0), prerelease


def parse_release_version(value: object) -> ReleaseVersion:
    """只接受旧三段版本或合法的 yymmddxxx 日期迭代，迭代从 001 开始。"""

    match = _PATTERN.fullmatch(str(value or "").strip())
    if match is None:
        raise ValueError("Invalid release version")
    major, minor, patch = (int(part) for part in match.groups()[:3])
    if max(major, minor, patch) > 65535:
        raise ValueError("Version component exceeds Windows limits")
    build, prerelease = match.group(4) or "", match.group(5) or ""
    if build:
        date(2000 + int(build[:2]), int(build[2:4]), int(build[4:6]))
        if int(build[6:]) == 0:
            raise ValueError("Release iteration must be between 001 and 999")
    if prerelease and any(not part for part in prerelease.split(".")):
        raise ValueError("Invalid prerelease identifier")
    return ReleaseVersion(major, minor, patch, build, prerelease)


if __name__ == "__main__":
    # 构建脚本直接复用解析器，防止安装器、资源和应用更新规则各自漂移。
    version = parse_release_version(sys.argv[1])
    if version.prerelease:
        raise ValueError("Packaged releases require a stable version")
    print(json.dumps({"version": version.normalized,
                      "windows_parts": version.windows_parts,
                      "windows_version": ".".join(map(str, version.windows_parts))}))
