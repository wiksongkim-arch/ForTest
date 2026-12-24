"""验证钉钉网关业务失败不再被吞成空列表或空模板（离线内存响应）。"""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from services.dingtalk_mcp import DingTalkMCPError, DingTalkMCPService
from services.dingtalk_output import DingTalkOutputError, DingTalkOutputWriter
from services.dingtalk_spreadsheet import DingTalkSpreadSheetMCPService
from utils.template_loader import TemplateLoader

# 非网关地址不会触发工具自省探测，便于直接替换 call_tool 做纯离线验证。
SERVICE_URL = "https://mcp.example.test/sheets"


def gateway_failure(**overrides):
    """构造与线上网关一致的业务失败响应。"""

    payload = {
        "success": False,
        "sheets": [],
        "isError": False,
        "errorCode": "invalidRequest.inputArgs.invalid",
        "errorMsg": "指定的节点不存在或无权访问",
    }
    payload.update(overrides)
    return {"structuredContent": payload}


def spreadsheet_service(*replies):
    service = DingTalkSpreadSheetMCPService(SERVICE_URL)
    service.call_tool = Mock(side_effect=replies)
    return service


def output_writer(document, sheets, tmp_path):
    return DingTalkOutputWriter(
        document_service=document,
        spreadsheet_service=sheets,
        document_template_url="https://alidocs.dingtalk.com/i/nodes/template-node",
        output_folder_url="https://alidocs.dingtalk.com/i/nodes/folder-node",
        poll_interval_seconds=0,
        poll_timeout_seconds=0.05,
        lock_dir=tmp_path / "locks",
    )


def confirmed_copy_document():
    document = Mock()
    document.list_nodes.side_effect = (
        [],
        [{"nodeId": "new-node", "extension": "axls"}],
    )
    document.copy_document.return_value = {"nodeId": "new-node"}
    return document


@pytest.mark.parametrize("status_field", [{"success": False}, {"ok": False}])
def test_get_all_sheets_raises_redacted_gateway_error(status_field):
    failure = gateway_failure(
        **status_field,
        errorMsg="节点不存在 api_key=hidden-secret https://example.test/private?key=url-secret",
    )
    service = spreadsheet_service(failure)

    with pytest.raises(DingTalkMCPError) as raised:
        service.get_all_sheets("missing-node")

    message = str(raised.value)
    assert "get_all_sheets" in message
    assert "invalidRequest.inputArgs.invalid" in message
    assert "hidden-secret" not in message
    assert "url-secret" not in message
    assert "/private" not in message


def test_get_all_sheets_accepts_explicit_empty_and_legacy_formats():
    explicit_empty = spreadsheet_service(
        {"structuredContent": {"success": True, "sheets": []}},
    )
    assert explicit_empty.get_all_sheets("node") == []

    items_empty = spreadsheet_service(
        {"structuredContent": {"success": True, "items": []}},
    )
    assert items_empty.get_all_sheets("node") == []

    # 旧版网关不返回 success 字段，但包含 sheets 列表时保持可读。
    legacy = spreadsheet_service(
        {"structuredContent": {"sheets": [{"sheetId": "legacy", "name": "旧版"}]}},
    )
    sheets = legacy.get_all_sheets("node")
    assert sheets == [{"sheetId": "legacy", "name": "旧版"}]
    # 兼容旧调用方仍可通过 .get("structuredContent") 获取列表视图。
    assert sheets.get("structuredContent") == {
        "sheets": [{"sheetId": "legacy", "name": "旧版"}]
    }

    new_style = spreadsheet_service(
        {"structuredContent": {"items": [{"id": "new-sheet", "name": "新版"}]}},
    )
    assert new_style.get_all_sheets("node") == [
        {"id": "new-sheet", "name": "新版", "sheetId": "new-sheet"}
    ]


@pytest.mark.parametrize(
    "payload",
    [
        {"success": True},
        {"success": True, "sheets": None},
        {"success": True, "sheets": "bad"},
        {"success": True, "sheets": [{"id": "ok"}, "bad"]},
        {},
    ],
)
def test_get_all_sheets_rejects_missing_or_invalid_list(payload):
    service = spreadsheet_service({"structuredContent": payload})

    with pytest.raises(DingTalkMCPError):
        service.get_all_sheets("node")


