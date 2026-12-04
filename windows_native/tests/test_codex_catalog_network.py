"""官方版本目录在 API 限流、离线及异常数据下的行为回归。"""

import json
from pathlib import Path

import pytest
import requests

import windows_native.codex_runtime as runtime
from windows_native.codex_runtime import CODEX_CLI_ENV, CODEX_SDK_ENV, CodexRuntimeError, CodexRuntimeManager
from windows_native.tests.test_codex_runtime import (
    FakeResponse, FakeSession, _release_archive, _refs_advertisement, _runner,
)


@pytest.fixture(autouse=True)
def isolated_runtime_environment(monkeypatch):
    """即使测试内切换版本，也不能污染相邻测试的进程环境。"""

    for name in (CODEX_CLI_ENV, CODEX_SDK_ENV):
        monkeypatch.setenv(name, "")


def _manager(root, session, clock=lambda: 1000.0):
    return CodexRuntimeManager(
        root, session=session, runner=_runner, clock=clock,
        bundled_path_factory=lambda: None, external_paths_factory=lambda _kind: [],
    )


def test_catalog_refresh_uses_official_git_without_rest_and_throttles_clicks(tmp_path):
    """真实手动刷新应得到全部稳定标签，短时间重复点击不能重复联网。"""

    now = [1000.0]
    session = FakeSession(_release_archive())
    manager = _manager(tmp_path, session, clock=lambda: now[0])
    result = manager.refresh_catalog(force=True)
    assert result["refreshed"] is True and not result["warning"]
    assert result["versions"][0]["version"] == "0.147.0"
    assert session.calls == [runtime._GIT_REFS_URL]
    cached_bytes = manager.catalog_path.read_bytes()
    result = manager.refresh_catalog(force=True)
    assert result["refreshed"] is False and not result["warning"]
    assert session.calls == [runtime._GIT_REFS_URL]
    assert manager.catalog_path.read_bytes() == cached_bytes
    now[0] += 31
    assert manager.refresh_catalog(force=True)["refreshed"] is True
    assert session.calls == [runtime._GIT_REFS_URL] * 2


class OfflineSession:
    """异常正文故意包含私有信息，界面结果不能将其带出。"""

    def __init__(self):
        self.calls = 0

    def get(self, *_args, **_kwargs):
        self.calls += 1
        raise requests.ConnectionError("private-network-detail")


@pytest.mark.parametrize("cached", [True, False])
def test_offline_refresh_retains_cache_and_selection_and_recovers(tmp_path, cached):
    now = [1000.0]
    session = OfflineSession()
    manager = _manager(tmp_path, session, clock=lambda: now[0])
    if cached:
        manager.catalog_path.parent.mkdir(parents=True)
        manager.catalog_path.write_text(json.dumps({"fetched_at": 1, "versions": ["0.147.0"]}))
    before = manager.catalog_path.read_bytes() if cached else None
    selected = manager.status()["runtime"]["selection"]
    result = manager.refresh_catalog(force=True)
    assert result["warning"] and result["refreshed"] is False
    assert "private-network-detail" not in str(result)
    assert ("缓存" in result["warning"]) is cached
    assert manager.status()["runtime"]["selection"] == selected
    assert not manager.state_path.exists()
    assert (manager.catalog_path.read_bytes() if cached else None) == before
    manager.refresh_catalog(force=True)
    assert session.calls == 1
    # 冷却后能恢复在线结果，不能把上一次失败永久缓存为成功。
    now[0] += 31
    manager.session = FakeSession(_release_archive())
    assert manager.refresh_catalog(force=True)["refreshed"] is True


@pytest.mark.parametrize("payload", [
    b"not git", _refs_advertisement()[:-8] + b"0000",
    b"001e# service=git-upload-pack\nffffincomplete0000",
])
def test_malformed_git_response_never_replaces_good_cache(tmp_path, payload):
    class Session:
        def get(self, url, **_kwargs):
            self.response = FakeResponse(content=payload, url=url, headers={
                "Content-Type": "application/x-git-upload-pack-advertisement",
            })
            return self.response
    session = Session()
    manager = _manager(tmp_path, session)
    manager.catalog_path.parent.mkdir(parents=True)
    manager.catalog_path.write_text(json.dumps({"fetched_at": 1, "versions": ["0.147.0"]}))
    before = manager.catalog_path.read_bytes()
    result = manager.refresh_catalog(force=True)
    assert result["warning"] and not result["refreshed"]
    assert manager.catalog_path.read_bytes() == before
    assert session.response.closed


