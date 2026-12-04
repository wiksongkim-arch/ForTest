"""Windows 目录发布占用、残留缓存、互斥与失败恢复回归。"""

import ctypes
import errno
import os
import subprocess
from pathlib import Path

import pytest
from filelock import FileLock

import windows_native.codex_runtime as runtime
from windows_native.codex_runtime import CodexRuntimeError, CodexRuntimeManager
from windows_native.i18n import set_language, tr
from windows_native.tests.test_codex_runtime import FakeSession, _release_archive, _runner


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for key in (runtime.CODEX_CLI_ENV, runtime.CODEX_SDK_ENV):
        monkeypatch.setenv(key, "")
    set_language("zh_CN")
    yield
    set_language("zh_CN")


def _manager(tmp_path):
    return CodexRuntimeManager(tmp_path, session=FakeSession(_release_archive()), runner=_runner,
                               bundled_path_factory=lambda: None,
                               external_paths_factory=lambda _kind: [])


def _denied():
    error = PermissionError(errno.EACCES, "private-filesystem-detail")
    error.winerror = 5
    return error


@pytest.mark.parametrize("kind", ["empty", "invalid-executable", "other-files"])
def test_incomplete_target_is_replaced_only_after_package_validation(tmp_path, kind):
    manager = _manager(tmp_path)
    package = manager.package_root / "0.147.0"
    package.mkdir(parents=True)
    if kind != "empty":
        (package / ("codex.exe" if kind == "invalid-executable" else "partial.txt")).write_bytes(b"old")
    path = manager.ensure_available("0.147.0")
    assert path.is_file() and (package / "runtime.json").is_file()
    assert not (package / "partial.txt").exists()
    assert not manager.state_path.exists()


def test_failed_download_does_not_remove_old_incomplete_cache(tmp_path):
    manager = _manager(tmp_path)
    package = manager.package_root / "0.147.0"
    package.mkdir(parents=True)
    (package / "codex.exe").write_bytes(b"original-invalid-cache")
    manager.session.digest = "0" * 64
    with pytest.raises(CodexRuntimeError):
        manager.ensure_available("0.147.0")
    assert (package / "codex.exe").read_bytes() == b"original-invalid-cache"


def test_transient_access_denial_retries_without_changing_selected_version(tmp_path, monkeypatch):
    manager = _manager(tmp_path)
    manager._save_state({"schema_version": 2, "selected": "0.144.4"})
    before = manager.state_path.read_bytes()
    original = runtime.os.replace
    failures = []
    delays = []

    def replace(source, destination):
        if Path(source).name == "package" and len(failures) < 2:
            failures.append(True)
            raise _denied()
        return original(source, destination)

    monkeypatch.setattr(runtime.os, "replace", replace)
    monkeypatch.setattr(runtime.time, "sleep", delays.append)
    assert manager.ensure_available("0.147.0").is_file()
    assert delays == [0.2, 0.4]
    assert manager.state_path.read_bytes() == before


@pytest.mark.parametrize("old_cache", [False, True])
def test_permanent_denial_is_bounded_and_restores_old_cache(tmp_path, monkeypatch, old_cache):
    manager = _manager(tmp_path)
    package = manager.package_root / "0.147.0"
    if old_cache:
        package.mkdir(parents=True)
        (package / "partial.txt").write_bytes(b"keep-me")
    original = runtime.os.replace
    attempts = []
    delays = []

    def replace(source, destination):
        if Path(source).name == "package":
            attempts.append(True)
            raise _denied()
        return original(source, destination)

    monkeypatch.setattr(runtime.os, "replace", replace)
    monkeypatch.setattr(runtime.time, "sleep", delays.append)
    with pytest.raises(CodexRuntimeError, match="被占用或无法写入") as error:
        manager.ensure_available("0.147.0")
    assert "private-filesystem-detail" not in str(error.value)
    assert len(attempts) == 6 and len(delays) == 5
    assert not manager.state_path.exists()
    assert not list(manager.runtime_root.glob(".0.147.0-*"))
    if old_cache:
        assert (package / "partial.txt").read_bytes() == b"keep-me"


