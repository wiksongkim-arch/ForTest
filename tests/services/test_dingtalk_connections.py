"""仅使用内存响应验证钉钉连接，禁止将实际密钥或文档放入测试数据。"""

from __future__ import annotations

import json
from unittest.mock import Mock, patch

import pytest
import requests

from services.dingtalk_config import MCPURLValidationError, checked_endpoint, parse_mcp_config
from services.dingtalk_mcp import DingTalkMCPError, DingTalkMCPService
from services.dingtalk_output import DingTalkOutputError, DingTalkOutputWriter
from services.dingtalk_spreadsheet import DingTalkSpreadSheetMCPService


def endpoint(kind="server"):
    return f"https://mcp-gw.dingtalk.com/{kind}/demo?" + "key=" + "example"


def response(body=None, *, status=200, events=None, session=None):
    result = Mock(status_code=status, headers={})
    result.json.return_value = body
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError("private details")
    if events is not None:
        result.headers["Content-Type"] = "text/event-stream; charset=utf-8"
        result.iter_lines.return_value = iter(events)
    if session:
        result.headers["MCP-Session-Id"] = session
    return result


def result(request_id, **payload):
    return response({"jsonrpc": "2.0", "id": request_id, "result": payload})


def tool(name, *fields):
    return {"name": name, "inputSchema": {"properties": dict.fromkeys(fields, {})}}


def test_market_url_and_individual_or_combined_json_configs():
    docs = {"type": "streamable-http", "url": endpoint()}
    sheets = {"type": "http", "url": endpoint("mserver")}
    assert checked_endpoint(docs["url"]) == endpoint()
    assert checked_endpoint("https://gateway.example.test/path") == "https://gateway.example.test/path"
    for name in ("钉钉文档", "dingtalk-docs", "钉钉文档 MCP"):
        raw = json.dumps({"mcpServers": {name: docs, "钉钉表格": sheets}}, indent=4)
        assert parse_mcp_config(raw, "document") == {
            "document": docs["url"], "spreadsheet": sheets["url"],
        }
    assert parse_mcp_config(json.dumps(sheets), "spreadsheet") == {"spreadsheet": sheets["url"]}


@pytest.mark.parametrize("entry", [
    {"url": "http://gateway.example.test/unsafe"},
    {"url": "https://mcp-gw.dingtalk.com/server/id"},
    {"url": "https://gateway.example.test/path"},
    {"url": endpoint(), "type": "stdio", "command": "example"},
    {"url": endpoint(), "headers": {"Authorization": "private header"}},
    {"url": endpoint() + "#fragment"},
])
def test_unsafe_json_rejected_without_echoing_private_values(entry):
    config = json.dumps({"mcpServers": {"dingtalk-docs": entry}})
    with pytest.raises(MCPURLValidationError) as error:
        parse_mcp_config(config, "document")
    assert entry["url"] not in str(error.value)
    assert "private" not in str(error.value)


def test_mismatched_duplicate_or_non_spreadsheet_services_are_not_imported():
    item = json.dumps({"url": endpoint()})
    for raw in (
        '{"钉钉 AI 表格":' + item + '}',
        '{"dingtalk-docs":' + item + '}',
        '{"钉钉表格":' + item + ',"钉钉表格":' + item + '}',
        '{"钉钉表格":' + item + ',"dingtalk-sheets":' + item + '}',
        '{"dingtalk-sheets":',
    ):
        with pytest.raises(MCPURLValidationError):
            parse_mcp_config(raw, "spreadsheet")


def test_modern_tool_discovery_handles_pagination_and_sse_without_waiting_for_eof():
    events = [
        b": keep-alive", b"", b"data:", b"",
        b'data: {"method":"notifications/progress"}', b"",
        b'data: {"id":99,"result":{"name":"wrong"}}', b"",
        b'data: {"id":3,', b'data: "result":{"structuredContent":{"name":"ok"}}}', b"",
        b"data: invalid", b"",
    ]
    replies = [
        result(1, tools=[], nextCursor="next"), result(2, tools=[tool("get_document_info")]),
        response(events=events),
    ]
    with patch("requests.post", side_effect=replies) as post:
        assert DingTalkMCPService(endpoint()).get_document_info("doc") == {"name": "ok"}
    assert post.call_count == 3
    assert post.call_args_list[1].kwargs["json"]["params"]["cursor"] == "next"
    kwargs = post.call_args.kwargs
    assert kwargs["verify"] and not kwargs["allow_redirects"] and kwargs["stream"]
    assert kwargs["headers"]["Mcp-Name"] == "get_document_info"
    assert kwargs["headers"]["Mcp-Method"] == "tools/call"
    assert "text/event-stream" in kwargs["headers"]["Accept"]
    assert kwargs["headers"]["MCP-Protocol-Version"] == (
        kwargs["json"]["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"]
    )
    assert kwargs["headers"]["MCP-Protocol-Version"] == "2025-11-25"
    assert all(reply.close.called for reply in replies)


