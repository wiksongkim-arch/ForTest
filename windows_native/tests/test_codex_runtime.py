"""Codex 单一 CLI 运行时的版本目录、迁移、校验与切换测试。"""

from __future__ import annotations

import hashlib
import importlib.metadata
import io
import json
import os
import stat
import struct
import tarfile
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

import windows_native.codex_runtime as runtime_module

from windows_native.codex_runtime import (
    CODEX_CLI_ENV,
    CODEX_SDK_ENV,
    LEGACY_CODEX_CLI_ENV,
    LEGACY_CODEX_SDK_ENV,
    CodexRuntimeError,
    CodexRuntimeManager,
)


def _x64_executable() -> bytes:
    payload = bytearray(512)
    payload[0:2] = b"MZ"
    struct.pack_into("<I", payload, 0x3C, 0x80)
    payload[0x80:0x84] = b"PE\x00\x00"
    struct.pack_into("<H", payload, 0x84, 0x8664)
    return bytes(payload)


def _release_archive() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        # 官方 0.147.0 起会同时发布辅助程序，安装器必须只选择 Codex 主程序。
        archive.writestr("codex-command-runner.exe", b"command-runner")
        archive.writestr("codex-windows-sandbox-setup.exe", b"sandbox-setup")
        archive.writestr("codex-x86_64-pc-windows-msvc.exe", _x64_executable())
    return buffer.getvalue()


def _refs_advertisement() -> bytes:
    """模拟官方 Git 协议的完整标签广告，覆盖稳定版、预发布版与剥离引用。"""

    lines = [b"# service=git-upload-pack\n", b"version 1\n"]
    for version in ["0.147.0", "0.144.4", "0.145.0-alpha.1", "0.0.2504291921", "0.147.0^{}"]:
        lines.append(b"a" * 40 + f" refs/tags/rust-v{version}\n".encode())
    return b"".join(f"{len(line) + 4:04x}".encode() + line for line in lines) + b"0000"


class FakeResponse:
    """提供 requests 响应所需的最小只读接口。"""

    def __init__(self, *, payload=None, content: bytes = b"", url: str = "", status=200, headers=None):
        self.payload = payload
        self.content = content
        self.url = url
        self.status_code = status
        self.headers = {"Content-Length": str(len(content)), **(headers or {})}
        self.closed = False

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError("private-network-detail", response=self)

    def close(self) -> None:
        self.closed = True

    def json(self):
        return self.payload

    def iter_content(self, chunk_size: int):
        for offset in range(0, len(self.content), chunk_size):
            yield self.content[offset : offset + chunk_size]


class FakeSession:
    """按 URL 返回固定目录、发布元数据和压缩包。"""

    def __init__(self, archive: bytes, *, digest: str | None = None, package=False):
        self.archive = archive
        self.digest = digest or hashlib.sha256(archive).hexdigest()
        self.calls: list[str] = []
        self.asset_name = (
            "codex-package-x86_64-pc-windows-msvc.tar.gz"
            if package else "codex-x86_64-pc-windows-msvc.exe.zip"
        )

    def get(self, url: str, **_kwargs):
        self.calls.append(url)
        if "/info/refs?" in url:
            return FakeResponse(
                content=_refs_advertisement(),
                headers={"Content-Type": "application/x-git-upload-pack-advertisement"},
                url=url,
            )
        if "/releases/tags/" in url:
            return FakeResponse(
                payload={
                    "assets": [
                        {
                            "name": self.asset_name,
                            "browser_download_url": (
                                "https://github.com/openai/codex/releases/download/"
                                f"rust-v0.147.0/{self.asset_name}"
                            ),
                            "digest": f"sha256:{self.digest}",
                            "size": len(self.archive),
                        }
                    ]
                },
                url=url,
            )
        return FakeResponse(
            content=self.archive,
            url="https://release-assets.githubusercontent.com/codex.zip",
        )


def _runner(command, **_kwargs):
    output = "codex-cli 0.147.0" if command[-1] == "--version" else "help"
    return SimpleNamespace(returncode=0, stdout=output, stderr="")


