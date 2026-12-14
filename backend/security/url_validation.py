"""钉钉 MCP 与云模型端点的凭据安全校验。"""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit


MAX_MCP_URL_LENGTH = 4096
_ENCODED_CONTROL = re.compile(
    r"%(?:0[0-9a-f]|1[0-9a-f]|7f|8[0-9a-f]|9[0-9a-f])",
    re.IGNORECASE,
)


class MCPURLValidationError(ValueError):
    """An MCP URL failed validation; its message never contains the URL."""


def validate_ai_base_url(value: str) -> str:
    """AI 地址会以明文持久化，不允许在其中夹带查询串、片段或用户信息。

    仅在编辑、查询和保存时调用，已有配置仍可加载并由用户修正。
    """

    url = value.strip()
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https" or not parsed.hostname or parsed.port == 0
            or parsed.username is not None or parsed.password is not None
            or any(c in url for c in ("?", "#", "\\"))
            or not url.isprintable() or any(c.isspace() for c in url)
        ):
            raise ValueError
    except ValueError:
        raise ValueError("请填写不含凭据、查询参数和片段的 HTTPS API 地址") from None
    return url.rstrip("/")


def normalize_https_mcp_url(value: object) -> str:
    """Return a normalized HTTPS MCP URL without exposing it on failure.

    Credential-bearing query strings are supported. Userinfo, fragments,
    controls, backslashes and ambiguous/oversized URLs are rejected before a
    transport receives the value.
    """

    if not isinstance(value, str):
        raise MCPURLValidationError("MCP URL is invalid.")
    candidate = value
    if (
        not candidate
        or len(candidate) > MAX_MCP_URL_LENGTH
        or "\\" in candidate
        or any(
            character.isspace()
            or ord(character) < 32
            or 127 <= ord(character) <= 159
            for character in candidate
        )
        or _ENCODED_CONTROL.search(candidate)
    ):
        raise MCPURLValidationError("MCP URL is invalid.")
    try:
        parsed = urlsplit(candidate)
        hostname = parsed.hostname
        port = parsed.port
    except (TypeError, ValueError, UnicodeError):
        raise MCPURLValidationError("MCP URL is invalid.") from None
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or port == 0
    ):
        raise MCPURLValidationError("MCP URL must be a safe HTTPS URL.")

    authority = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None:
        authority = f"{authority}:{port}"
    return urlunsplit(("https", authority, parsed.path, parsed.query, ""))
