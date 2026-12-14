"""Live model catalogs used only by the AI settings page."""

from __future__ import annotations

from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import requests

from backend.ai.base import ProviderUnavailableError
from backend.ai.codex_provider import CodexProvider
from backend.security.url_validation import validate_ai_base_url
from backend.settings.models import (
    MiniMaxSettings,
    OpenAICompatibleSettings,
    ProviderName,
    SettingsSnapshot,
)


def _minimax_models_endpoint(base_url: str) -> str:
    parsed = urlsplit(base_url.rstrip("/"))
    path = parsed.path.rstrip("/")
    if path.endswith("/v1"):
        path = f"{path}/models"
    else:
        path = f"{path}/v1/models"
    return urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def _legacy_catalog(
    settings: MiniMaxSettings | OpenAICompatibleSettings,
    api_key: str | None,
    session: Any,
    *,
    minimax: bool,
) -> list[dict[str, Any]]:
    """旧 API 共用目录读取、脱敏与去重；保留各自的数量上限、路径和响应字段。"""

    label = "MiniMax" if minimax else "OpenAI 兼容"
    channel = "MiniMax " if minimax else "OpenAI 兼容通道"
    failure = "MiniMax 模型列表获取失败。" if minimax else "OpenAI 兼容模型列表获取失败。"
    key = api_key.strip() if isinstance(api_key, str) else ""
    if not key:
        raise ProviderUnavailableError(f"{label} API Key 未配置，无法刷新模型列表。")
    try:
        base = validate_ai_base_url(settings.base_url)
        endpoint = _minimax_models_endpoint(base) if minimax else f"{base}/models"
        response = session.get(
            endpoint, headers={"Authorization": f"Bearer {key}"},
            timeout=min(float(settings.timeout_seconds), 30.0), allow_redirects=False,
        )
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and 300 <= status < 400:
            raise ValueError("不允许携带密钥重定向")
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise ProviderUnavailableError(failure) from None
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise ProviderUnavailableError(f"{channel}返回了无效的模型列表。")

    models = {}
    for item in payload["data"][:200 if minimax else 500]:
        if not isinstance(item, dict):
            continue
        model = str(item.get("id") or "").strip()
        if not model or len(model) > 128 or model in models or key in model or not model.isprintable():
            continue
        entry = {
            "id": model, "label": model, "description": "",
            "is_default": not minimax and model == settings.model,
            "reasoning_efforts": [],
        }
        if not minimax:
            entry["speed_tiers"] = []
        models[model] = entry
    if not models:
        raise ProviderUnavailableError(f"{channel}未返回可用模型。")
    return list(models.values())


def list_minimax_models(
    settings: MiniMaxSettings,
    api_key: str | None,
    *,
    session: Any = requests,
) -> list[dict[str, Any]]:
    """读取当前 MiniMax 账号可用的模型，不跟随重定向。"""

    return _legacy_catalog(settings, api_key, session, minimax=True)


def list_openai_compatible_models(
    settings: OpenAICompatibleSettings,
    api_key: str | None,
    *,
    session: Any = requests,
) -> list[dict[str, Any]]:
    """读取当前 OpenAI 兼容通道公开给该密钥的模型目录。"""

    return _legacy_catalog(settings, api_key, session, minimax=False)


def list_provider_models(
    provider: ProviderName,
    snapshot: SettingsSnapshot,
    *,
    codex_provider_factory: Callable[..., CodexProvider] = CodexProvider,
    minimax_session: Any = requests,
) -> dict[str, Any]:
    """Return one provider catalog without mutating saved settings."""

    if provider == ProviderName.codex:
        codex = codex_provider_factory(
            snapshot.settings.ai.codex,
            snapshot.secrets.reveal("codex_api_key"),
        )
        try:
            models = codex.list_models()
        finally:
            codex.close()
        source = "codex_app_server"
    elif provider == ProviderName.minimax:
        models = list_minimax_models(
            snapshot.settings.ai.minimax,
            snapshot.secrets.reveal("minimax_api_key"),
            session=minimax_session,
        )
        source = "minimax_api"
    elif provider == ProviderName.openai_compatible:
        models = list_openai_compatible_models(
            snapshot.settings.ai.openai_compatible,
            snapshot.secrets.reveal("openai_compatible_api_key"),
            session=minimax_session,
        )
        source = "openai_compatible_api"
    else:
        raise ProviderUnavailableError(
            "该 Provider 不支持动态模型列表。"
        )
    return {
        "provider": provider.value,
        "source": source,
        "models": models,
    }