@pytest.fixture(autouse=True)
def clear_runtime_environment(monkeypatch):
    monkeypatch.delenv(CODEX_CLI_ENV, raising=False)
    monkeypatch.delenv(CODEX_SDK_ENV, raising=False)
    monkeypatch.delenv(LEGACY_CODEX_CLI_ENV, raising=False)
    monkeypatch.delenv(LEGACY_CODEX_SDK_ENV, raising=False)
    yield
    os.environ.pop(CODEX_CLI_ENV, None)
    os.environ.pop(CODEX_SDK_ENV, None)
    os.environ.pop(LEGACY_CODEX_CLI_ENV, None)
    os.environ.pop(LEGACY_CODEX_SDK_ENV, None)


def test_catalog_lists_stable_versions_newest_first(tmp_path: Path):
    bundled = tmp_path / "bundled.exe"
    bundled.write_bytes(_x64_executable())
    manager = CodexRuntimeManager(
        tmp_path,
        session=FakeSession(_release_archive()),
        runner=_runner,
        bundled_path_factory=lambda: bundled,
        external_paths_factory=lambda _kind: [],
        clock=lambda: 1000.0,
    )

    catalog = manager.refresh_catalog(force=True)

    assert [item["version"] for item in catalog["versions"]][:2] == [
        "0.147.0",
        "0.144.4",
    ]
    assert all("alpha" not in item["version"] for item in catalog["versions"])
    assert all(item["version"] != "0.0.2504291921" for item in catalog["versions"])


def test_install_verifies_package_and_switches_single_runtime(tmp_path: Path):
    bundled = tmp_path / "bundled.exe"
    bundled.write_bytes(_x64_executable())
    session = FakeSession(_release_archive())
    manager = CodexRuntimeManager(
        tmp_path,
        session=session,
        runner=_runner,
        bundled_path_factory=lambda: bundled,
        external_paths_factory=lambda _kind: [],
    )

    catalog = manager.install_and_switch("0.147.0")

    installed = (
        tmp_path / "runtimes" / "codex" / "packages" / "0.147.0"
        / "codex-x86_64-pc-windows-msvc.exe"
    )
    state = json.loads(
        (tmp_path / "data" / "codex-runtimes.json").read_text(encoding="utf-8")
    )
    assert installed.is_file()
    assert installed.read_bytes() == _x64_executable()
    assert (installed.parent / "codex-command-runner.exe").read_bytes() == b"command-runner"
    assert state == {"schema_version": 2, "selected": "0.147.0"}
    assert Path(catalog["status"]["runtime"]["path"]) == installed
    assert Path(catalog["status"]["cli"]["path"]) == installed
    assert Path(catalog["status"]["sdk"]["path"]) == installed
    assert Path(os.environ[CODEX_CLI_ENV]) == installed
    assert Path(os.environ[CODEX_SDK_ENV]) == installed
    selected_item = next(
        item for item in catalog["versions"] if item["version"] == "0.147.0"
    )
    bundled_item = next(item for item in catalog["versions"] if item["bundled"])
    # 活动版本不等于内置版本；二者必须保留各自的下拉选项与路径。
    assert selected_item["bundled"] is False
    assert Path(selected_item["path"]) == installed
    assert bundled_item["version"] == importlib.metadata.version(
        "openai-codex-cli-bin"
    )
    assert Path(bundled_item["path"]) == bundled


def test_schema_one_state_migrates_to_one_selection_and_repairs_old_split(
    tmp_path: Path,
):
    """旧界面只切换 CLI 后，升级应把该选择同时用于 SDK app-server。"""

    bundled = tmp_path / "bundled.exe"
    bundled.write_bytes(_x64_executable())
    installed = (
        tmp_path / "runtimes" / "codex" / "packages" / "0.147.0" / "codex.exe"
    )
    installed.parent.mkdir(parents=True)
    installed.write_bytes(_x64_executable())
    state_path = tmp_path / "data" / "codex-runtimes.json"
    state_path.parent.mkdir(parents=True)
    state_path.write_text(
        json.dumps(
            {"schema_version": 1, "cli": "0.147.0", "sdk": "bundled"}
        ),
        encoding="utf-8",
    )

    manager = CodexRuntimeManager(
        tmp_path,
        session=FakeSession(_release_archive()),
        runner=_runner,
        bundled_path_factory=lambda: bundled,
        external_paths_factory=lambda _kind: [],
    )

    assert json.loads(state_path.read_text(encoding="utf-8")) == {
        "schema_version": 2,
        "selected": "0.147.0",
    }
    assert Path(os.environ[CODEX_CLI_ENV]) == installed
    assert Path(os.environ[CODEX_SDK_ENV]) == installed
    assert manager.status()["runtime"]["selection"] == "0.147.0"


