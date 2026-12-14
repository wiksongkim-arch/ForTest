"""用例 MCP 引导、粘贴、只读检测和三语界面回归。"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtWidgets import QApplication, QLineEdit
from PySide6.QtCore import QDeadlineTimer

from services.dingtalk_config import MCP_MARKET
from windows_native.i18n import current_language, set_language, translate_widget_tree
from windows_native.ui import document_page
from windows_native.ui.document_page import DocumentSettingsPanel


@pytest.fixture
def panel():
    app = QApplication.instance() or QApplication([])
    previous = current_language()
    set_language("zh_CN")
    page = DocumentSettingsPanel(Mock(), Mock())
    page._apply_view({})
    try:
        yield page
    finally:
        page.close()
        page.deleteLater()
        app.processEvents()
        set_language(previous)


def _market_json():
    base = "https://mcp-gw.dingtalk.com/server/"
    return json.dumps({"mcpServers": {
        "dingtalk-docs": {"type": "http", "url": base + "docs?" + "key=" + "example"},
        "dingtalk-sheets": {"type": "streamable-http", "url": base + "sheets?" + "key=" + "demo"},
    }}, indent=2)


def test_market_button_never_opens_private_endpoint(panel, monkeypatch):
    opener = Mock(return_value=True)
    monkeypatch.setattr(document_page, "open_remote_target", opener)
    panel.document_mcp.setText(_market_json())
    panel.market_button.click()
    opener.assert_called_once_with(MCP_MARKET)
    assert "aihub.dingtalk.com" in MCP_MARKET
    assert panel.document_mcp.echoMode() == panel.spreadsheet_mcp.echoMode() == QLineEdit.Password
    assert "docs?" in panel._values()["document_mcp_url"]
    assert "sheets?" in panel._values()["spreadsheet_mcp_url"]
    assert "两项" in panel.mcp_status.text()
    panel._apply_view({"document_mcp": {"configured": True, "masked_value": "private"}})
    assert not panel.document_mcp.text()
    assert not panel.spreadsheet_mcp.text()
    assert panel.document_status.text() == "已保存"


def test_conflicting_draft_or_malformed_config_does_not_trigger_save_or_test(panel):
    panel.spreadsheet_mcp.setText("https://gateway.example.test/original")
    panel.document_mcp.setText(_market_json())
    assert "另一栏" in panel.mcp_status.text()
    panel.save()
    assert panel.spreadsheet_mcp.text().endswith("/original")
    panel.document_mcp.setText('{"malformed": "private"')
    panel.check_mcp_button.click()
    panel.test_button.click()
    panel.save_button.click()
    panel.host.run_async.assert_not_called()
    assert "private" not in panel.mcp_status.text()


def test_read_only_check_drops_stale_response_and_does_not_save(panel):
    panel.document_mcp.setText(_market_json())
    panel.check_mcp_button.click()
    async_call = panel.host.run_async.call_args
    assert not panel.check_mcp_button.isEnabled()
    panel.service.check_document_mcp.return_value = {"document": "ok", "spreadsheet": "mismatch"}
    result = async_call.args[0]()
    panel.service.save_document.assert_not_called()
    panel.service.test_document.assert_not_called()
    panel.document_mcp.clear()
    async_call.kwargs["success"](result)
    async_call.kwargs["finished"]()
    assert panel.check_mcp_button.isEnabled()
    assert panel.document_status.text() == "尚未配置"
    panel.check_mcp_button.click()
    panel.host.run_async.call_args.kwargs["success"](result)
    assert panel.document_status.text() == "已连接"
    assert "缺少" in panel.spreadsheet_status.text()


def test_native_check_only_lists_selected_tools_and_redacts_errors():
    from windows_native.native_service import NativeService

    docs, sheets = Mock(), Mock()
    docs.list_tools.return_value = [{"name": "get_document_content"}]
    sheets.list_tools.side_effect = RuntimeError("private")
    host = SimpleNamespace(
        dependencies=SimpleNamespace(document_factory=Mock(return_value=docs),
                                     spreadsheet_factory=Mock(return_value=sheets)),
        settings=Mock(),
    )
    host.settings.get_secret.return_value = ("saved", "example")
    settings = {"document_mcp_url": "draft"}
    assert NativeService.check_document_mcp(host, settings) == {"document": "ok", "spreadsheet": "error"}
    host.dependencies.document_factory.assert_called_once_with("draft")
    host.dependencies.spreadsheet_factory.assert_called_once_with("saved")
    assert [call[0] for call in docs.mock_calls] == ["list_tools"]
    settings["clear_spreadsheet_mcp_url"] = True
    assert NativeService.check_document_mcp(host, settings)["spreadsheet"] == "missing"
    sheets.list_tools.assert_called_once()


def test_in_place_translation_keeps_drafts_and_links_inside_narrow_panel(panel):
    panel.document_mcp.setText(_market_json())
    panel.resize(480, 1200)
    panel.show()
    for code, label in (
        ("en_US", "Check MCP (read-only)"),
        ("zh_TW", "檢測 MCP（唯讀）"),
        ("zh_CN", "检测 MCP（只读）"),
    ):
        set_language(code)
        translate_widget_tree(panel)
        # 翻译会先改变按钮宽度，随后触发父容器重新排版，等待 Qt 完成两层布局。
        buttons = (panel.market_button, panel.check_mcp_button, panel.view_content_template,
                   panel.restore_content_template, panel.test_button, panel.save_button)
        deadline = QDeadlineTimer(2000)
        while not deadline.hasExpired():
            QApplication.processEvents()
            if all(
                button.parent().rect().contains(button.geometry())
                and button.width() >= button.minimumSizeHint().width() for button in buttons
            ):
                break
        assert panel.check_mcp_button.text() == label
        assert panel.width() == 480
        for left, right in (
            (panel.market_button, panel.check_mcp_button),
            (panel.view_content_template, panel.restore_content_template),
            (panel.test_button, panel.save_button),
        ):
            assert not left.geometry().intersects(right.geometry())
            for button in (left, right):
                assert button.parent().rect().contains(button.geometry())
                assert button.width() >= button.minimumSizeHint().width()
        assert "docs?" in panel.document_mcp.text()
