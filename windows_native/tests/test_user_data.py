"""统一用户数据、偏好与卸载契约测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from windows_native.desktop_preferences import DesktopPreferences
from windows_native.paths import (
    app_data_root,
    prepare_runtime,
    remove_user_data,
)
from windows_native.update_service import UpdateService
from windows_native import main as native_main


@pytest.fixture
def fast_profile(monkeypatch, tmp_path):
    """测试时将两版目录和工作目录限制在临时空间。"""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.delenv("FORTEST_FAST_USER_DATA_DIR", raising=False)
    monkeypatch.setenv("FORTEST_USER_DATA_DIR", str(tmp_path / "other"))
    return tmp_path


@pytest.mark.parametrize("folder", ["ForTest/UserData", "QAQ/UserData", "ForTester/UserData", "PRDtoCASE"])
def test_fast_neither_migrates_nor_deletes_other_profiles(fast_profile, folder):
    other = fast_profile / folder / "data" / "settings.json"
    other.parent.mkdir(parents=True)
    other.write_text('{"ai":{"configurations":[{"id":"other"}]}}', encoding="utf-8")
    root = prepare_runtime()
    assert root == fast_profile / "ForTest-Fast" / "UserData"
    assert not (root / "data" / "settings.json").exists()
    assert "ai_config:other:api_key" not in native_main._user_secret_names()
    remove_user_data()
    assert not root.exists()
    assert other.is_file()


def test_fast_rejects_removal_of_redirected_directory(monkeypatch, fast_profile):
    other = fast_profile / "ForTest" / "UserData"
    other.mkdir(parents=True)
    monkeypatch.setenv("FORTEST_FAST_USER_DATA_DIR", str(other))
    with pytest.raises(RuntimeError, match="安全校验"):
        remove_user_data()
    assert other.is_dir()
    assert native_main._delete_all_user_data() == 1


def test_fast_uses_separate_credentials_and_run_key():
    from backend.settings.secrets import SERVICE_NAME
    from windows_native.startup_registration import VALUE_NAME

    assert SERVICE_NAME == VALUE_NAME == "ForTest-Fast"


def test_preferences_cover_language_guide_profile_and_update_foundation(tmp_path: Path):
    preferences = DesktopPreferences(tmp_path)
    assert preferences.get_language() == "zh_CN"
    assert preferences.set_language("en_US") == "en_US"
    assert preferences.get_language() == "en_US"
    assert preferences.get_guide_dismissed() is False
    preferences.set_guide_dismissed(True)
    assert preferences.get_guide_dismissed() is True
    assert preferences.get_user_profile() == {
        "display_name": "免费用户",
        "membership": "free",
        "membership_expires_at": "permanent",
    }
    update = UpdateService(tmp_path, preferences)
    assert update.can_check() is True
    assert update.state.manifest_url == "https://github.com/wiksongkim-arch/ForTest"
    assert preferences.set_update_preferences(
        enabled=True,
        channel="beta",
        manifest_url="https://github.com/wiksongkim-arch/ForTest/releases/latest/",
    ) == {
        "enabled": True,
        "channel": "beta",
        "manifest_url": "https://github.com/wiksongkim-arch/ForTest",
    }
    assert DesktopPreferences(tmp_path).get_update_preferences()["channel"] == "beta"

    with pytest.raises(ValueError):
        preferences.set_update_preferences(
            enabled=True,
            channel="stable",
            manifest_url="https://updates.example.test/manifest.json",
        )


def test_full_cleanup_enumerates_dynamic_ai_secret_names(fast_profile):
    settings = app_data_root() / "data" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(
        '{"ai":{"configurations":[{"id":"custom-provider"}]}}',
        encoding="utf-8",
    )
    assert "ai_config:custom-provider:api_key" in native_main._user_secret_names()
