"""
钉钉 MCP 服务 - 通过 HTTP API 直接调用钉钉 MCP
文档：https://alidocs.dingtalk.com
"""
import json
from typing import Dict, Any, List

from backend.security.redaction import redact_text
from services.dingtalk_transport import DingTalkMCPError, DingTalkMCPTransport


def extract_node_id(value: str) -> str:
    candidate = value.strip()
    if "/nodes/" in candidate:
        candidate = candidate.split("/nodes/", 1)[1]
    candidate = candidate.split("?", 1)[0].split("#", 1)[0]
    if not candidate or "/" in candidate or "\\" in candidate:
        raise DingTalkMCPError("无效的钉钉节点标识")
    return candidate


def unwrap_tool_result(tool_name: str, result: object) -> dict[str, Any]:
    """Unwrap supported MCP structured/JSON-text result envelopes."""
    if not isinstance(result, dict):
        raise DingTalkMCPError(f"{tool_name} 返回格式无效")
    if result.get("isError") is True:
        raise _is_error_envelope_failure(tool_name, _error_envelope_payload(result))

    if "structuredContent" in result:
        structured = result["structuredContent"]
        if not isinstance(structured, dict):
            raise DingTalkMCPError(f"{tool_name} 返回结构化内容无效")
        if structured.get("isError") is True:
            raise _is_error_envelope_failure(tool_name, structured)
        return structured

    if "content" in result:
        content = result["content"]
        if not isinstance(content, list):
            raise DingTalkMCPError(f"{tool_name} 返回内容无效")
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "text":
                continue
            text = item.get("text")
            if not isinstance(text, str):
                continue
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                continue
            if isinstance(parsed, dict):
                if any(
                    key in parsed
                    for key in ("structuredContent", "content", "isError")
                ):
                    return unwrap_tool_result(tool_name, parsed)
                return parsed
        raise DingTalkMCPError(f"{tool_name} 未返回有效 JSON 内容")

    # Some MCP implementations return the typed payload directly.
    return result


def _gateway_failure_detail(payload: dict[str, Any]) -> str:
    """提取并脱敏网关业务失败的错误码与说明，禁止回显地址、密钥或超长响应。"""

    parts: list[str] = []
    for key, limit in (("errorCode", 120), ("errorMsg", 300)):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            parts.append(redact_text(value.strip())[:limit])
    if not parts:
        # 兼容网关以 error 对象返回业务失败的 MCP 结果。
        error = payload.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            if isinstance(code, (str, int)) and not isinstance(code, bool):
                parts.append(redact_text(str(code).strip())[:120])
            message = error.get("message")
            if isinstance(message, str) and message.strip():
                parts.append(redact_text(message.strip())[:300])
        elif isinstance(error, str) and error.strip():
            parts.append(redact_text(error.strip())[:300])
    return "：".join(parts)


def _gateway_error_code(payload: dict[str, Any]) -> str | None:
    """保留脱敏后的结构化 errorCode，避免仅靠截断文本猜测是否可重试。"""

    candidates: list[object] = [payload.get("errorCode")]
    error = payload.get("error")
    if isinstance(error, dict):
        candidates.append(error.get("code"))
        candidates.append(error.get("errorCode"))
    for value in candidates:
        if isinstance(value, str) and value.strip():
            safe = redact_text(value.strip())[:120]
            if safe:
                return safe
    return None


def _is_error_envelope_failure(
    tool_name: str,
    payload: dict[str, Any],
) -> DingTalkMCPError:
    """为 isError 信封保留脱敏错误码与说明，避免只透出通用失败文本。"""

    detail = _gateway_failure_detail(payload)
    message = (
        f"{tool_name} 执行失败：{detail}" if detail else f"{tool_name} 执行失败"
    )
    return DingTalkMCPError(message, error_code=_gateway_error_code(payload))


def _error_envelope_payload(result: dict[str, Any]) -> dict[str, Any]:
    """从 isError 信封中取出结构化失败载荷，兼容 MCP 文本 JSON 内容。"""

    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    content = result.get("content")
    if isinstance(content, list):
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "text":
                continue
            text = item.get("text")
            if not isinstance(text, str):
                continue
            try:
                parsed = json.loads(text)
            except (TypeError, ValueError):
                continue
            if isinstance(parsed, dict):
                return parsed
    return result


# 钉钉刚复制的表格存在异步初始化窗口；仅重试明确的初始化或暂时不可用状态。
# 权限不足、节点不存在、参数错误、格式不支持等永久业务错误不在此列，必须快速失败。
_TRANSIENT_ERROR_CODES = frozenset(
    {
        "invalidrequest.document.stillinitializing",
        "invalidrequest.document.initializing",
    }
)
_TRANSIENT_ERROR_NAMES = frozenset(
    {
        "stillinitializing",
        "initializing",
        "serviceunavailable",
        "temporarilyunavailable",
        "toomanyrequests",
    }
)


