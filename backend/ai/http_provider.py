"""云端模型调用的会话管理。不得跨任务复用客户端、密钥或请求内容。"""

from typing import Any

import httpx

from backend.ai.base import ProviderUnavailableError


class HTTPProvider:
    runtime_mode = "http"

    def __init__(self, session: Any | None) -> None:
        # 仅关闭自有连接池。调用方注入的 requests 会话由调用方管理。
        self._owns_session = session is None
        self._session = httpx.Client(verify=True, follow_redirects=False) if session is None else session
        self._cancelled = self._closed = False

    def cancel(self) -> None:
        self._cancelled = True
        self.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._owns_session:
            try:
                self._session.close()
            except Exception:
                pass

    def _post_json(
        self, endpoint: str, payload: dict[str, Any], headers: dict[str, str],
        timeout: float, *, redirect_error: str,
    ) -> Any:
        """统一 TLS 和重定向约束，先拦截携带凭据的重定向，再解析响应。"""

        if self._closed or self._cancelled:
            raise ProviderUnavailableError("AI 配置客户端已关闭")
        options = {} if self._owns_session else {"verify": True, "allow_redirects": False}
        response = self._session.post(endpoint, json=payload, headers=headers, timeout=timeout, **options)
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and 300 <= status < 400:
            raise ProviderUnavailableError(redirect_error)
        if self._cancelled:
            raise ProviderUnavailableError("AI 配置客户端已关闭")
        response.raise_for_status()
        return response