def test_failed_rollback_preserves_backup_instead_of_deleting_it(tmp_path, monkeypatch):
    manager = _manager(tmp_path)
    package = manager.package_root / "0.147.0"
    package.mkdir(parents=True)
    (package / "partial.txt").write_bytes(b"keep-backup")
    original = runtime.os.replace

    def replace(source, destination):
        if Path(source).name in {"package", "previous"}:
            raise _denied()
        return original(source, destination)

    monkeypatch.setattr(runtime.os, "replace", replace)
    monkeypatch.setattr(runtime.time, "sleep", lambda _seconds: None)
    with pytest.raises(CodexRuntimeError, match="已保留备份"):
        manager.ensure_available("0.147.0")
    backups = list(manager.runtime_root.glob(".0.147.0-*/previous/partial.txt"))
    assert len(backups) == 1 and backups[0].read_bytes() == b"keep-backup"
    assert not manager.state_path.exists()


def test_another_manager_cannot_publish_the_same_version_concurrently(tmp_path, monkeypatch):
    manager = _manager(tmp_path)
    manager.runtime_root.mkdir(parents=True)
    monkeypatch.setattr(runtime, "_INSTALL_LOCK_TIMEOUT", 0.05)
    with FileLock(str(manager.runtime_root / ".install-0.147.0.lock")):
        with pytest.raises(CodexRuntimeError, match="另一个进程正在安装"):
            manager.ensure_available("0.147.0")
    assert manager.session.calls == []
    assert not manager.state_path.exists()


@pytest.mark.skipif(os.name != "nt", reason="真实 Windows 文件共享与目录发布行为")
def test_real_windows_open_executable_is_retried_after_handle_closes(tmp_path, monkeypatch):
    from ctypes import wintypes

    source = tmp_path / "package"
    source.mkdir()
    executable = source / "codex.exe"
    payload = b"isolated Windows file-handle test"
    executable.write_bytes(payload)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    # 不授予 FILE_SHARE_DELETE：与探测后文件被扫描或占用时的系统行为一致。
    handle = kernel.CreateFileW(str(executable), 0x80000000, 0x1 | 0x2, None, 3, 0x80, None)
    assert handle != ctypes.c_void_p(-1).value
    handles = [handle]
    delays = []

    def release(seconds):
        delays.append(seconds)
        kernel.CloseHandle(handles.pop())

    monkeypatch.setattr(runtime.time, "sleep", release)
    try:
        CodexRuntimeManager._replace_directory(source, tmp_path / "installed")
        assert delays == [0.2]
        assert (tmp_path / "installed/codex.exe").read_bytes() == payload
    finally:
        for handle in handles:
            kernel.CloseHandle(handle)


@pytest.mark.skipif(os.name != "nt", reason="Windows NTFS 目录联接安全检查")
def test_existing_junction_is_rejected_without_touching_outside_data(tmp_path):
    manager = _manager(tmp_path / "profile")
    manager.package_root.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep.txt"
    marker.write_bytes(b"outside-data")
    package = manager.package_root / "0.147.0"
    subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(package), str(outside)],
                   check=True, capture_output=True, timeout=10)
    with pytest.raises(CodexRuntimeError, match="目录校验失败"):
        manager.ensure_available("0.147.0")
    assert marker.read_bytes() == b"outside-data" and package.is_junction()
    assert not manager.session.calls


@pytest.mark.parametrize("language", ["zh_TW", "en_US"])
def test_install_publication_errors_are_localized(language):
    set_language(language)
    for message in ["Codex 安装目录校验失败", "另一个进程正在安装此 Codex 版本，请稍后重试",
                    "Codex 安装目录暂时被占用或无法写入，请稍后重试",
                    "Codex 安装目录无法恢复，已保留备份，请稍后重试"]:
        assert tr(message) != message