def test_bad_official_digest_never_installs_or_switches(tmp_path: Path):
    bundled = tmp_path / "bundled.exe"
    bundled.write_bytes(_x64_executable())
    manager = CodexRuntimeManager(
        tmp_path,
        session=FakeSession(_release_archive(), digest="0" * 64),
        runner=_runner,
        bundled_path_factory=lambda: bundled,
        external_paths_factory=lambda _kind: [],
    )

    with pytest.raises(CodexRuntimeError, match="SHA-256"):
        manager.install_and_switch("0.147.0")

    assert not (tmp_path / "runtimes" / "codex" / "packages" / "0.147.0").exists()
    assert not (tmp_path / "data" / "codex-runtimes.json").exists()


def test_refresh_detects_external_runtime_without_recursive_scan(tmp_path: Path):
    bundled = tmp_path / "bundled.exe"
    external = tmp_path / "desktop-codex.exe"
    for path in (bundled, external):
        path.write_bytes(_x64_executable())

    discovered_kinds: list[str] = []

    def external_paths(kind: str) -> list[Path]:
        discovered_kinds.append(kind)
        return [external]

    def runner(command, **_kwargs):
        if command[-1] == "--version":
            return SimpleNamespace(
                returncode=0,
                stdout="codex-cli 0.142.3",
                stderr="",
            )
        return SimpleNamespace(returncode=0, stdout="help", stderr="")

    manager = CodexRuntimeManager(
        tmp_path,
        session=FakeSession(_release_archive()),
        runner=runner,
        bundled_path_factory=lambda: bundled,
        external_paths_factory=external_paths,
    )

    catalog = manager.refresh_catalog(force=True)

    local = catalog["status"]["local_other_versions"]
    assert discovered_kinds == ["runtime"]
    assert local == [
        {"version": "0.142.3", "paths": [str(external.resolve())]}
    ]


def _package_bytes(archive_format: str, entries: dict[str, bytes]) -> bytes:
    """用小型真实压缩包覆盖两种官方布局，不依赖网络。"""

    buffer = io.BytesIO()
    if archive_format == "zip":
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, content in entries.items():
                member = zipfile.ZipInfo(name)
                # Windows ZipInfo 会规范化反斜杠；保留原始名称才能模拟恶意归档。
                member.filename = name
                member.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(member, content)
    else:
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            for name, content in entries.items():
                member = tarfile.TarInfo(name)
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
    return buffer.getvalue()


def test_official_sized_executable_above_old_limit_installs(tmp_path: Path):
    """复现官方 0.169.1 的 365 MiB 主程序，分块构造以避免大内存分配。"""

    archive_path = tmp_path / "official-sized.zip"
    size = 382_647_088
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        with archive.open("codex-x86_64-pc-windows-msvc.exe", "w") as target:
            header = _x64_executable()
            target.write(header)
            remaining = size - len(header)
            block = bytes(1024 * 1024)
            while remaining:
                chunk = block[:min(remaining, len(block))]
                target.write(chunk)
                remaining -= len(chunk)
    manager = CodexRuntimeManager(
        tmp_path / "runtime", session=FakeSession(archive_path.read_bytes()),
        runner=_runner, bundled_path_factory=lambda: None,
        external_paths_factory=lambda _kind: [],
    )

    catalog = manager.install_and_switch("0.147.0")

    assert Path(catalog["status"]["runtime"]["path"]).stat().st_size == size
    assert catalog["status"]["runtime"]["selection"] == "0.147.0"


