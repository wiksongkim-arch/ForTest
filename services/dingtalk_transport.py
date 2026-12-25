"""文档和表格共用的钉钉 Streamable HTTP 传输层。"""

from __future__ import annotations

import json
import time
from itertools import count
from typing import Any

import requests

from backend.security.redaction import redact_text
from backend.security.url_validation import MCPURLValidationError, normalize_https_mcp_url
from services.dingtalk_config import is_dingtalk_gateway

# 钉钉网关各节点统一支持 2025-11-25；部分节点不接受 2026-07-28 会导致工具调用偶发 HTTP 400。
_VERSION = "2025-11-25"
_LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_CLIENT = {"name": "ForTest", "version": "1.0"}
_MAX_STREAM_BYTES = 32 * 1024 * 1024


class DingTalkMCPError(RuntimeError):
    """面向上层的安全错误，禁止携带请求地址、密钥或服务端响应原文。"""

    def __init__(self, message: str, *, error_code: str | None = None):
        super().__init__(message)
        # 保留脱敏且截断后的结构化错误码，供幂等步骤识别明确的临时状态；
        # 不保留原始响应或错误说明全文，避免密钥或地址进入重试链路。
        self.error_code = (
            redact_text(error_code.strip())[:120]
            if isinstance(error_code, str) and error_code.strip()
            else None
        )


class _RequiresHandshake(Exception):
    """仅在无副作用的目录探测明确不兼容时发起旧协议握手。"""


def _safe_error_code(value: object) -> str | None:
    """提取脱敏截断后的错误码，供调用方精确判断可重试的临时错误。"""

    if isinstance(value, str) and value.strip():
        safe = redact_text(value.strip())[:120]
        if safe:
            return safe
    return None


def _error_object_code(error: object) -> str | None:
    """仅提取字符串形式的 JSON-RPC 错误码，忽略泛化的数字错误码。"""

    if isinstance(error, dict):
        return _safe_error_code(error.get("code"))
    return None


def _error_object_detail(error: object) -> str:
    """提取并脱敏网关 JSON-RPC 错误码与说明，禁止回显地址、密钥或超长响应。"""

    parts: list[str] = []
    if isinstance(error, dict):
        code = error.get("code")
        if isinstance(code, (int, str)) and not isinstance(code, bool):
            parts.append(redact_text(str(code).strip())[:32])
        message = error.get("message")
        if isinstance(message, str) and message.strip():
            parts.append(redact_text(message.strip())[:300])
    elif isinstance(error, str) and error.strip():
        parts.append(redact_text(error.strip())[:300])
    return "：".join(part for part in parts if part)


def _response_error_info(response: requests.Response) -> tuple[str, str | None]:
    """安全解析非 2xx 网关响应，返回可展示详情与结构化错误码。"""

    try:
        payload = response.json()
    except Exception:
        return "", None
    if not isinstance(payload, dict):
        return "", None
    detail = _error_object_detail(payload.get("error"))
    # 兼容直接返回 errorCode/errorMsg 的网关错误结构，限制长度并统一脱敏。
    extra_parts: list[str] = []
    for key, limit in (("errorCode", 32), ("errorMsg", 300)):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            extra_parts.append(redact_text(value.strip())[:limit])
    if extra_parts and not detail:
        detail = "：".join(extra_parts)
    error_code = _safe_error_code(payload.get("errorCode"))
    if error_code is None:
        error_code = _error_object_code(payload.get("error"))
    return detail, error_code


def _response_error_detail(response: requests.Response) -> str:
    """保留既有详情提取入口，供展示与兼容调用复用。"""

    return _response_error_info(response)[0]


def _event_result(response: requests.Response, request_id: int, deadline: float) -> dict:
    """跳过心跳和进度通知，取得匹配的响应即结束，避免等待长连接关闭。"""

    data = []
    total = 0
    for line in response.iter_lines():
        total += len(line) + 1
        if total > _MAX_STREAM_BYTES or time.monotonic() > deadline:
            raise DingTalkMCPError("MCP 响应超出限制")
        if line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" "))
        if not line and data:
            event = b"\n".join(data).strip()
            data.clear()
            if event:
                message = json.loads(event)
                if isinstance(message, dict) and message.get("id") == request_id:
                    return message
    raise DingTalkMCPError("MCP 响应格式无效")