@pytest.mark.parametrize(
    "result",
    [
        {"isError": True, "structuredContent": {"sheets": []}},
        {
            "isError": True,
            "content": [{"type": "text", "text": '{"success": true, "sheets": []}'}],
        },
    ],
)
def test_is_error_envelope_keeps_raising(result):
    service = spreadsheet_service(result)

    with pytest.raises(DingTalkMCPError):
        service.get_all_sheets("node")


def test_require_success_surfaces_gateway_error_code_without_secrets():
    document = DingTalkMCPService("https://mcp.example.test/doc")
    document.call_tool = Mock(
        return_value={
            "structuredContent": {
                "success": False,
                "errorCode": "permission.denied",
                "errorMsg": "token=hidden-secret 无权操作",
            }
        }
    )

    with pytest.raises(DingTalkMCPError) as raised:
        document.rename_document("node", "新名称")

    assert "permission.denied" in str(raised.value)
    assert "hidden-secret" not in str(raised.value)


def test_document_content_and_template_loader_propagate_business_failure(tmp_path):
    service = DingTalkSpreadSheetMCPService(SERVICE_URL)
    service.call_tool = Mock(return_value=gateway_failure())
    template_url = "https://alidocs.dingtalk.com/i/nodes/missing-node"

    with pytest.raises(DingTalkMCPError) as raised:
        service.get_document_content(template_url)
    assert "invalidRequest.inputArgs.invalid" in str(raised.value)

    cache_path = tmp_path / "template.json"
    loader = TemplateLoader(
        template_url,
        service,
        cache_path=str(cache_path),
    )
    with pytest.raises(DingTalkMCPError) as load_error:
        loader.load_template(force_refresh=True)
    assert "invalidRequest.inputArgs.invalid" in str(load_error.value)
    assert not cache_path.exists()


def test_document_content_surfaces_range_read_failure():
    service = spreadsheet_service(
        {"structuredContent": {"success": True, "sheets": [{"id": "s1", "name": "模板"}]}},
        {"structuredContent": {"success": True, "title": "模板"}},
        gateway_failure(sheets=None, errorCode="sheet.readDenied", errorMsg="无权读取范围"),
    )

    with pytest.raises(DingTalkMCPError) as raised:
        service.get_document_content("https://alidocs.dingtalk.com/i/nodes/node-1")

    assert "sheet.readDenied" in str(raised.value)


def test_output_writer_surfaces_sheet_business_failure(tmp_path):
    sheets = Mock()
    sheets.get_all_sheets.side_effect = DingTalkMCPError(
        "get_all_sheets 执行失败：invalidRequest.inputArgs.invalid：指定的节点不存在或无权访问"
    )
    writer = output_writer(confirmed_copy_document(), sheets, tmp_path)

    with pytest.raises(DingTalkOutputError) as raised:
        writer.write("需求", [], tmp_path / "out")

    message = str(raised.value)
    assert "invalidRequest.inputArgs.invalid" in message
    assert "未找到可写工作表" not in message
    assert raised.value.node_id == "new-node"
    sheets.set_range_from_csv.assert_not_called()


def test_output_writer_reports_empty_sheet_list_only_after_success(tmp_path):
    document = confirmed_copy_document()
    sheets = Mock()
    sheets.get_all_sheets.return_value = []
    writer = output_writer(document, sheets, tmp_path)

    with pytest.raises(DingTalkOutputError, match="未找到可写工作表"):
        writer.write("需求", [], tmp_path / "out")

    document.rename_document.assert_called_once()
    sheets.set_range_from_csv.assert_not_called()


def test_recover_existing_surfaces_sheet_business_failure(tmp_path):
    sheets = Mock()
    sheets.get_all_sheets.side_effect = DingTalkMCPError(
        "get_all_sheets 执行失败：sheet.readDenied：无权读取"
    )
    writer = DingTalkOutputWriter(Mock(), sheets, "template", "folder")

    with pytest.raises(DingTalkOutputError) as raised:
        writer.recover_existing("existing-node", 1, tmp_path / "out")

    assert "sheet.readDenied" in str(raised.value)
    assert raised.value.node_id == "existing-node"


def test_recover_existing_reports_empty_sheet_list(tmp_path):
    sheets = Mock()
    sheets.get_all_sheets.return_value = []
    writer = DingTalkOutputWriter(Mock(), sheets, "template", "folder")

    with pytest.raises(DingTalkOutputError, match="未找到可读工作表"):
        writer.recover_existing("existing-node", 1, tmp_path / "out")