def test_complete_tar_package_retains_layout_and_reuses_install(tmp_path: Path):
    entries = {
        "bin/codex.exe": _x64_executable(),
        "bin/codex-exec-server.exe": b"exec-server",
        "codex-resources/codex-command-runner.exe": b"runner",
        "codex-path/rg.exe": b"search",
        "codex-package.json": b'{"entrypoint":"bin/codex.exe"}',
    }
    session = FakeSession(_package_bytes("tar.gz", entries), package=True)
    manager = CodexRuntimeManager(
        tmp_path, session=session, runner=_runner,
        bundled_path_factory=lambda: None, external_paths_factory=lambda _kind: [],
    )

    catalog = manager.install_and_switch("0.147.0")
    package = tmp_path / "runtimes/codex/packages/0.147.0"
    assert manager.path_for_selection("0.147.0") == (package / "bin/codex.exe").resolve()
    assert catalog["status"]["installed_versions"] == ["0.147.0"]
    for relative, content in entries.items():
        assert (package / relative).read_bytes() == content
    count = len(session.calls)
    manager.ensure_available("0.147.0")
    assert len(session.calls) == count
    # 重启后从新布局恢复同一入口，CLI 与 SDK 的选择保持一致。
    manager.apply_selected()
    assert Path(os.environ[CODEX_SDK_ENV]) == (package / "bin/codex.exe").resolve()


@pytest.mark.parametrize("archive_format", ["zip", "tar.gz"])
@pytest.mark.parametrize("bad_name", ["../escape.exe", "/escape.exe", "C:/escape.exe", "a\\escape.exe", "a/file:stream", "NUL", "a. /file"])
def test_unsafe_package_paths_never_write_outside_stage(tmp_path, archive_format, bad_name):
    payload = _package_bytes(archive_format, {
        "bin/codex.exe": _x64_executable(), bad_name: b"untrusted",
    })
    archive_path = tmp_path / "download"
    archive_path.write_bytes(payload)
    stage = tmp_path / "stage"
    stage.mkdir()

    with pytest.raises(CodexRuntimeError, match="不安全"):
        CodexRuntimeManager._extract_package(archive_path, stage, archive_format)

    assert list(stage.iterdir()) == []
    assert not (tmp_path / "escape.exe").exists()


@pytest.mark.parametrize("archive_format", ["zip", "tar.gz"])
def test_package_links_are_rejected(tmp_path, archive_format):
    buffer = io.BytesIO()
    if archive_format == "zip":
        with zipfile.ZipFile(buffer, "w") as archive:
            link = zipfile.ZipInfo("linked.exe")
            link.create_system = 3
            link.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(link, "../outside")
    else:
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            link = tarfile.TarInfo("linked.exe")
            link.type = tarfile.SYMTYPE
            link.linkname = "../outside"
            archive.addfile(link)
    path = tmp_path / "download"
    path.write_bytes(buffer.getvalue())
    with pytest.raises(CodexRuntimeError, match="链接"):
        CodexRuntimeManager._extract_package(path, tmp_path / "stage", archive_format)


@pytest.mark.parametrize("archive_format", ["zip", "tar.gz"])
@pytest.mark.parametrize("limit", ["member", "total", "count"])
def test_package_limits_preserve_previous_selection(tmp_path, monkeypatch, archive_format, limit):
    """超限包不能成为活动版本，也不能留下半安装目录。"""

    monkeypatch.setattr(runtime_module, {
        "member": "_MAX_EXECUTABLE_BYTES", "total": "_MAX_PACKAGE_BYTES",
        "count": "_MAX_PACKAGE_MEMBERS",
    }[limit], 128 if limit == "member" else (513 if limit == "total" else 1))
    payload = _package_bytes(archive_format, {
        "bin/codex.exe": _x64_executable(), "helper.exe": b"helper",
    })
    bundled = tmp_path / "bundled.exe"
    bundled.write_bytes(_x64_executable())
    manager = CodexRuntimeManager(
        tmp_path, session=FakeSession(payload, package=archive_format == "tar.gz"),
        runner=_runner, bundled_path_factory=lambda: bundled,
        external_paths_factory=lambda _kind: [],
    )
    previous = manager.status()["runtime"]
    with pytest.raises(CodexRuntimeError, match="大小异常|解压总量异常"):
        manager.install_and_switch("0.147.0")
    assert manager.status()["runtime"] == previous
    assert Path(os.environ[CODEX_CLI_ENV]) == bundled
    assert not manager.state_path.exists()
    assert list(manager.package_root.iterdir()) == []
    assert not list(manager.runtime_root.glob(".0.147.0-*"))


def test_streamed_extraction_rejects_incorrect_declared_size(tmp_path):
    """解压流比声明更长或更短都必须失败。"""

    for content in (b"a", b"abc"):
        with pytest.raises(CodexRuntimeError, match="大小异常|解压不完整"):
            CodexRuntimeManager._copy_member(io.BytesIO(content), tmp_path / "out", 2)