class DingTalkMCPTransport:
    """每个服务实例独立协商连接，旧的自建端点仍按无状态 JSON-RPC 调用。"""

    def __init__(self, mcp_url: str):
        try:
            self.mcp_url = normalize_https_mcp_url(mcp_url)
        except MCPURLValidationError:
            raise DingTalkMCPError("MCP URL 无效或不安全") from None
        self._request_deadline: float | None = None
        self._ids = count(1)
        self._modern = is_dingtalk_gateway(self.mcp_url)
        self._probe = self._modern
        self._parameters: dict[str, set[str]] = {}
        self.headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }

    def set_request_deadline(self, deadline: float | None) -> None:
        self._request_deadline = None if deadline is None else float(deadline)

    def _request_timeout(self) -> requests.adapters.TimeoutSauce:
        remaining = 35.0 if self._request_deadline is None else self._request_deadline - time.monotonic()
        if remaining <= 0:
            raise DingTalkMCPError("MCP 请求截止时间已到")
        return requests.adapters.TimeoutSauce(
            total=remaining, connect=min(5.0, remaining * 0.25), read=min(30.0, remaining),
        )

    def _call_mcp(self, method: str, params: dict | None = None) -> dict:
        headers = self.headers.copy()
        payload = {"jsonrpc": "2.0", "method": method, "params": dict(params or {})}
        notify = method == "notifications/initialized"
        if not notify:
            payload["id"] = next(self._ids)
        if self._modern:
            # 仅镜像协议与固定工具名称，不把文档、参数或密钥复制到请求头。
            headers.update({"MCP-Protocol-Version": _VERSION, "Mcp-Method": method})
            if method == "tools/call":
                headers["Mcp-Name"] = payload["params"]["name"]
            payload["params"]["_meta"] = {
                "io.modelcontextprotocol/protocolVersion": _VERSION,
                "io.modelcontextprotocol/clientInfo": _CLIENT,
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        try:
            timeout = self._request_timeout()
            deadline = time.monotonic() + timeout.total
            response = requests.post(
                self.mcp_url, json=payload, headers=headers, timeout=timeout,
                verify=True, allow_redirects=False, stream=True,
            )
            try:
                if self._probe and method == "tools/list" and response.status_code == 400:
                    try:
                        error = response.json().get("error") or {}
                    except (AttributeError, ValueError):
                        error = {}
                    if error.get("code") not in (-32020, -32021, -32022):
                        raise _RequiresHandshake
                    if error.get("code") == -32022 and any(
                        v in error.get("data", {}).get("supported", []) for v in _LEGACY_VERSIONS
                    ):
                        raise _RequiresHandshake
                status_code = getattr(response, "status_code", None)
                if isinstance(status_code, int) and status_code >= 400:
                    # 网关混合节点可能返回 HTTP 400 / JSON-RPC 错误；透出脱敏后的真实原因。
                    detail, error_code = _response_error_info(response)
                    suffix = f"：{detail}" if detail else ""
                    raise DingTalkMCPError(
                        f"MCP 服务返回错误（HTTP {status_code}）{suffix}",
                        error_code=error_code,
                    )
                response.raise_for_status()
                if isinstance(status_code, int) and not 200 <= status_code < 300:
                    raise DingTalkMCPError("MCP 服务返回错误")
                if notify:
                    return {}
                mime = str(response.headers.get("Content-Type", "")).partition(";")[0]
                body = (
                    _event_result(response, payload["id"], deadline)
                    if mime.strip().lower() == "text/event-stream" else response.json()
                )
                if method == "initialize" and (session := response.headers.get("MCP-Session-Id")):
                    if not all("!" <= char <= "~" for char in session):
                        raise DingTalkMCPError("MCP 响应格式无效")
                    self.headers["MCP-Session-Id"] = session
            finally:
                response.close()
        except (DingTalkMCPError, _RequiresHandshake):
            raise
        except Exception as exc:
            raise DingTalkMCPError(f"MCP 请求失败（{type(exc).__name__}）") from None
        if not isinstance(body, dict) or body.get("id", payload["id"]) != payload["id"]:
            raise DingTalkMCPError("MCP 响应格式无效")
        if "error" in body:
            if self._probe and method == "tools/list" and isinstance(body["error"], dict):
                if body["error"].get("code") in (-32600, -32602, -32002):
                    raise _RequiresHandshake
            detail = _error_object_detail(body.get("error"))
            suffix = f"：{detail}" if detail else ""
            raise DingTalkMCPError(
                f"MCP 服务返回错误{suffix}",
                error_code=_error_object_code(body.get("error")),
            )
        result = body.get("result")
        if not isinstance(result, dict):
            raise DingTalkMCPError("MCP result 格式无效")
        return result

    def _initialize(self) -> None:
        """兼容要求旧版会话的网关，后续请求沿用协商结果。"""

        self._modern = False
        result = self._call_mcp("initialize", {
            "protocolVersion": _LEGACY_VERSIONS[0], "clientInfo": _CLIENT, "capabilities": {},
        })
        version = result.get("protocolVersion")
        if version not in _LEGACY_VERSIONS:
            raise DingTalkMCPError("MCP 服务返回错误")
        self.headers["MCP-Protocol-Version"] = version
        self._call_mcp("notifications/initialized")

    def list_tools(self) -> list[dict[str, Any]]:
        """只读探测可用工具和参数；限制游标数量，避免异常目录无限翻页。"""

        try:
            page = self._call_mcp("tools/list")
        except _RequiresHandshake:
            self._initialize()
            page = self._call_mcp("tools/list")
        tools = []
        cursors = set()
        while True:
            items = page.get("tools")
            if not isinstance(items, list) or not all(isinstance(t, dict) for t in items):
                raise DingTalkMCPError("MCP 响应格式无效")
            tools.extend(items)
            cursor = page.get("nextCursor")
            if not cursor:
                break
            if not isinstance(cursor, str) or cursor in cursors or len(cursors) >= 32:
                raise DingTalkMCPError("MCP 响应格式无效")
            cursors.add(cursor)
            page = self._call_mcp("tools/list", {"cursor": cursor})
        self._parameters = {
            tool["name"]: set(tool["inputSchema"]["properties"])
            for tool in tools if isinstance(tool.get("name"), str)
            and isinstance(tool.get("inputSchema"), dict)
            and isinstance(tool["inputSchema"].get("properties"), dict)
        }
        self._probe = False
        return tools

    def call_tool(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if self._probe:
            self.list_tools()
        # 只允许只读目录协商重试，写入、复制和删除请求都不自动重放。
        return self._call_mcp("tools/call", {"name": tool_name, "arguments": arguments})

    def _tool_parameters(self, tool_name: str) -> set[str]:
        """按实际工具声明选择可选字段，旧接口不附加未知参数。"""

        if self._probe:
            self.list_tools()
        return self._parameters.get(tool_name, set())
