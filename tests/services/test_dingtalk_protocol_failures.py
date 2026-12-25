"""钉钉混合节点协议失败与输出错误透出的离线回归测试。

复现 20261224182929 的根因链路：网关探测命中接受新协议的节点后，
后续工具调用落到拒绝该协议的节点返回 HTTP 400 / JSON-RPC -32600；
旧版本只记录「钉钉输出失败（DingTalkMCPError）」，无法定位真实原因。
"""

from __future__ import annotations

from unittest.mock import Mock, patch

import pytest
import requests

from services.dingtalk_mcp import DingTalkMCPError, DingTalkMCPService
from services.dingtalk_output import DingTalkOutputError, DingTalkOutputWriter
from services.dingtalk_transport import DingTalkMCPTransport


def gateway_endpoint() -> str:
    return "https://mcp-gw.dingtalk.com/server/demo?key=example"


def response(body=None, *, status=200):
    result = Mock(status_code=status, headers={})
    result.json.return_value = body
    if status >= 400:
        # 真实 requests 响应会在 raise_for_status 中携带信息；旧实现只会显示 HTTPError。
        result.raise_for_status.side_effect = requests.HTTPError("private details")
    return result


def tool_list_result(request_id: int, *names: str):
    return response(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "tools": [
                    {"name": name, "inputSchema": {"properties": {"nodeId": {}}}}
                    for name in names
                ]
            },
        }
    )


def test_mixed_node_http_400_surfaces_gateway_error_and_never_sends_unsupported_protocol():
    protocol_error = response(
        {
            "jsonrpc": "2.0",
            "id": "server-error",
            "error": {
                "code": -32600,
                "message": (
                    "Bad Request: Unsupported protocol version: 2026-07-28. "
                    "Supported versions: 2024-11-05, 2025-03-26, 2025-06-18, 2025-11-25"
                ),
            },
        },
        status=400,
    )
    # 第一次探测落在接受协议的节点，随后工具调用落到拒绝协议的节点。
    replies = [tool_list_result(1, "get_document_info"), protocol_error]
    with patch("requests.post", side_effect=replies) as post:
        with pytest.raises(DingTalkMCPError) as raised:
            DingTalkMCPService(gateway_endpoint()).get_document_info("doc-node")

    message = str(raised.value)
    assert "HTTP 400" in message
    assert "-32600" in message
    assert "Unsupported protocol version" in message
    assert "private details" not in message
    assert "key=example" not in message
    # 失败后不重放工具调用，避免重复写入或复制。
    assert post.call_count == 2
    for call in post.call_args_list:
        assert call.kwargs["headers"]["MCP-Protocol-Version"] == "2025-11-25"
        assert (
            call.kwargs["json"]["params"]["_meta"][
                "io.modelcontextprotocol/protocolVersion"
            ]
            == "2025-11-25"
        )
    assert post.call_args_list[-1].kwargs["headers"]["Mcp-Name"] == "get_document_info"


def test_http_error_code_and_message_are_redacted_and_bounded():
    secret_message = (
        "Bad Request api_key=hidden-secret "
        "https://example.test/private?key=url-secret " + "x" * 1000
    )
    reply = response(
        {"error": {"code": "invalidRequest.inputArgs.invalid", "message": secret_message}},
        status=400,
    )
    with patch("requests.post", return_value=reply):
        with pytest.raises(DingTalkMCPError) as raised:
            DingTalkMCPService("https://mcp.example.test/doc").get_document_info("node")

    message = str(raised.value)
    assert "HTTP 400" in message
    assert "invalidRequest.inputArgs.invalid" in message
    assert "hidden-secret" not in message
    assert "url-secret" not in message
    assert "/private" not in message
    # 只保留截断后的错误码与说明，避免回显整段响应。
    assert len(message) < 500


def test_http_error_supports_flat_error_code_and_message_fields():
    reply = response(
        {
            "success": False,
            "errorCode": "permission.denied",
            "errorMsg": "无权操作 token=hidden-secret",
        },
        status=403,
    )
    with patch("requests.post", return_value=reply):
        with pytest.raises(DingTalkMCPError) as raised:
            DingTalkMCPService("https://mcp.example.test/doc").get_document_info("node")

    message = str(raised.value)
    assert "HTTP 403" in message
    assert "permission.denied" in message
    assert "无权操作" in message
    assert "hidden-secret" not in message


def test_jsonrpc_error_body_on_success_status_surfaces_code_without_secrets():
    reply = response(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {
                "code": -32602,
                "message": "Invalid params token=hidden-secret https://example.test/private?key=url-secret",
            },
        }
    )
    with patch("requests.post", return_value=reply):
        with pytest.raises(DingTalkMCPError) as raised:
            DingTalkMCPService("https://mcp.example.test/doc").get_document_info("node")

    message = str(raised.value)
    assert "-32602" in message
    assert "Invalid params" in message
    assert "hidden-secret" not in message
    assert "url-secret" not in message
    assert "/private" not in message


def test_output_writer_exposes_transport_failure_detail_instead_of_exception_type_only(tmp_path):
    reply = response(
        {
            "jsonrpc": "2.0",
            "id": "server-error",
            "error": {
                "code": -32600,
                "message": "Bad Request: Unsupported protocol version: 2026-07-28.",
            },
        },
        status=400,
    )
    document = DingTalkMCPService("https://mcp.example.test/doc")
    writer = DingTalkOutputWriter(
        document_service=document,
        spreadsheet_service=Mock(),
        document_template_url="https://alidocs.dingtalk.com/i/nodes/template-node",
        output_folder_url="https://alidocs.dingtalk.com/i/nodes/folder-node",
        poll_interval_seconds=0,
        poll_timeout_seconds=0.05,
        lock_dir=tmp_path / "locks",
    )
    with patch("requests.post", return_value=reply):
        with pytest.raises(DingTalkOutputError) as raised:
            writer.write("需求", [], tmp_path / "out")

    message = str(raised.value)
    assert message.startswith("钉钉输出失败：")
    assert "HTTP 400" in message
    assert "-32600" in message
    assert "Unsupported protocol version" in message
    assert "private details" not in message
    assert raised.value.node_id is None


def test_transport_rejects_invalid_tools_payload_without_hiding_shape_error():
    # 保留已有严格形状校验：异常响应不能让目录误判为复制成功。
    reply = response({"jsonrpc": "2.0", "id": 1, "result": {"tools": "bad"}})
    with patch("requests.post", return_value=reply):
        with pytest.raises(DingTalkMCPError, match="响应格式无效"):
            DingTalkMCPTransport(gateway_endpoint()).list_tools()
