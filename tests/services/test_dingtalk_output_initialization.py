"""钉钉输出异步初始化窗口的离线回归测试。

复现 20261224182929 的现场：复制模板后立即读取工作表返回
invalidRequest.document.stillInitializing，旧实现单次调用即失败并留下空副本。
本文件验证临时初始化错误的有界重试、永久错误快速失败与真实错误透出。
"""

from __future__ import annotations

import csv
import io
import logging
import time
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests

from backend.ai.types import TEST_CASE_FIELDS
from services.dingtalk_mcp import (
    DingTalkMCPError,
    DingTalkMCPService,
    is_retryable_dingtalk_error,
    require_success_result,
)
from services.dingtalk_output import DingTalkOutputError, DingTalkOutputWriter
from services.dingtalk_spreadsheet import DingTalkSpreadSheetMCPService
from utils.excel_writer import CASE_COLUMNS

STILL_INITIALIZING = "invalidRequest.document.stillInitializing"
STILL_INITIALIZING_MESSAGE = (
    "The workbook is still initializing. Please try again later."
)


def make_case(**overrides):
    case = dict(zip(TEST_CASE_FIELDS, ["value"] * len(TEST_CASE_FIELDS)))
    case.update(overrides)
    return case


def gateway_failure(code: str, message: str = "失败") -> dict:
    return {
        "structuredContent": {
            "success": False,
            "errorCode": code,
            "errorMsg": message,
        }
    }


def transient_error(tool: str = "get_all_sheets") -> DingTalkMCPError:
    return DingTalkMCPError(
        f"{tool} 执行失败：{STILL_INITIALIZING}：{STILL_INITIALIZING_MESSAGE}",
        error_code=STILL_INITIALIZING,
    )


def permanent_error(tool: str = "get_all_sheets") -> DingTalkMCPError:
    return DingTalkMCPError(
        f"{tool} 执行失败：permission.denied：无权操作该文档",
        error_code="permission.denied",
    )


class RecordingSpreadsheet:
    """按调用顺序注入临时/永久失败，并保留重放参数用于幂等性断言。"""

    def __init__(
        self,
        *,
        sheets_errors=(),
        clear_errors=(),
        set_errors=(),
        read_errors=(),
    ):
        self.errors = {
            "get_all_sheets": list(sheets_errors),
            "clear_range": list(clear_errors),
            "set_range_from_csv": list(set_errors),
            "get_range_as_csv": list(read_errors),
        }
        self.calls: list[tuple] = []
        self.deadlines: list[float | None] = []
        self.csv_text = ""

    def set_request_deadline(self, deadline):
        self.deadlines.append(deadline)

    def _maybe_fail(self, tool: str) -> None:
        pending = self.errors[tool]
        if pending:
            error = pending.pop(0)
            if isinstance(error, BaseException):
                raise error

    def get_all_sheets(self, node_id):
        self.calls.append(("sheets", node_id))
        self._maybe_fail("get_all_sheets")
        return [{"sheetId": "sheet-1"}]

    def clear_range(self, node_id, sheet_id, range_address, clear_type):
        self.calls.append(("clear", node_id, sheet_id, range_address, clear_type))
        self._maybe_fail("clear_range")

    def set_range_from_csv(
        self, node_id, sheet_id, start_cell, csv_text, allow_overwrite
    ):
        self.calls.append(
            ("set", node_id, sheet_id, start_cell, allow_overwrite)
        )
        self._maybe_fail("set_range_from_csv")
        self.csv_text = csv_text

    def get_range_as_csv(self, node_id, sheet_id, range_address):
        self.calls.append(("read", node_id, sheet_id, range_address))
        self._maybe_fail("get_range_as_csv")
        return self.csv_text


def build_document(
    rename_errors=(),
    before_list_errors=(),
    poll_list_errors=(),
):
    """构造可注入复制前/复制后目录查询与重命名失败的文档服务替身。"""

    document = Mock()
    rename_failures = list(rename_errors)
    before_failures = list(before_list_errors)
    poll_failures = list(poll_list_errors)
    before_done = False

    def list_nodes(_folder):
        nonlocal before_done
        if not before_done:
            if before_failures:
                failure = before_failures.pop(0)
                if isinstance(failure, BaseException):
                    raise failure
            before_done = True
            return []
        if poll_failures:
            failure = poll_failures.pop(0)
            if isinstance(failure, BaseException):
                raise failure
        return [{"nodeId": "new-node", "extension": "axls"}]

    def rename_document(node_id, name):
        if rename_failures:
            failure = rename_failures.pop(0)
            if isinstance(failure, BaseException):
                raise failure

    document.list_nodes.side_effect = list_nodes
    document.copy_document.return_value = {"nodeId": "new-node"}
    document.rename_document.side_effect = rename_document
    return document


