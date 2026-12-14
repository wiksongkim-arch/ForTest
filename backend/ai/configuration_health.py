"""配置级云模型目录与连接检测。

检测只请求官方兼容的模型目录，不提交业务提示词。请求禁止跨域重定向，避免
Authorization 头被意外带到其它主机；错误详情只暴露状态码和异常类型。
"""

from __future__ import annotations

from dataclasses import dataclass
from time import monotonic
from typing import Any

import requests

from backend.security.url_validation import validate_ai_base_url
from backend.settings.models import AIConfiguration, AIProtocol


@dataclass(frozen=True)
class ConfigurationHealthResult:
    ok: bool
    detail: str
    models: tuple[str, ...] = ()


def _models_endpoint(configuration: AIConfiguration) -> str:
    base = configuration.base_url.rstrip("/")
    if configuration.protocol == AIProtocol.anthropic:
        return f"{base}/v1/models"
    return f"{base}/models"


def _headers(configuration: AIConfiguration, api_key: str) -> dict[str, str]:
    if configuration.protocol == AIProtocol.anthropic:
        return {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "accept": "application/json",
        }
    if configuration.protocol == AIProtocol.gemini:
        return {
            "x-goog-api-key": api_key,
            "accept": "application/json",
        }
    return {
        "Authorization": f"Bearer {api_key}",
        "accept": "application/json",
    }


def _extract_models(payload: Any, api_key: str) -> tuple[str, ...]:
    if not isinstance(payload, dict):
        return ()
    raw = payload.get("data")
    if not isinstance(raw, list):
        raw = payload.get("models")
    if not isinstance(raw, list):
        return ()
    models: list[str] = []
    seen: set[str] = set()
    for item in raw[:500]:
        if not isinstance(item, dict):
            continue
        # Gemini 同时列出向量等非生成模型，Claude 目录可能含已退役项。
        methods = item.get("supportedGenerationMethods")
        if isinstance(methods, list) and "generateContent" not in methods:
            continue
        if item.get("lifecycle") == "retired":
            continue
        value = item.get("id") or item.get("name")
        if not isinstance(value, str):
            continue
        model = value.strip()
        if model.startswith("models/"):
            model = model.split("/", 1)[1]
        # 自定义网关返回的目录不可信，禁止将回显的凭据或标记带入控件和日志。
        if (
            not model or len(model) > 256 or model in seen
            or api_key in model or not model.isprintable()
            or any(c.isspace() or c in "<>?#" for c in model)
        ):
            continue
        seen.add(model)
        models.append(model)
    return tuple(models)


def fetch_cloud_catalog(
    configuration: AIConfiguration,
    api_key: str | None,
    *,
    session: Any = requests,
) -> ConfigurationHealthResult:
    """只读获取模型目录，不要求待编辑的模型仍在售。"""

    if configuration.protocol == AIProtocol.codex:
        return ConfigurationHealthResult(False, "Codex 必须使用本地运行时检测")
    if not isinstance(api_key, str) or not api_key.strip():
        return ConfigurationHealthResult(False, "API Key 未配置")
    # 旧版存量配置仍可载入，连接检测也不得将其中的查询凭据拼入新请求。
    try:
        validate_ai_base_url(configuration.base_url)
    except ValueError as exc:
        return ConfigurationHealthResult(False, str(exc))
    try:
        endpoint = _models_endpoint(configuration)
        key = api_key.strip()
        headers = _headers(configuration, key)
        deadline = monotonic() + min(float(configuration.timeout_seconds), 30.0)
        params: dict[str, str] = {}
        ids: dict[str, None] = {}
        cursors: set[str] = set()
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise requests.Timeout()
            response = session.get(
                endpoint,
                headers=headers,
                params=params,
                timeout=remaining,
                allow_redirects=False,
            )
            status_code = int(getattr(response, "status_code", 0))
            if 300 <= status_code <= 399:
                return ConfigurationHealthResult(False, "模型目录拒绝跨域重定向")
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict):
                return ConfigurationHealthResult(False, "连接成功，但模型目录为空或格式异常")
            ids.update(dict.fromkeys(_extract_models(payload, key)))
            # 只接受当前协议的游标，在同一个固定 URL 上续页，绝不跟随响应中的网址。
            if configuration.protocol == AIProtocol.gemini and payload.get("nextPageToken"):
                field, cursor = "pageToken", payload["nextPageToken"]
            elif configuration.protocol == AIProtocol.anthropic and payload.get("has_more"):
                field, cursor = "after_id", payload.get("last_id")
            else:
                break
            if (
                not isinstance(cursor, str) or not cursor or len(cursor) > 4096
                or cursor in cursors or key in cursor or len(cursors) >= 19
            ):
                return ConfigurationHealthResult(False, "模型目录分页异常")
            cursors.add(cursor)
            params = {field: cursor}
        models = tuple(ids)
    except requests.HTTPError as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        detail = f"连接检测失败（HTTP {status}）" if status else "连接检测失败（HTTP）"
        return ConfigurationHealthResult(False, detail)
    except (requests.RequestException, TypeError, ValueError) as exc:
        return ConfigurationHealthResult(
            False,
            f"连接检测失败（{type(exc).__name__}）",
        )
    if not models:
        return ConfigurationHealthResult(False, "连接成功，但模型目录为空或格式异常")
    return ConfigurationHealthResult(True, "检测通过", models)


def test_cloud_configuration(
    configuration: AIConfiguration,
    api_key: str | None,
    *,
    session: Any = requests,
) -> ConfigurationHealthResult:
    """连接检测仍须校验选定 ID，刷新目录成功不能视作已通过配置检测。"""

    catalog = fetch_cloud_catalog(configuration, api_key, session=session)
    if catalog.ok and configuration.model not in catalog.models:
        return ConfigurationHealthResult(
            False,
            "当前模型不在账号目录中，请编辑配置并刷新模型",
            catalog.models,
        )
    return catalog