def test_gateway_requests_use_common_supported_protocol_version():
    """网关混合节点只共同支持 2025-11-25，探测与工具调用不得发送不受支持的版本。"""

    replies = [
        result(1, tools=[tool("get_document_info")]),
        result(2, structuredContent={"name": "ok"}),
    ]
    with patch("requests.post", side_effect=replies) as post:
        assert DingTalkMCPService(endpoint()).get_document_info("doc") == {"name": "ok"}
    assert post.call_count == 2
    for call in post.call_args_list:
        assert call.kwargs["headers"]["MCP-Protocol-Version"] == "2025-11-25"
        assert (
            call.kwargs["json"]["params"]["_meta"][
                "io.modelcontextprotocol/protocolVersion"
            ]
            == "2025-11-25"
        )


def test_handshake_gateway_preserves_negotiated_version_and_session():
    replies = [
        response({"error": {"code": -32600}}, status=400),
        response({"id": 2, "result": {"protocolVersion": "2025-03-26"}}, session="test-session"),
        response(status=202),
        result(3, tools=[tool("get_document_info")]),
        result(4, content=[{"type": "text", "text": '{"name":"ok"}'}]),
    ]
    with patch("requests.post", side_effect=replies) as post:
        assert DingTalkMCPService(endpoint()).get_document_info("example") == {"name": "ok"}
    calls = [call.kwargs for call in post.call_args_list]
    assert [c["json"]["method"] for c in calls] == [
        "tools/list", "initialize", "notifications/initialized", "tools/list", "tools/call",
    ]
    assert "id" not in calls[2]["json"]
    assert all(call["headers"]["MCP-Session-Id"] == "test-session" for call in calls[2:])
    assert calls[-1]["headers"]["MCP-Protocol-Version"] == "2025-03-26"
    assert "_meta" not in calls[-1]["json"]["params"]


def test_no_replay_or_secret_in_diagnostic_after_ambiguous_write_failure():
    replies = [result(1, tools=[tool("create_file")]), requests.Timeout(endpoint())]
    with patch("requests.post", side_effect=replies) as post:
        with pytest.raises(DingTalkMCPError) as error:
            DingTalkMCPService(endpoint()).create_file("name", "axls", "folder")
    assert post.call_count == 2
    assert "example" not in str(error.value)


def test_schema_adapts_new_sheet_id_range_and_csv_defaults_without_changing_legacy():
    replies = [
        result(1, tools=[
            tool("get_range", "range"), tool("get_range_as_csv", "annotateRowNumbers"),
            tool("set_range_from_csv", "autoConvert"),
        ]),
        result(2, structuredContent={"sheets": [{"id": "sheet", "name": "Example"}]}),
        result(3, structuredContent={}),
        result(4, structuredContent={"displayValues": [["case", 0, False]]}),
        result(5, structuredContent={"success": True}),
        result(6, structuredContent={"csv": "001"}),
    ]
    sheets = DingTalkSpreadSheetMCPService(endpoint("mserver"))
    with patch("requests.post", side_effect=replies) as post:
        template = sheets.get_document_content("node")
        sheets.set_range_from_csv("node", "sheet", "A1", "001", True)
        assert sheets.get_range_as_csv("node", "sheet", "A1") == "001"
    assert template["texts"][-1] == "case | 0 | False"
    args = [call.kwargs["json"]["params"]["arguments"] for call in post.call_args_list[1:]]
    assert args[2] == {"nodeId": "node", "sheetId": "sheet", "range": "A1:K100"}
    assert args[3]["autoConvert"] is False
    assert args[4]["annotateRowNumbers"] is False