def is_retryable_dingtalk_error(error: BaseException) -> bool:
    """判断是否为明确可重试的钉钉临时错误，避免永久错误被误判。"""

    code = getattr(error, "error_code", None)
    if isinstance(code, str) and code.strip():
        normalized = code.strip().casefold()
        # 兼容网关在不同接口上给同一初始化状态加不同命名空间前缀。
        return (
            normalized in _TRANSIENT_ERROR_CODES
            or normalized.rsplit(".", 1)[-1] in _TRANSIENT_ERROR_NAMES
        )
    # 旧网关未返回结构化 errorCode 时，只匹配已确认的初始化提示语。
    message = str(error).casefold()
    return "stillinitializing" in message or "still initializing" in message


def require_success_result(tool_name: str, result: object) -> dict[str, Any]:
    """校验网关业务状态；success/ok 为 false 时抛出带脱敏错误码的异常。"""

    payload = unwrap_tool_result(tool_name, result)
    if payload.get("success") is False or payload.get("ok") is False:
        detail = _gateway_failure_detail(payload)
        message = (
            f"{tool_name} 执行失败：{detail}" if detail else f"{tool_name} 执行失败"
        )
        raise DingTalkMCPError(message, error_code=_gateway_error_code(payload))
    return payload


class DingTalkMCPClient(DingTalkMCPTransport):
    """复用工具结果拆包与错误保护，避免两个服务的校验逻辑产生偏差。"""

    def _require_dict(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
    ) -> dict[str, Any]:
        """调用工具并拆包；网关明确返回业务失败时保留脱敏后的真实原因。"""

        try:
            return require_success_result(
                tool_name,
                self.call_tool(tool_name, arguments),
            )
        except DingTalkMCPError as exc:
            # 保留结构化错误码，同时继续断开异常链，避免原始响应进入回溯。
            raise DingTalkMCPError(str(exc), error_code=exc.error_code) from None
        except Exception as exc:
            raise DingTalkMCPError(
                f"{tool_name} 调用失败（{type(exc).__name__}）"
            ) from None

    def _require_success(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
    ) -> None:
        """只校验操作是否成功，不向调用方返回数据载荷。"""

        self._require_dict(tool_name, arguments)


class _DirectorySnapshot(list):
    """保留列表接口，同时标记目录是否跨页，以便异步复制做更严格的归属核验。"""

    def __init__(self, nodes, *, paginated: bool):
        super().__init__(nodes)
        self.paginated = paginated


