"""统一核对运行时与更新包的 Windows 架构，完整性另由下载摘要验证。"""

from pathlib import Path


def validate_x64(path: Path, label: str, error: type[Exception]) -> None:
    try:
        with path.open("rb") as stream:
            if stream.read(2) != b"MZ":
                raise error(f"{label}缺少 Windows PE 标记")
            stream.seek(0x3C)
            offset = stream.read(4)
            if len(offset) != 4:
                raise error(f"{label}头不完整")
            stream.seek(int.from_bytes(offset, "little"))
            if stream.read(4) != b"PE\x00\x00":
                raise error(f"{label} PE 签名无效")
            if stream.read(2) != b"\x64\x86":
                raise error(f"{label}不是 Windows x64 架构")
    except OSError:
        raise error(f"无法校验{label}") from None