def _copy_writer(tmp_path, replies):
    """通过真实封装器解析分页，只模拟最外层网络调用。"""
    docs = DingTalkMCPService("https://gateway.example.test/doc")
    docs.call_tool = Mock(side_effect=replies)
    docs.rename_document = Mock()
    sheets = Mock()
    writer = DingTalkOutputWriter(
        docs, sheets, "template", "folder", lock_dir=tmp_path,
        poll_interval_seconds=0, poll_timeout_seconds=0.1,
    )
    return writer, docs, sheets


@pytest.mark.parametrize("bad_page", [
    {"nodes": [{"nodeId": "old"}]},
    {"items": [], "nextPageToken": "again"},
    {"nodes": [], "hasMore": True},
    {"items": [], "totalCount": 5},
    {"nodes": [{"name": "missing-id"}]},
    {"success": False, "nodes": []},
    {},
])
def test_incomplete_directory_stops_before_copy(tmp_path, bad_page):
    writer, docs, sheets = _copy_writer(tmp_path, [
        {"nodes": [{"nodeId": "old"}], "nextPageToken": "again"}, bad_page,
    ])
    with pytest.raises(DingTalkOutputError):
        writer.write("example", [], tmp_path)
    assert [call.args[0] for call in docs.call_tool.call_args_list] == ["list_nodes", "list_nodes"]
    assert docs.call_tool.call_args.args[1] == {"folderId": "folder", "pageToken": "again"}
    docs.rename_document.assert_not_called()
    assert not sheets.mock_calls


def test_reordered_second_page_is_not_an_async_copy(tmp_path):
    first = {"nodeId": "first", "type": "folder"}
    existing = {"nodeId": "old", "extension": "axls", "name": "template"}
    writer, docs, sheets = _copy_writer(tmp_path, [
        {"nodes": [first], "nextPageToken": "page2"},
        {"nodes": [existing]},
        {"success": True},
        {"nodes": [existing], "nextPageToken": "changed"},
        {"nodes": [first]},
        {"nodes": [first, existing, {"nodeId": "unrelated", "type": "axls", "name": "other"}]},
        {"name": "template"},
    ])
    with pytest.raises(DingTalkOutputError, match="副本名称"):
        writer.write("example", [], tmp_path)
    docs.rename_document.assert_not_called()
    assert not sheets.mock_calls


def test_old_node_on_later_page_rejected_even_if_copy_claims_its_id(tmp_path):
    writer, docs, sheets = _copy_writer(tmp_path, [
        {"items": [{"nodeId": "first"}], "nextPageToken": "next"},
        {"items": [{"dentryUuid": "existing", "extension": "axls"}]},
        {"newNodeId": "existing"},
    ])
    with pytest.raises(DingTalkOutputError, match="已存在"):
        writer.write("example", [], tmp_path)
    docs.rename_document.assert_not_called()
    assert not sheets.mock_calls


def test_async_copy_can_be_confirmed_after_reordering(tmp_path):
    old = {"nodeId": "old", "type": "axls"}
    copied = {"nodeId": "copy", "type": "axls", "name": "template"}
    writer, docs, _ = _copy_writer(tmp_path, [
        {"nodes": [copied], "nextPageToken": "page2"},
        {"nodes": [old]},
        {"name": "template"},
    ])
    assert writer._poll_for_copy("folder", {"old"}) == "copy"
    assert docs.call_tool.call_args.args == ("get_document_info", {"nodeId": "template"})


@pytest.mark.parametrize("reply, candidate", [
    ({"success": False}, {"nodeId": "copy"}),
    ({"nodeId": "template"}, {"nodeId": "template"}),
    ({"nodeId": "copy"}, {"nodeId": "copy", "sourceNodeId": "other"}),
    ({"nodeId": "copy"}, {"nodeId": "copy", "linkSourceInfo": {"nodeId": "existing"}}),
    ({}, {"nodeId": "copy", "parentId": "another-folder"}),
])
def test_copy_provenance_conflicts_never_rename_or_clear(tmp_path, reply, candidate):
    writer, docs, sheets = _copy_writer(tmp_path, [
        {"nodes": []}, reply, {"nodes": [{**candidate, "extension": "axls"}]},
    ])
    with pytest.raises(DingTalkOutputError):
        writer.write("example", [], tmp_path)
    docs.rename_document.assert_not_called()
    assert not sheets.mock_calls