def build_writer(document, sheets, tmp_path, **overrides):
    local = Mock()
    local.write_to_excel.side_effect = lambda path: Path(path).touch()
    values = {
        "document_service": document,
        "spreadsheet_service": sheets,
        "document_template_url": "https://alidocs.dingtalk.com/i/nodes/template-node",
        "output_folder_url": "https://alidocs.dingtalk.com/i/nodes/folder-node",
        "excel_writer_factory": Mock(return_value=local),
        "poll_interval_seconds": 0,
        "poll_timeout_seconds": 1.0,
        "lock_dir": tmp_path / "locks",
    }
    values.update(overrides)
    return DingTalkOutputWriter(**values), local


def test_gateway_failure_retains_redacted_structured_error_code():
    service = DingTalkSpreadSheetMCPService("https://mcp.example.test/sheets")
    service.call_tool = Mock(
        return_value=gateway_failure(
            STILL_INITIALIZING,
            STILL_INITIALIZING_MESSAGE + " token=hidden-secret",
        )
    )

    with pytest.raises(DingTalkMCPError) as raised:
        service.get_all_sheets("node")

    assert raised.value.error_code == STILL_INITIALIZING
    assert is_retryable_dingtalk_error(raised.value) is True
    assert STILL_INITIALIZING in str(raised.value)
    assert "hidden-secret" not in str(raised.value)


@pytest.mark.parametrize(
    "code",
    [
        "invalidRequest.inputArgs.invalid",
        "permission.denied",
        "sheet.readDenied",
        "invalidRequest.file.formatNotSupported",
        "node.notFound",
    ],
)
def test_permanent_business_error_code_is_not_misclassified(code):
    failure = gateway_failure(code, "永久业务错误")
    service = DingTalkSpreadSheetMCPService("https://mcp.example.test/sheets")
    service.call_tool = Mock(return_value=failure)

    with pytest.raises(DingTalkMCPError) as raised:
        service.get_all_sheets("node")

    assert raised.value.error_code == code
    assert is_retryable_dingtalk_error(raised.value) is False


def test_transport_http_flat_error_code_is_preserved_for_retry_classification():
    reply = Mock(status_code=400, headers={})
    reply.json.return_value = {
        "success": False,
        "errorCode": STILL_INITIALIZING,
        "errorMsg": STILL_INITIALIZING_MESSAGE,
    }
    reply.raise_for_status.side_effect = requests.HTTPError("private details")

    with patch("requests.post", return_value=reply):
        with pytest.raises(DingTalkMCPError) as raised:
            DingTalkMCPService("https://mcp.example.test/doc").get_document_info(
                "node"
            )

    assert raised.value.error_code == STILL_INITIALIZING
    assert is_retryable_dingtalk_error(raised.value) is True
    assert "HTTP 400" in str(raised.value)


def test_write_retries_still_initializing_until_sheets_are_ready(tmp_path, caplog):
    document = build_document()
    sheets = RecordingSpreadsheet(
        sheets_errors=[transient_error(), transient_error()]
    )
    writer, local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=1.0,
    )

    with caplog.at_level(logging.INFO, logger="services.dingtalk_output"):
        result = writer.write("需求", [make_case()], tmp_path / "out")

    assert result.node_id == "new-node"
    assert not result.partial_failure
    assert [call[0] for call in sheets.calls] == [
        "sheets",
        "sheets",
        "sheets",
        "clear",
        "set",
        "read",
    ]
    document.rename_document.assert_called_once_with("new-node", "需求-用例")
    local.write_to_excel.assert_called_once()
    assert "get_all_sheets" in caplog.text
    assert "stillInitializing" in caplog.text
    # 阶段截止时间传播后必须清理，避免残留到后续请求。
    assert sheets.deadlines
    assert sheets.deadlines[-1] is None


def test_write_retries_idempotent_rename_clear_and_set_transient_errors(tmp_path):
    document = build_document(rename_errors=[transient_error("rename_document")])
    sheets = RecordingSpreadsheet(
        clear_errors=[transient_error("clear_range")],
        set_errors=[transient_error("set_range_from_csv")],
    )
    writer, _local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0,
        poll_timeout_seconds=1.0,
    )

    result = writer.write("需求", [make_case()], tmp_path / "out")

    assert result.node_id == "new-node"
    rename_calls = document.rename_document.call_args_list
    assert [call.args for call in rename_calls] == [
        ("new-node", "需求-用例"),
        ("new-node", "需求-用例"),
    ]
    clear_calls = [call for call in sheets.calls if call[0] == "clear"]
    set_calls = [call for call in sheets.calls if call[0] == "set"]
    assert len(clear_calls) == 2 and clear_calls[0] == clear_calls[1]
    assert len(set_calls) == 2 and set_calls[0] == set_calls[1]


