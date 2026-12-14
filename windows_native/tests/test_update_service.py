"""GitHub 更新检查、下载校验与启动契约。"""

from __future__ import annotations

import hashlib
import struct

import pytest

from windows_native.desktop_preferences import DesktopPreferences
from windows_native.update_service import UpdateError, UpdateService


def _x64_pe() -> bytes:
    """构造只包含校验所需头部的最小 x64 PE 测试文件。"""

    value = bytearray(512)
    value[:2] = b"MZ"
    struct.pack_into("<I", value, 0x3C, 0x80)
    value[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", value, 0x84, 0x8664)
    return bytes(value)


class _Response:
    def __init__(self, *, payload=None, content=b"", url=""):
        self._payload = payload
        self.content = content
        self.url = url

    def raise_for_status(self) -> None:
        return None

    def json(self):
        return self._payload

    def iter_content(self, chunk_size: int):
        del chunk_size
        yield self.content


class _Session:
    def __init__(self, installer: bytes, *, version: str = "0.2.15"):
        self.installer = installer
        self.digest = hashlib.sha256(installer).hexdigest()
        self.download_host = "release-assets.githubusercontent.com"
        self.version = version

    def get(self, url: str, **_kwargs):
        if "api.github.com" in url:
            name = f"ForTest-Fast-Windows-x64-Setup-{self.version}.exe"
            return _Response(
                payload=[{
                    "tag_name": f"fast-v{self.version}",
                    "draft": False,
                    "prerelease": False,
                    "published_at": "2026-09-01T00:00:00Z",
                    "html_url": f"https://github.com/wiksongkim-arch/ForTest/releases/tag/fast-v{self.version}",
                    "assets": [
                        {
                            "name": name,
                            "browser_download_url": (
                                "https://github.com/wiksongkim-arch/ForTest/"
                                f"releases/download/fast-v{self.version}/{name}"
                            ),
                            "size": len(self.installer),
                            "digest": f"sha256:{self.digest}",
                        }
                    ],
                }],
                url=url,
            )
        return _Response(
            content=self.installer,
            url=f"https://{self.download_host}/release.exe",
        )


def test_update_download_is_verified_before_launcher_runs(tmp_path):
    session = _Session(_x64_pe())
    launched: list[str] = []
    service = UpdateService(
        tmp_path,
        DesktopPreferences(tmp_path),
        session=session,
        launcher=launched.append,
        current_version="0.2.14",
    )

    update = service.check_for_update()
    installed = service.download_and_launch(update)

    assert update["available"] is True
    assert update["version"] == "0.2.15"
    assert launched == [installed]
    assert installed.endswith("ForTest-Fast-Windows-x64-Setup-0.2.15.exe")


def test_update_rejects_non_github_redirect_before_launch(tmp_path):
    session = _Session(_x64_pe())
    session.download_host = "downloads.example.test"
    launched: list[str] = []
    service = UpdateService(
        tmp_path,
        DesktopPreferences(tmp_path),
        session=session,
        launcher=launched.append,
        current_version="0.2.14",
    )

    with pytest.raises(UpdateError, match="非 GitHub 官方地址"):
        service.download_and_launch(service.check_for_update())

    assert launched == []


@pytest.mark.parametrize("current,latest,available", [
    ("0.2.18", "0.2.18.261204003", True),
    ("0.2.18.261204003", "0.2.18.261204003", False),
    ("0.2.18.261204003", "0.2.18.261204004", True),
    ("0.2.18.261204999", "0.2.18.261205001", True),
    ("0.2.18.261204003", "0.2.18", False),
    ("0.2.19", "0.2.18.261204999", False),
])
def test_date_iteration_update_detection(tmp_path, current, latest, available):
    service = UpdateService(tmp_path, DesktopPreferences(tmp_path),
                            session=_Session(_x64_pe(), version=latest), current_version=current)
    update = service.check_for_update()
    assert update["available"] is available
    assert update["version"] == latest


def test_date_iteration_installer_keeps_exact_filename_and_digest_checks(tmp_path):
    session = _Session(_x64_pe(), version="0.2.18.261204003")
    launched = []
    service = UpdateService(tmp_path, DesktopPreferences(tmp_path), session=session,
                            launcher=launched.append, current_version="0.2.18")
    path = service.download_and_launch(service.check_for_update())
    assert path.endswith("ForTest-Fast-Windows-x64-Setup-0.2.18.261204003.exe")
    assert launched == [path]


def test_fast_update_rejects_other_channels_and_swapped_paths(tmp_path):
    """即便同仓库提供更高常规版、草稿、预览版，也不能越过 Fast 稳定通道。"""
    session = _Session(_x64_pe())
    service = UpdateService(tmp_path, DesktopPreferences(tmp_path), session=session, current_version="0.2.14")
    release = session.get("https://api.github.com").json()[0]
    service._request_json = lambda url: [
        {"tag_name": "v1.2.3"}, {"tag_name": "fast-v1.2.4", "draft": True},
        {"tag_name": "fast-v1.2.5", "prerelease": True}, release,
    ]
    update = service.check_for_update()
    assert update["version"] == "0.2.15"
    for wrong in ("/v0.2.15/", "/fast-v0.2.16/"):
        changed = dict(update["asset"])
        changed["url"] = changed["url"].replace("/fast-v0.2.15/", wrong)
        with pytest.raises(UpdateError, match="下载地址异常"):
            service.download_and_launch({**update, "asset": changed})
    release["tag_name"] = "v0.2.15"
    with pytest.raises(UpdateError, match="没有可用"):
        service.check_for_update()