@pytest.mark.parametrize("kind", ["redirect", "content_type", "size"])
def test_catalog_source_type_and_size_are_validated(tmp_path, monkeypatch, kind):
    class Session:
        def get(self, url, **_kwargs):
            self.response = FakeResponse(
                content=_refs_advertisement(),
                url="https://example.test/refs" if kind == "redirect" else url,
                headers={"Content-Type": "text/html" if kind == "content_type" else "application/x-git-upload-pack-advertisement"},
            )
            return self.response
    if kind == "size":
        monkeypatch.setattr(runtime, "_MAX_CATALOG_BYTES", 16)
    session = Session()
    result = _manager(tmp_path, session).refresh_catalog(force=True)
    assert result["warning"] and not result["refreshed"]
    assert session.response.closed


@pytest.mark.parametrize("fetched_at,versions", [("bad", ["0.147.0"]), (float("nan"), None), (2000, "bad")])
def test_corrupt_cache_does_not_block_live_refresh(tmp_path, fetched_at, versions):
    manager = _manager(tmp_path, FakeSession(_release_archive()))
    manager.catalog_path.parent.mkdir(parents=True)
    manager.catalog_path.write_text(json.dumps({"fetched_at": fetched_at, "versions": versions}))
    manager.local_catalog()
    assert manager.refresh_catalog()["refreshed"] is True


@pytest.mark.parametrize("headers", [
    {"Retry-After": "200"}, {"X-RateLimit-Reset": "1200"},
    {"Retry-After": "Thu, 01 Jan 1970 00:20:00 GMT"},
])
def test_catalog_respects_server_cooldown_before_recovery(tmp_path, headers):
    """服务端要求更长等待时，手动刷新仍需遵守，期间仅显示本地回退。"""

    now = [1000.0]
    class Session(FakeSession):
        def get(self, url, **kwargs):
            if now[0] < 1200:
                self.calls.append(url)
                return FakeResponse(url=url, status=429, headers=headers)
            return super().get(url, **kwargs)
    session = Session(_release_archive())
    manager = _manager(tmp_path, session, clock=lambda: now[0])
    assert manager.refresh_catalog(force=True)["warning"]
    now[0] += 31
    assert manager.refresh_catalog(force=True)["warning"]
    assert len(session.calls) == 1
    now[0] = 1201
    assert manager.refresh_catalog(force=True)["refreshed"] is True
    assert len(session.calls) == 2


class LimitedSession(FakeSession):
    """官方 API 持续 403，发布页和受摘要保护的下载仍正常可用。"""

    def __init__(self, *, mode="valid"):
        super().__init__(_release_archive())
        self.mode = mode
        self.responses = []

    def get(self, url, **kwargs):
        if "api.github.com" in url:
            self.calls.append(url)
            result = FakeResponse(status=403, url=url, headers={"X-RateLimit-Reset": "2000"})
        elif "expanded_assets" in url:
            self.calls.append(url)
            name = self.asset_name
            href = f"/openai/codex/releases/download/rust-v0.147.0/{name}"
            if self.mode == "foreign_link":
                href = "https://example.test/" + name
            label = f"Copy to clipboard digest for {name}"
            if self.mode == "foreign_digest":
                label += ".unrelated"
            value = self.digest if self.mode != "bad_hash" else "0" * 64
            digest = f'<clipboard-copy aria-label="{label}" value="sha256:{value}"></clipboard-copy>'
            if self.mode == "missing_digest":
                digest = ""
            elif self.mode == "ambiguous":
                digest += f'<clipboard-copy aria-label="{label}" value="sha256:{"0" * 64}"></clipboard-copy>'
            body = f'<li><a href="{href}">{name}</a>{digest}</li>'
            result = FakeResponse(content=body.encode(), url=url, headers={"Content-Type": "text/html"})
        else:
            result = super().get(url, **kwargs)
            if self.mode == "missing_length":
                result.headers.pop("Content-Length", None)
        self.responses.append(result)
        return result


def test_rate_limited_install_keeps_official_hash_checks_and_respects_cooldown(tmp_path):
    session = LimitedSession()
    manager = _manager(tmp_path, session)
    result = manager.install_and_switch("0.147.0")
    assert result["status"]["runtime"]["selection"] == "0.147.0"
    assert any("expanded_assets" in url for url in session.calls)
    assert all(response.closed for response in session.responses)
    assert len([url for url in session.calls if "api.github.com" in url]) == 1
    manager._release_asset("0.147.0")
    assert len([url for url in session.calls if "api.github.com" in url]) == 1


@pytest.mark.parametrize("mode", ["foreign_link", "foreign_digest", "missing_digest", "ambiguous", "bad_hash", "missing_length"])
def test_release_page_fallback_never_accepts_unverified_package(tmp_path, mode):
    session = LimitedSession(mode=mode)
    manager = _manager(tmp_path, session)
    before = manager.status()["runtime"]
    with pytest.raises(CodexRuntimeError):
        manager.install_and_switch("0.147.0")
    assert manager.status()["runtime"] == before
    assert not manager.state_path.exists()
    assert list(manager.package_root.iterdir()) == []
    assert not list(manager.runtime_root.glob(".0.147.0-*"))
    assert all(response.closed for response in session.responses)