def test_write_timeout_exposes_real_error_code_bounded_and_never_writes(tmp_path):
    document = build_document()
    # 始终临时失败，验证超时后保留最后一次真实错误码而非通用异常。
    sheets = RecordingSpreadsheet(
        sheets_errors=[transient_error() for _ in range(100)]
    )
    writer, local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=0.05,
    )

    started = time.monotonic()
    with pytest.raises(DingTalkOutputError) as raised:
        writer.write("需求", [make_case()], tmp_path / "out")
    elapsed = time.monotonic() - started

    message = str(raised.value)
    assert STILL_INITIALIZING in message
    assert STILL_INITIALIZING_MESSAGE in message
    assert raised.value.node_id == "new-node"
    attempts = len([call for call in sheets.calls if call[0] == "sheets"])
    assert 2 <= attempts <= 8
    assert elapsed < 1.0
    assert not [call for call in sheets.calls if call[0] in {"clear", "set", "read"}]
    local.write_to_excel.assert_not_called()
    assert sheets.deadlines[-1] is None


def test_zero_poll_timeout_attempts_once_without_infinite_loop(tmp_path):
    document = build_document()
    sheets = RecordingSpreadsheet(sheets_errors=[transient_error()])
    writer, _local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0,
        poll_timeout_seconds=0,
    )

    with pytest.raises(DingTalkOutputError) as raised:
        writer.write("需求", [make_case()], tmp_path / "out")

    assert STILL_INITIALIZING in str(raised.value)
    assert len([call for call in sheets.calls if call[0] == "sheets"]) == 1


def test_permanent_sheet_failure_fails_fast_without_retry(tmp_path):
    document = build_document()
    sheets = RecordingSpreadsheet(sheets_errors=[permanent_error()])
    writer, local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=5.0,
    )

    with pytest.raises(DingTalkOutputError) as raised:
        writer.write("需求", [make_case()], tmp_path / "out")

    assert "permission.denied" in str(raised.value)
    assert "无权操作该文档" in str(raised.value)
    assert raised.value.node_id == "new-node"
    assert len([call for call in sheets.calls if call[0] == "sheets"]) == 1
    local.write_to_excel.assert_not_called()


def test_permanent_rename_failure_fails_fast_with_known_node(tmp_path):
    document = build_document(
        rename_errors=[permanent_error("rename_document")]
    )
    sheets = RecordingSpreadsheet()
    writer, local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=5.0,
    )

    with pytest.raises(DingTalkOutputError) as raised:
        writer.write("需求", [make_case()], tmp_path / "out")

    assert document.rename_document.call_count == 1
    assert "permission.denied" in str(raised.value)
    assert raised.value.node_id == "new-node"
    assert raised.value.doc_url.endswith("/new-node")
    assert not sheets.calls
    local.write_to_excel.assert_not_called()


def test_readback_retries_transient_initialization_error_until_consistent(tmp_path):
    document = build_document()
    sheets = RecordingSpreadsheet(
        read_errors=[transient_error("get_range_as_csv")]
    )
    writer, local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0,
        poll_timeout_seconds=1.0,
    )

    result = writer.write("需求", [make_case()], tmp_path / "out")

    assert not result.partial_failure
    assert len([call for call in sheets.calls if call[0] == "read"]) == 2
    local.write_to_excel.assert_called_once()


def test_readback_permanent_business_error_fails_fast_and_keeps_detail(tmp_path):
    document = build_document()
    sheets = RecordingSpreadsheet(
        read_errors=[permanent_error("get_range_as_csv")]
    )
    writer, local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=5.0,
    )

    with pytest.raises(DingTalkOutputError) as raised:
        writer.write("需求", [make_case()], tmp_path / "out")

    assert "permission.denied" in str(raised.value)
    assert "回读在等待后仍不一致" not in str(raised.value)
    assert raised.value.node_id == "new-node"
    assert len([call for call in sheets.calls if call[0] == "read"]) == 1
    local.write_to_excel.assert_not_called()


def test_copy_polling_retries_transient_directory_error(tmp_path):
    document = build_document(
        poll_list_errors=[
            transient_error("list_nodes"),
            transient_error("list_nodes"),
        ]
    )
    sheets = RecordingSpreadsheet()
    writer, _local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0,
        poll_timeout_seconds=1.0,
    )

    result = writer.write("需求", [make_case()], tmp_path / "out")

    assert result.node_id == "new-node"
    assert document.list_nodes.call_count == 4
    document.rename_document.assert_called_once()


