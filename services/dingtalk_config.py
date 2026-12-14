"""解析钉钉市场的连接设置，仅保留目标服务的 HTTPS 地址。"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlsplit

from backend.security.url_validation import MCPURLValidationError, normalize_https_mcp_url

MCP_MARKET = "https://aihub.dingtalk.com/#/mcp-market/mcp"
_GATEWAYS = {"mcp-gw.dingtalk.com", "mcp-gw.dingtalk.io"}
_NAMES = {
    "document": {"钉钉文档", "釘釘文件", "dingtalkdocs", "dingtalkdocument"},
    "spreadsheet": {
        "钉钉表格", "钉钉电子表格", "釘釘表格", "釘釘試算表",
        "dingtalksheets", "dingtalkspreadsheet",
    },
}


def is_dingtalk_gateway(url: str) -> bool:
    """仅对官方网关主动协商会话，保留原有自建 JSON-RPC 接口的调用方式。"""

    return urlsplit(url).hostname in _GATEWAYS


def checked_endpoint(value: object, *, imported: bool = False) -> str:
    """配置导入不自动信任第三方主机，自建网关仍可手动填写完整地址。"""

    url = normalize_https_mcp_url(value)
    parsed = urlsplit(url)
    if parsed.hostname in {"aihub.dingtalk.com", "mcp.dingtalk.com", "alidocs.dingtalk.com"}:
        raise MCPURLValidationError("Invalid MCP endpoint.")
    if is_dingtalk_gateway(url):
        if not parse_qs(parsed.query).get("key") or parsed.path in ("", "/"):
            raise MCPURLValidationError("Incomplete MCP endpoint.")
    elif imported:
        raise MCPURLValidationError("Unsupported MCP gateway.")
    return url


def _unique_object(items: list[tuple]) -> dict:
    # 禁止 JSON 的重复键静默替换已经解析的服务或地址。
    result = dict(items)
    if len(result) != len(items):
        raise ValueError
    return result


def parse_mcp_config(text: str, role: str) -> dict[str, str]:
    """只解析静态 HTTP 配置，绝不执行命令、解析环境变量或导入额外请求头。"""

    try:
        if role not in _NAMES or len(text) > 32767:
            raise ValueError
        raw = json.loads(text, object_pairs_hook=_unique_object)
        if not isinstance(raw, dict):
            raise ValueError
        entries = raw.get("mcpServers", raw)
        if not isinstance(entries, dict):
            raise ValueError
        if "url" in raw and "mcpServers" not in raw:
            entries = {next(iter(_NAMES[role])): raw}
        urls = {}
        for name, entry in entries.items():
            key = re.sub(r"[\s_-]+", "", name.casefold()).removesuffix("mcp")
            target = next((kind for kind, keys in _NAMES.items() if key in keys), None)
            if not target:
                continue
            if (
                target in urls
                or not isinstance(entry, dict)
                or entry.get("type", "http") not in ("http", "streamable-http", "streamableHttp")
                or entry.get("headers")
                or "command" in entry
            ):
                raise ValueError
            urls[target] = checked_endpoint(entry.get("url"), imported=True)
        if role not in urls:
            raise ValueError
        return urls
    except (TypeError, ValueError, RecursionError):
        # JSONDecodeError 会持有整份含凭据的原文，禁止传到错误对话框。
        raise MCPURLValidationError("Invalid MCP configuration.") from None
