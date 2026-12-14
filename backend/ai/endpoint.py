"""模型请求共用的 HTTPS 地址校验，统一拒绝 URL 内嵌凭据、查询和片段。"""

from urllib.parse import urlsplit, urlunsplit


def normalize_https_base_url(value: str) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip()
    if (
        not candidate
        or "?" in candidate
        or "#" in candidate
        or "\\" in candidate
        or any(ord(character) < 32 for character in candidate)
    ):
        return None
    try:
        parsed = urlsplit(candidate)
        hostname = parsed.hostname
        port = parsed.port
        if (
            parsed.scheme.lower() != "https"
            or not hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            return None
    except (TypeError, ValueError, UnicodeError):
        return None
    authority = f"[{hostname}]" if ":" in hostname else hostname
    if port is not None:
        authority = f"{authority}:{port}"
    return urlunsplit(
        ("https", authority, parsed.path.rstrip("/"), "", "")
    )