class DingTalkMCPService(DingTalkMCPClient):
    """钉钉文档 MCP 服务。"""

    def get_document_info(self, node_id: str) -> dict[str, Any]:
        return self._require_dict("get_document_info", {"nodeId": node_id})

    def list_nodes(self, folder_id: str) -> list[dict[str, Any]]:
        """按游标读完目录。分页异常时不返回部分结果，避免把旧文件误判为新副本。"""

        arguments = {"folderId": folder_id}
        nodes = []
        seen_ids = set()
        cursors = set()
        total = None
        for _ in range(256):
            page = self._require_dict("list_nodes", arguments)
            items = page.get("nodes", page.get("items"))
            if page.get("success") is False or page.get("ok") is False or not isinstance(items, list):
                raise DingTalkMCPError("list_nodes 未返回有效节点列表")
            if page.get("totalCount") is not None:
                count = page["totalCount"]
                if type(count) is not int or count < 0 or (total is not None and count != total):
                    raise DingTalkMCPError("list_nodes 目录分页不一致")
                total = count
            for item in items:
                if not isinstance(item, dict):
                    raise DingTalkMCPError("list_nodes 未返回有效节点列表")
                raw = item.get("nodeId") or item.get("dentryUuid") or item.get("id")
                if not isinstance(raw, str):
                    raise DingTalkMCPError("list_nodes 缺少节点标识")
                node_id = extract_node_id(raw)
                if node_id in seen_ids:
                    raise DingTalkMCPError("list_nodes 目录分页不一致")
                seen_ids.add(node_id)
                nodes.append({**item, "nodeId": node_id})
            cursor = page.get("nextPageToken")
            if cursor is None or cursor == "":
                if page.get("hasMore") or (total is not None and total != len(nodes)):
                    raise DingTalkMCPError("list_nodes 目录分页不完整")
                return _DirectorySnapshot(nodes, paginated=bool(cursors))
            if not isinstance(cursor, str) or not cursor.strip() or cursor in cursors:
                raise DingTalkMCPError("list_nodes 分页游标无效")
            cursors.add(cursor)
            arguments = {"folderId": folder_id, "pageToken": cursor}
        raise DingTalkMCPError("list_nodes 目录分页超出限制")

    def copy_document(
        self,
        node_id: str,
        target_folder_id: str,
    ) -> dict[str, Any]:
        return self._require_dict(
            "copy_document",
            {"nodeId": node_id, "targetFolderId": target_folder_id},
        )

    def create_file(
        self,
        name: str,
        file_type: str,
        folder_id: str,
    ) -> dict[str, Any]:
        return self._require_dict(
            "create_file",
            {"name": name, "type": file_type, "folderId": folder_id},
        )

    def rename_document(self, node_id: str, name: str) -> None:
        self._require_success(
            "rename_document",
            {"nodeId": node_id, "newName": name},
        )

    def delete_document(self, node_id: str) -> None:
        self._require_success("delete_document", {"nodeId": node_id})

    def get_document_content(self, url: str) -> dict[str, Any]:
        return self._require_dict(
            "get_document_content",
            {"nodeId": extract_node_id(url)},
        )

    def get_document_name(self, url: str) -> str:
        info = self.get_document_info(extract_node_id(url))
        name = info.get("name")
        return name if isinstance(name, str) and name else "测试用例"

    def list_document_blocks(self, node_id: str, start_index: int = 0, end_index: int = None) -> Dict[str, Any]:
        """
        查询钉钉文档的一级块元素列表

        Args:
            node_id: 文档标识（支持文档链接 URL 或 dentryUuid）
            start_index: 起始位置
            end_index: 终止位置

        Returns:
            文档块列表
        """
        params = {"nodeId": node_id, "startIndex": start_index}
        if end_index is not None:
            params["endIndex"] = end_index

        return self.call_tool("list_document_blocks", params)

    def get_document_text_content(self, node_id: str) -> str:
        """
        获取钉钉文档的纯文本内容

        Args:
            node_id: 文档标识

        Returns:
            文档的文本内容
        """
        blocks_result = self.list_document_blocks(node_id)

        texts = []
        blocks = blocks_result.get("blocks", [])

        for block in blocks:
            block_type = block.get("blockType", "")
            content = block.get("content", {})

            if block_type == "text":
                # 文本块
                texts.append(content.get("text", ""))
            elif block_type == "heading":
                # 标题块
                level = content.get("level", 1)
                text = content.get("text", "")
                texts.append(f"{'#' * level} {text}")
            elif block_type == "list":
                # 列表块
                items = content.get("items", [])
                for i, item in enumerate(items, 1):
                    texts.append(f"{i}. {item}")
            elif block_type == "code":
                # 代码块
                language = content.get("language", "")
                code = content.get("code", "")
                texts.append(f"```{language}\n{code}\n```")
            elif block_type == "quote":
                # 引用块
                text = content.get("text", "")
                texts.append(f"> {text}")
            elif block_type == "image":
                # 图片块
                url = content.get("url", "")
                texts.append(f"![image]({url})")
            elif block_type == "table":
                # 表格块
                rows = content.get("rows", [])
                for row in rows:
                    texts.append(" | ".join(str(cell) for cell in row))

        return "\n\n".join(texts)

    def fetch_document(self, url: str) -> Dict[str, Any]:
        """
        获取钉钉文档内容（通过 URL）

        Args:
            url: 钉钉文档链接

        Returns:
            文档内容（包含 texts, images, files）
        """
        # 从 URL 中提取 nodeId（dentryUuid）
        # 格式: https://alidocs.dingtalk.com/i/nodes/{dentryUuid}?utm_scene=...
        node_id = url
        if "/nodes/" in url:
            node_id = url.split("/nodes/")[-1].split("?")[0]

        try:
            # 先尝试使用 get_document_content 工具（适用于 .adoc 文档）
            result = self.call_tool("get_document_content", {"nodeId": node_id})
            if result.get("isError"):
                # 如果失败，可能是因为文档是 Excel 等其他格式
                # 返回错误信息，供调用方处理
                return result
            return result
        except Exception as e:
            # 返回错误信息
            return {
                "content": [
                    {"type": "text", "text": redact_text(str(e))}
                ],
                "isError": True,
                "error": redact_text(str(e)),
            }

    def download_document_file(self, node_id: str) -> bytes:
        """
        下载钉钉文档（适用于 Excel 等二进制文件）

        Args:
            node_id: 文档节点 ID

        Returns:
            文件内容（字节）
        """
        result = self.call_tool("download_file", {"nodeId": node_id})
        return result


def create_dingtalk_service(mcp_url: str) -> DingTalkMCPService:
    """工厂函数：创建钉钉 MCP 服务实例"""
    return DingTalkMCPService(mcp_url)
