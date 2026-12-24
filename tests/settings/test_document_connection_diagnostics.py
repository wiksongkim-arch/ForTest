"""验证文档配置连接测试在网关业务失败与真实空表时的诊断提示。"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import Mock

from backend.api.settings_routes import (
    DocumentConnectionTest,
    ProbePollPolicy,
    RuntimeDependencies,
    run_document_connection_test,
)
from backend.settings.defaults import default_settings
from backend.settings.models import DocumentSettings, ResolvedSecrets, SettingsSnapshot
from services.dingtalk_spreadsheet import DingTalkSpreadSheetMCPService

CONTENT_URL = "https://alidocs.dingtalk.com/i/nodes/content-node"
TEMPLATE_URL = "https://alidocs.dingtalk.com/i/nodes/template-node"
FOLDER_URL = "https://alidocs.dingtalk.com/i/nodes/folder-node"


class _DocumentService:
    """只返回节点元数据的最小文档服务替身。"""

    def get_document_info(self, _node_id: str) -> dict:
        return {"nodeType": "axls", "extension": "axls"}


def _payload() -> DocumentConnectionTest:
    return DocumentConnectionTest(
        content_template_url=CONTENT_URL,
        document_template_url=TEMPLATE_URL,
        output_folder_url=FOLDER_URL,
    )


def _dependencies(sheets) -> RuntimeDependencies:
    settings = default_settings().model_copy(
        update={
            "document": DocumentSettings(
                content_template_url=CONTENT_URL,
                document_template_url=TEMPLATE_URL,
                output_folder_url=FOLDER_URL,
            )
        }
    )
    snapshot = SettingsSnapshot(
        settings=settings,
        secrets=ResolvedSecrets(
            document_mcp_url="https://mcp-gw.dingtalk.com/server/demo?key=example",
            spreadsheet_mcp_url="https://mcp-gw.dingtalk.com/mserver/demo?key=example",
        ),
    )
    return RuntimeDependencies(
        service=SimpleNamespace(snapshot=lambda: snapshot),
        registry=Mock(),
        document_factory=Mock(return_value=_DocumentService()),
        spreadsheet_factory=Mock(return_value=sheets),
    )


def _spreadsheet_service(*replies) -> DingTalkSpreadSheetMCPService:
    # 非网关地址不会触发工具自省探测，直接替换 call_tool 模拟网关响应。
    service = DingTalkSpreadSheetMCPService("https://mcp.example.test/sheets")
    service.call_tool = Mock(side_effect=replies)
    return service


def _diagnostic_checks(sheets) -> dict:
    poll = ProbePollPolicy(
        visible_timeout=0,
        late_cleanup_timeout=0,
        deletion_timeout=0,
        interval=0,
    )
    result = run_document_connection_test(_dependencies(sheets), _payload(), poll)
    assert result["ok"] is False
    return {item["name"]: item for item in result["checks"]}, result


def test_connection_diagnostic_surfaces_gateway_error_code_and_redacts():
    sheets = _spreadsheet_service(
        {
            "structuredContent": {
                "success": False,
                "sheets": [],
                "isError": False,
                "errorCode": "invalidRequest.inputArgs.invalid",
                "errorMsg": "指定的节点不存在或无权访问 api_key=diag-secret",
            }
        }
    )

    checks, result = _diagnostic_checks(sheets)

    assert checks["content_template"]["ok"] is True
    assert checks["output_template"]["ok"] is True
    assert checks["diagnostic"]["ok"] is False
    detail = checks["diagnostic"]["detail"]
    assert "invalidRequest.inputArgs.invalid" in detail
    assert "没有工作表" not in detail
    assert "diag-secret" not in json.dumps(result, ensure_ascii=False)
    assert "template_sheets" not in checks


def test_connection_diagnostic_reports_empty_content_template_only_on_success():
    sheets = _spreadsheet_service(
        {"structuredContent": {"success": True, "sheets": []}}
    )

    checks, _ = _diagnostic_checks(sheets)

    assert checks["diagnostic"]["detail"] == "内容模板没有工作表"


def test_connection_diagnostic_reports_empty_output_template_only_on_success():
    sheets = _spreadsheet_service(
        {
            "structuredContent": {
                "success": True,
                "sheets": [{"id": "s1", "name": "模板"}],
            }
        },
        {"structuredContent": {"success": True, "sheets": []}},
    )

    checks, _ = _diagnostic_checks(sheets)

    assert checks["diagnostic"]["detail"] == "输出模板没有工作表"


def test_connection_diagnostic_distinguishes_missing_sheet_payload():
    sheets = _spreadsheet_service(
        {"structuredContent": {"success": True}}
    )

    checks, _ = _diagnostic_checks(sheets)

    detail = checks["diagnostic"]["detail"]
    assert "未返回工作表列表" in detail
    assert "没有工作表" not in detail