def test_copy_polling_permanent_directory_error_fails_fast(tmp_path):
    document = build_document(
        poll_list_errors=[permanent_error("list_nodes")]
    )
    sheets = RecordingSpreadsheet()
    writer, _local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=5.0,
    )

    with pytest.raises(DingTalkOutputError) as raised:
        writer.write("需求", [make_case()], tmp_path / "out")

    assert "permission.denied" in str(raised.value)
    assert document.list_nodes.call_count == 2
    document.rename_document.assert_not_called()
    assert not sheets.calls


def test_recover_existing_retries_transient_sheet_and_readback_errors(tmp_path):
    document = Mock()
    document.get_document_name.return_value = "恢复用例"
    sheets = RecordingSpreadsheet(
        sheets_errors=[transient_error()],
        read_errors=[transient_error("get_range_as_csv")],
    )

    # 先写入一条与表头匹配的回读 CSV，再验证恢复流程。
    output = io.StringIO(newline="")
    csv.writer(output, lineterminator="\r\n").writerows(
        [list(CASE_COLUMNS), list(make_case().values())]
    )
    sheets.csv_text = output.getvalue()
    writer, local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0,
        poll_timeout_seconds=1.0,
    )

    result = writer.recover_existing("existing-node", 1, tmp_path / "out")

    assert result.node_id == "existing-node"
    assert not result.partial_failure
    local.write_to_excel.assert_called_once()
    calls = [call[0] for call in sheets.calls]
    assert calls.count("sheets") == 2
    assert calls.count("read") == 2


def test_recover_existing_timeout_exposes_real_error_code(tmp_path):
    document = Mock()
    sheets = RecordingSpreadsheet(
        sheets_errors=[transient_error() for _ in range(100)]
    )
    writer, _local = build_writer(
        document,
        sheets,
        tmp_path,
        poll_interval_seconds=0.01,
        poll_timeout_seconds=0.05,
    )

    with pytest.raises(DingTalkOutputError) as raised:
        writer.recover_existing("existing-node", 1, tmp_path / "out")

    assert STILL_INITIALIZING in str(raised.value)
    assert raised.value.node_id == "existing-node"
    attempts = len([call for call in sheets.calls if call[0] == "sheets"])
    assert 2 <= attempts <= 8


def test_gateway_error_without_structured_code_keeps_permanent_detail():
    """旧式无 errorCode 的结构化失败仍携带原始脱敏说明，不被误判为临时错误。"""

    with pytest.raises(DingTalkMCPError) as raised:
        require_success_result(
            "rename_document",
            {
                "structuredContent": {
                    "success": False,
                    "errorMsg": "unsupported format token=hidden-secret",
                }
            },
        )

    assert raised.value.error_code is None
    assert is_retryable_dingtalk_error(raised.value) is False
    assert "unsupported format" in str(raised.value)
    assert "hidden-secret" not in str(raised.value)


def test_legacy_still_initializing_message_without_code_is_retryable():
    error = DingTalkMCPError(
        "get_all_sheets 执行失败：unknown：The workbook is still initializing. Please try again later."
    )

    assert is_retryable_dingtalk_error(error) is True


@pytest.mark.parametrize(
    "envelope",
    [
        {
            "isError": True,
            "structuredContent": {
                "success": False,
                "errorCode": STILL_INITIALIZING,
                "errorMsg": STILL_INITIALIZING_MESSAGE + " token=hidden-secret",
            },
        },
        {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": '{"errorCode": "'
                    + STILL_INITIALIZING
                    + '", "errorMsg": "'
                    + STILL_INITIALIZING_MESSAGE
                    + ' token=hidden-secret"}',
                }
            ],
        },
        {
            "isError": True,
            "error": {
                "code": STILL_INITIALIZING,
                "message": STILL_INITIALIZING_MESSAGE
                + " token=hidden-secret",
            },
        },
    ],
)
def test_is_error_envelope_preserves_transient_code_and_redacts(envelope):
    service = DingTalkSpreadSheetMCPService("https://mcp.example.test/sheets")
    service.call_tool = Mock(return_value=envelope)

    with pytest.raises(DingTalkMCPError) as raised:
        service.get_all_sheets("node")

    assert raised.value.error_code == STILL_INITIALIZING
    assert is_retryable_dingtalk_error(raised.value) is True
    assert STILL_INITIALIZING in str(raised.value)
    assert STILL_INITIALIZING_MESSAGE in str(raised.value)
    assert "hidden-secret" not in str(raised.value)
