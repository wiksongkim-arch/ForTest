"""原生 AI 配置入口的 Codex CLI 密钥与目录行为。"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from backend.settings.secrets import MemorySecretStore
from backend.settings.service import SettingsService, ai_configuration_secret_name
from backend.settings.store import SettingsRepository
from windows_native.native_service import NativeService


class RuntimeStub:
    def __init__(self, path: str = "C:/ForTest/codex.exe") -> None:
        self.installed: list[str] = []
        self.path = path

    def install_and_switch(self, version: str) -> dict:
        """模拟切换后返回真实服务使用的活动运行时目录。"""

        self.installed.append(version)
        return {
            "status": {
                "runtime": {
                    "selection": version,
                    "version": "0.144.4" if version == "bundled" else version,
                    "path": self.path,
                    "available": True,
                    "bundled": version == "bundled",
                }
            }
        }

    def ensure_available(self, version: str):
        self.installed.append(version)
        return self.path


def test_native_codex_save_ignores_api_key_and_clears_legacy_secret(tmp_path):
    secrets = MemorySecretStore()
    settings = SettingsService(
        SettingsRepository(tmp_path / "settings.json"),
        secrets,
        environment={},
    )
    configuration_id = "codex-cli"
    secrets.set(ai_configuration_secret_name(configuration_id), "legacy-api-key")
    native = NativeService.__new__(NativeService)
    native.settings = settings
    native.codex_runtimes = RuntimeStub()

    view = native.save_ai_configuration(
        {
            "id": configuration_id,
            "name": "本机 Codex",
            "provider": "codex",
            "model": "gpt-5.6-terra",
            "codex_cli_source": "builtin",
            "codex_cli_version": "bundled",
            # 兼容旧调用方的输入也必须被忽略并清理。
            "use_dedicated_api_key": True,
            "api_key": "new-api-key-that-must-not-be-saved",
        }
    )

    item = view["configurations"][0]
    assert item["provider_label"] == "Codex CLI"
    assert item["complete"] is True
    assert "secret_status" not in item
    assert "use_dedicated_api_key" not in item
    assert item["timeout_seconds"] == 900
    assert secrets.get(ai_configuration_secret_name(configuration_id)) is None
    assert native.codex_runtimes.installed == ["bundled"]


def test_codex_model_refresh_uses_selected_cli_without_api_key(
    monkeypatch,
    tmp_path,
):
    captured = {}

    class ProviderStub:
        def __init__(self, settings, api_key):
            captured["settings"] = settings
            captured["api_key"] = api_key

        def list_models(self):
            return [{"id": "gpt-5.6-sol", "label": "GPT-5.6 Sol"}]

        def close(self):
            captured["closed"] = True

    monkeypatch.setattr(
        "windows_native.native_service.CodexProvider",
        ProviderStub,
    )
    native = NativeService.__new__(NativeService)
    cli_path = tmp_path / "codex.exe"
    cli_path.write_bytes(b"test")
    native.codex_runtimes = RuntimeStub(str(cli_path))

    catalog = native.get_codex_configuration_models(
        {
            "model": "gpt-5.6-terra",
            "codex_cli_source": "builtin",
            "codex_cli_version": "0.147.0",
            "reasoning_effort": "high",
            "inference_speed": "fast",
            "max_concurrency": 2,
            "timeout_seconds": 600,
        }
    )

    assert catalog["models"][0]["id"] == "gpt-5.6-sol"
    assert native.codex_runtimes.installed == ["0.147.0"]
    assert captured["api_key"] is None
    assert captured["settings"].use_dedicated_api_key is False
    assert captured["settings"].cli_path == str(cli_path)
    assert captured["closed"] is True


def test_cloud_refresh_uses_unsaved_form_and_never_writes_draft(tmp_path, monkeypatch):
    """新建时无需先保存，编辑时只允许原端点使用已保存密钥。"""

    storage = tmp_path / "settings.json"
    native = NativeService.__new__(NativeService)
    native.settings = SettingsService(SettingsRepository(storage), MemorySecretStore(), environment={})
    get = Mock()
    get.return_value.status_code = 200
    get.return_value.json.return_value = {
        "data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]
    }
    monkeypatch.setattr("backend.ai.configuration_health.requests.get", get)
    draft = {"provider": "deepseek", "base_url": "https://api.deepseek.com/", "api_key": "test-input"}
    result = native.get_cloud_configuration_models({**draft, "model": "", "name": ""})
    assert result["models"] == ["deepseek-flash", "deepseek-v4-pro"]
    assert "test-input" not in repr(result)
    assert get.call_args.args == ("https://api.deepseek.com/models",)
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer test-input"
    assert get.call_args.kwargs["allow_redirects"] is False
    assert not storage.exists()
    for suffix in ("?private=example", "#example", "?"):
        invalid = {**draft, "base_url": draft["base_url"] + suffix}
        for operation in (native.get_cloud_configuration_models, native.save_ai_configuration):
            with pytest.raises(ValueError, match="HTTPS") as exc:
                operation(invalid)
            assert "example" not in str(exc.value)
        assert not storage.exists()

    item = native.save_ai_configuration(draft)["configurations"][0]
    assert item["model"] == "deepseek-flash"
    before = storage.read_bytes()
    result = native.get_cloud_configuration_models({**item, "model": "deepseek-v4.1-flash"})
    assert result["models"][0] == "deepseek-flash"
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer test-input"
    other = "https://other.example.test/v1"
    for changes in (
        {"base_url": other}, {"provider": "openai"}, {"clear_api_key": True},
        {"base_url": "http://example.test", "api_key": "unused"},
        {"base_url": other + "?private=1", "api_key": "unused"},
        {"id": None}, {"id": "unknown"}, {"api_key": "••••••"},
    ):
        with pytest.raises(ValueError):
            native.get_cloud_configuration_models({**item, **changes})
    assert get.call_count == 2
    native.get_cloud_configuration_models({**item, "api_key": "new-input", "base_url": other})
    assert get.call_args.args == (other + "/models",)
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer new-input"
    assert storage.read_bytes() == before
    native.delete_ai_configuration(item["id"])
    with pytest.raises(ValueError):
        native.get_cloud_configuration_models(item)
    assert get.call_count == 3


def _native_ai_service(tmp_path):
    secrets = MemorySecretStore()
    settings = SettingsService(
        SettingsRepository(tmp_path / "settings.json"),
        secrets,
        environment={},
    )
    native = NativeService.__new__(NativeService)
    native.settings = settings
    native.codex_runtimes = RuntimeStub(str(tmp_path / "codex.exe"))
    return native


def _deepseek_payload(**overrides):
    return {
        "id": "deepseek",
        "name": "DeepSeek",
        "provider": "deepseek",
        "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com",
        "reasoning_effort": "max",
        "inference_speed": "standard",
        "response_format_mode": "json_object",
        "vision_enabled": False,
        "api_key": "synthetic-deepseek-key",
        **overrides,
    }


def _codex_payload(configuration_id, model, effort, speed):
    return {
        "id": configuration_id,
        "name": configuration_id,
        "provider": "codex",
        "model": model,
        "reasoning_effort": effort,
        "inference_speed": speed,
        "codex_cli_source": "builtin",
        "codex_cli_version": "bundled",
    }


def test_generation_model_info_reports_effective_deepseek_values(tmp_path):
    native = _native_ai_service(tmp_path)
    native.save_ai_configuration(_deepseek_payload())
    native.save_ai_configuration(_codex_payload("luna", "gpt-5.6-luna", "max", "fast"))
    native.save_ai_configuration(_codex_payload("sol", "gpt-6.1-sol", "xhigh", "standard"))

    info = native.generation_model_info()

    assert info == {
        "provider": "mixed",
        "model_name": "按配置顺序",
        "model_version": "deepseek-flash → gpt-5.6-luna → gpt-6.1-sol",
        "reasoning_effort": "max",
        "inference_speed": "不适用",
        "runtime": "能力路由",
    }


def test_generation_model_info_uses_capability_fallback_and_not_applicable(tmp_path):
    native = _native_ai_service(tmp_path)
    native.save_ai_configuration(
        _deepseek_payload(reasoning_effort="low")
    )

    info = native.generation_model_info()

    # 配置值不在 DeepSeek 支持列表时，显示与请求一致的默认 high。
    assert info["reasoning_effort"] == "high"
    assert info["inference_speed"] == "不适用"

    other_dir = tmp_path / "other"
    other_dir.mkdir()
    other = _native_ai_service(other_dir)
    other.save_ai_configuration(
        {
            "id": "minimax",
            "name": "MiniMax",
            "provider": "minimax",
            "model": "MiniMax-M3.1-Flash",
            "base_url": "https://api.minimaxi.com/v1",
            "api_key": "synthetic-minimax-key",
        }
    )
    unsupported = other.generation_model_info()
    assert unsupported["reasoning_effort"] == "不适用"
    assert unsupported["inference_speed"] == "不适用"


def test_generation_model_info_follows_custom_policy_first_configuration(tmp_path):
    native = _native_ai_service(tmp_path)
    native.save_ai_configuration(_codex_payload("sol", "gpt-6.1-sol", "xhigh", "standard"))
    native.save_ai_configuration(_deepseek_payload())
    native.save_test_case_model_policy("case_generation", "custom", ["deepseek", "sol"])

    info = native.generation_model_info()

    assert info["model_name"] == "自定义模型链"
    assert info["model_version"] == "deepseek-flash → gpt-6.1-sol"
    assert info["reasoning_effort"] == "max"
    assert info["inference_speed"] == "不适用"


def test_native_deepseek_save_normalizes_legacy_incompatible_flags(tmp_path):
    native = _native_ai_service(tmp_path)

    view = native.save_ai_configuration(
        _deepseek_payload(
            vision_enabled=True,
            response_format_mode="json_schema",
        )
    )

    item = view["configurations"][0]
    assert item["vision_enabled"] is False
    assert item["response_format_mode"] == "json_object"
