"""Template-copy DingTalk output with verified eleven-column backup."""

from __future__ import annotations

import csv
import hashlib
import io
import logging
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

from filelock import FileLock

from backend.ai.types import TEST_CASE_FIELDS
from backend.security.redaction import redact_text
from services.dingtalk_mcp import (
    DingTalkMCPError,
    DingTalkMCPService,
    extract_node_id,
    is_retryable_dingtalk_error,
)
from services.dingtalk_spreadsheet import DingTalkSpreadSheetMCPService
from utils.excel_writer import CASE_COLUMNS, ExcelWriter


logger = logging.getLogger(__name__)
_ROW_PREFIX = re.compile(r"^\[row=\d+\]\s?")
_INVALID_FILENAME = re.compile(r'[\x00-\x1f\x7f-\x9f<>:"/\\|?*]')
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{index}" for index in range(1, 10)),
    *(f"LPT{index}" for index in range(1, 10)),
}
_FORMULA_AFTER_PREFIX = re.compile(
    r"^[\s\x00-\x1f\x7f-\x9f]*[=+\-@]"
)
_UNSAFE_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")
_OUTPUT_CLEAR_RANGE = "A:Z"


def neutralize_spreadsheet_formula(value: str) -> str:
    """保留原文，同时阻止 CSV、XLSX 和在线表格解释公式前缀。"""

    formula_risk = _FORMULA_AFTER_PREFIX.match(value) is not None
    # 只有实际出现的控制字符才需要转义，保留制表符、换行与公式防护。
    excel_safe = _UNSAFE_CONTROLS.sub(lambda match: f"\\x{ord(match[0]):02x}", value)
    return "'" + excel_safe if formula_risk else excel_safe


@dataclass(frozen=True)
class OutputWriteResult:
    dingtalk_doc_url: str | None
    node_id: str | None
    output_file_path: str | None
    partial_failure: bool = False
    local_error: str | None = None


class OutputWriteError(RuntimeError):
    """可安全展示的输出异常，可选保留已经创建的远端节点。"""

    def __init__(
        self,
        node_id: str | None,
        doc_url: str | None,
        redacted_detail: str,
    ) -> None:
        self.node_id = node_id
        self.doc_url = doc_url
        self.redacted_detail = redact_text(redacted_detail)
        super().__init__(self.redacted_detail)


class DingTalkOutputError(OutputWriteError):
    """A safe remote-output failure, retaining a known copied node."""


class LocalOutputError(OutputWriteError):
    """本地模板输出失败，不在错误中暴露用户文件路径。"""


def _atomic_workbook(
    output_path: Path, save: Callable[[Path], None], safe_title: str | None = None,
) -> Path:
    """先完整写入临时文件，业务导出在发布时再次选名，调用方获取实际落盘路径。"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = output_path.with_name(f".{output_path.stem}.{uuid4().hex}.tmp{output_path.suffix}")

    def lock_for(path: Path) -> FileLock:
        # 与常规版共用目标锁，拒绝链接重定向锁文件。
        lock = path.with_suffix(path.suffix + ".lock")
        if lock.is_symlink():
            raise LocalOutputError(None, None, "本地输出锁路径无效")
        return FileLock(str(lock))

    try:
        if safe_title is None:
            # 显式指定固定路径的内部备份仍串行、原子地更新同一个文件。
            with lock_for(output_path):
                save(temporary)
                os.replace(temporary, output_path)
            return output_path

        save(temporary)
        while True:
            with lock_for(output_path):
                # Windows 重命名和 POSIX 硬链接都拒绝覆盖已有目标，兼容锁外创建的文件。
                try:
                    if os.name == "nt":
                        os.rename(temporary, output_path)
                    else:
                        os.link(temporary, output_path)
                    return output_path
                except FileExistsError:
                    pass
            output_path = DingTalkOutputWriter._local_output_path(output_path.parent, safe_title)
    finally:
        temporary.unlink(missing_ok=True)


class DingTalkOutputWriter:
    def __init__(
        self,
        document_service: DingTalkMCPService,
        spreadsheet_service: DingTalkSpreadSheetMCPService,
        document_template_url: str,
        output_folder_url: str,
        excel_writer_factory: Callable[[], ExcelWriter] = ExcelWriter,
        poll_interval_seconds: float = 1.0,
        # Large CSV imports are applied asynchronously by DingTalk.  In
        # production a 1,073-row write was correct on readback, but became
        # visible only after the former 300-second window expired.
        # Keep polling bounded while allowing normal large generations to
        # reach their consistent state.
        poll_timeout_seconds: float = 600.0,
        lock_dir: Path = Path("data"),
    ) -> None:
        self.document_service = document_service
        self.spreadsheet_service = spreadsheet_service
        self.document_template_url = document_template_url
        self.output_folder_url = output_folder_url
        self.excel_writer_factory = excel_writer_factory
        self.poll_interval_seconds = max(0.0, float(poll_interval_seconds))
        self.poll_timeout_seconds = max(0.0, float(poll_timeout_seconds))
        self.lock_dir = Path(lock_dir)

    def write(
        self,
        title: str,
        cases: Sequence[Mapping[str, Any]],
        local_output_dir: str | Path,
    ) -> OutputWriteResult:
        safe_cases = self._normalize_cases(cases)
        output_folder_id = extract_node_id(self.output_folder_url)
        template_node_id = extract_node_id(self.document_template_url)
        safe_title = self._safe_output_title(title)
        node_id: str | None = None
        doc_url: str | None = None

        lock_digest = hashlib.sha256(
            output_folder_id.encode("utf-8")
        ).hexdigest()
        lock_path = self.lock_dir / f"dingtalk-output-{lock_digest}.lock"

        try:
            self.lock_dir.mkdir(parents=True, exist_ok=True)
            with FileLock(str(lock_path)):
                before_nodes = self._retry_transient(
                    self.document_service,
                    "list_nodes",
                    lambda: self.document_service.list_nodes(output_folder_id),
                )
                before_ids = self._node_ids(before_nodes)
                # 复制本身不具备幂等性，重放可能产生重复副本与遗留空文档；
                # 网关若在复制阶段失败，直接透出真实错误，由 _poll_for_copy 确认已返回的副本。
                copy_result = self.document_service.copy_document(
                    template_node_id,
                    output_folder_id,
                )
                returned_id = self._copy_node_id(copy_result)
                if returned_id == template_node_id or returned_id in before_ids:
                    raise DingTalkOutputError(None, None, "模板复制返回了创建前已存在的节点")
                node_id = self._poll_for_copy(
                    output_folder_id,
                    before_ids,
                    expected_id=returned_id,
                    paginated=getattr(before_nodes, "paginated", False),
                )

                doc_url = self._document_url(node_id)
                # 重命名到同一节点同一名称具备幂等性，可在初始化窗口内安全重试。
                self._retry_transient(
                    self.document_service,
                    "rename_document",
                    lambda: self.document_service.rename_document(node_id, safe_title),
                )

                sheets = self._retry_transient(
                    self.spreadsheet_service,
                    "get_all_sheets",
                    lambda: self.spreadsheet_service.get_all_sheets(node_id),
                )
                if not isinstance(sheets, list) or not sheets:
                    raise DingTalkOutputError(node_id, doc_url, "未找到可写工作表")
                sheet_id = sheets[0].get("sheetId")
                if not isinstance(sheet_id, str) or not sheet_id:
                    raise DingTalkOutputError(node_id, doc_url, "工作表标识无效")

                csv_text, expected_rows = self._serialize_cases(safe_cases)
                # 清除同一区域、以 allow_overwrite 从 A1 重放同一份 CSV 均为幂等写入；
                # 只有网关明确返回临时初始化状态时才重放，永久错误快速失败。
                self._retry_transient(
                    self.spreadsheet_service,
                    "clear_range",
                    lambda: self.spreadsheet_service.clear_range(
                        node_id,
                        sheet_id,
                        _OUTPUT_CLEAR_RANGE,
                        "content",
                    ),
                )
                self._retry_transient(
                    self.spreadsheet_service,
                    "set_range_from_csv",
                    lambda: self.spreadsheet_service.set_range_from_csv(
                        node_id,
                        sheet_id,
                        "A1",
                        csv_text,
                        True,
                    ),
                )
                range_address = f"A1:K{len(safe_cases) + 1}"
                self._poll_for_verified_readback(
                    node_id,
                    sheet_id,
                    range_address,
                    expected_rows,
                )
        except DingTalkOutputError:
            raise
        except DingTalkMCPError as exc:
            # 业务错误已脱敏，保留错误码方便定位；其余异常仍只展示类型。
            raise DingTalkOutputError(
                node_id,
                doc_url,
                f"钉钉输出失败：{exc}",
            ) from None
        except Exception as exc:
            stage = "钉钉输出"
            raise DingTalkOutputError(
                node_id,
                doc_url,
                f"{stage}失败（{type(exc).__name__}）",
            ) from None

        return self._backup_verified(node_id, safe_cases, local_output_dir, safe_title)

    def recover_existing(
        self,
        node_id: str,
        expected_case_count: int,
        local_output_dir: str | Path,
    ) -> OutputWriteResult:
        """Re-verify an already written remote result after a transient read."""
        doc_url = self._document_url(node_id)
        try:
            sheets = self._retry_transient(
                self.spreadsheet_service,
                "get_all_sheets",
                lambda: self.spreadsheet_service.get_all_sheets(node_id),
            )
        except DingTalkMCPError as exc:
            raise DingTalkOutputError(
                node_id, doc_url, f"钉钉已有输出重新验收失败：{exc}"
            ) from None
        if not isinstance(sheets, list) or not sheets:
            raise DingTalkOutputError(node_id, doc_url, "未找到可读工作表")
        sheet_id = sheets[0].get("sheetId")
        if not isinstance(sheet_id, str) or not sheet_id:
            raise DingTalkOutputError(node_id, doc_url, "工作表标识无效")
        range_address = f"A1:K{max(0, int(expected_case_count)) + 1}"
        try:
            readback = self._retry_transient(
                self.spreadsheet_service,
                "get_range_as_csv",
                lambda: self.spreadsheet_service.get_range_as_csv(
                    node_id,
                    sheet_id,
                    range_address,
                ),
            )
            rows = self._verify_readback_shape(
                readback,
                expected_case_count=max(0, int(expected_case_count)),
            )
        except DingTalkOutputError:
            raise
        except DingTalkMCPError as exc:
            raise DingTalkOutputError(
                node_id,
                doc_url,
                f"钉钉已有输出重新验收失败：{exc}",
            ) from None
        except Exception as exc:
            raise DingTalkOutputError(
                node_id,
                doc_url,
                f"钉钉已有输出重新验收失败（{type(exc).__name__}）",
            ) from None

        # CSV readback exposes displayed values and may omit the apostrophe
        # that protected a formula-like literal on import.  Normalize again
        # before creating an XLSX backup so recovery cannot reintroduce a
        # spreadsheet formula locally.
        safe_cases = self._normalize_cases([
            dict(zip(TEST_CASE_FIELDS, row))
            for row in rows[1:]
        ])
        return self._backup_verified(node_id, safe_cases, local_output_dir)

    def _backup_verified(
        self,
        node_id: str,
        safe_cases: Sequence[Mapping[str, str]],
        local_output_dir: str | Path,
        safe_title: str | None = None,
    ) -> OutputWriteResult:
        """远端验收成功后只补写本地文件。备份失败保留远端节点和安全的错误类型。"""

        try:
            if safe_title is None:
                safe_title = self._safe_output_title(
                    self._retry_transient(
                        self.document_service,
                        "get_document_info",
                        lambda: self.document_service.get_document_name(node_id),
                    )
                )
            output_path = self._local_output_path(local_output_dir, safe_title)
            output_path = self._write_local_backup(output_path, safe_cases, safe_title)
        except Exception as exc:
            return OutputWriteResult(
                dingtalk_doc_url=self._document_url(node_id),
                node_id=node_id,
                output_file_path=None,
                partial_failure=True,
                local_error=f"本地备份写入失败（{type(exc).__name__}）",
            )
        return OutputWriteResult(
            dingtalk_doc_url=self._document_url(node_id),
            node_id=node_id,
            output_file_path=str(output_path),
        )

    def _write_local_backup(
        self,
        output_path: Path,
        cases: Sequence[Mapping[str, Any]],
        safe_title: str | None = None,
    ) -> Path:
        """串行且原子地写本地备份，避免同名并行任务相互截断。"""

        def save(temporary: Path) -> None:
            writer = self.excel_writer_factory()
            writer.add_test_cases(list(cases))
            writer.write_to_excel(str(temporary))

        return _atomic_workbook(output_path, save, safe_title)

    def _poll_for_verified_readback(
        self,
        node_id: str,
        sheet_id: str,
        range_address: str,
        expected_rows: list[list[str]],
    ) -> None:
        deadline = time.monotonic() + max(self.poll_timeout_seconds, 0.001)
        attempt = 0
        while True:
            attempt_deadline = max(deadline, time.monotonic() + 0.001)
            try:
                readback = self._call_with_deadline(
                    self.spreadsheet_service,
                    attempt_deadline,
                    lambda: self.spreadsheet_service.get_range_as_csv(
                        node_id,
                        sheet_id,
                        range_address,
                    ),
                )
                self._verify_readback(readback, expected_rows)
                return
            except DingTalkMCPError as exc:
                # 网关明确返回永久业务错误时快速失败，保留真实错误码与说明；
                # 初始化等临时状态及无结构化码的回读异常继续在窗口内轮询。
                if getattr(exc, "error_code", None) and not is_retryable_dingtalk_error(exc):
                    raise
                attempt += 1
                if is_retryable_dingtalk_error(exc):
                    if not self._sleep_before_retry(
                        deadline,
                        attempt,
                        "get_range_as_csv",
                        exc,
                    ):
                        raise
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise
                delay = self.poll_interval_seconds or 0.01
                time.sleep(min(delay, remaining))
            except Exception:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("钉钉写入回读在等待后仍不一致") from None
                delay = self.poll_interval_seconds or 0.01
                time.sleep(min(delay, remaining))

    def _poll_for_copy(
        self,
        folder_id: str,
        before_ids: set[str],
        expected_id: str | None = None,
        *,
        paginated: bool = False,
    ) -> str:
        template_id = extract_node_id(self.document_template_url)
        deadline = time.monotonic() + max(
            self.poll_timeout_seconds,
            0.001,
        )
        while True:
            # 只读目录查询可安全重试初始化等临时错误，并沿用同一等待截止时间。
            nodes = self._request_with_retry(
                self.document_service,
                deadline,
                "list_nodes",
                lambda: self.document_service.list_nodes(folder_id),
            )
            visible_ids = self._node_ids(nodes)
            candidates = {
                node_id: node
                for node in nodes
                if self._is_axls(node)
                for node_id in [self._node_id(node)]
                if node_id and node_id not in before_ids and node_id != template_id
            }
            candidate_id = None
            if expected_id is not None:
                if expected_id in candidates:
                    candidate_id = expected_id
                elif expected_id in visible_ids:
                    raise DingTalkOutputError(
                        None,
                        None,
                        "模板复制返回节点不是新表格",
                    )
            elif len(candidates) == 1:
                # 无复制 ID 时，目录必须是原集合的超集，不能把换页、移动当成新增。
                if not before_ids <= visible_ids:
                    raise DingTalkOutputError(None, None, "复制前后目录不一致，已停止写入")
                candidate_id = next(iter(candidates))
            elif len(candidates) > 1:
                raise DingTalkOutputError(
                    None,
                    None,
                    "模板复制产生多个新表格节点，拒绝猜测",
                )
            if candidate_id:
                item = candidates[candidate_id]
                source = item.get("sourceNodeId")
                if (
                    item.get("linkSourceInfo") is not None
                    or (source and source != template_id)
                    or (item.get("parentId") and item["parentId"] != folder_id)
                ):
                    raise DingTalkOutputError(None, None, "无法确认模板副本来源，已停止写入")
                if expected_id is None and not source:
                    # 异步复制可能不返回 ID。跨页或有名称时再核对模板名，
                    # 仅对旧版单页且没有名称字段的结果保留唯一差异兼容。
                    if paginated or getattr(nodes, "paginated", False) or item.get("name"):
                        name = item.get("name")
                        info = self._request_with_retry(
                            self.document_service,
                            deadline,
                            "get_document_info",
                            lambda: self.document_service.get_document_info(template_id),
                        )
                        if not isinstance(name, str) or not name.strip() or name != info.get("name"):
                            raise DingTalkOutputError(None, None, "无法确认模板副本名称，已停止写入")
                return candidate_id
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DingTalkOutputError(
                    None,
                    None,
                    "等待模板复制结果超时",
                )
            delay = self.poll_interval_seconds or 0.01
            time.sleep(min(delay, remaining))

    def _call_with_deadline(
        self,
        service: Any,
        deadline: float,
        action: Callable[[], Any],
    ) -> Any:
        """把阶段截止时间传播到单次请求，结束后始终清理，避免残留到后续调用。"""

        setter = getattr(service, "set_request_deadline", None)
        if callable(setter):
            setter(deadline)
        try:
            return action()
        finally:
            if callable(setter):
                setter(None)

    def _sleep_before_retry(
        self,
        deadline: float,
        attempt: int,
        step: str,
        error: DingTalkMCPError,
    ) -> bool:
        """按 poll_interval 有界等待；超过阶段截止时间返回 False 以透出真实错误。"""

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        delay = self.poll_interval_seconds or 0.01
        sleep_for = min(delay, remaining)
        # 仅记录步骤、次数、等待时长和脱敏错误码，不记录文档内容、地址或凭据。
        logger.info(
            "钉钉输出等待临时状态恢复：步骤=%s，第 %d 次重试，%.2f 秒后继续，错误码=%s",
            step,
            attempt,
            sleep_for,
            getattr(error, "error_code", None) or "未提供",
        )
        time.sleep(sleep_for)
        return True

    def _request_with_retry(
        self,
        service: Any,
        deadline: float,
        step: str,
        action: Callable[[], Any],
    ) -> Any:
        """在共享截止时间内重试明确的临时业务错误；永久错误立即抛出。"""

        attempt = 0
        while True:
            attempt_deadline = max(deadline, time.monotonic() + 0.001)
            try:
                return self._call_with_deadline(service, attempt_deadline, action)
            except DingTalkMCPError as exc:
                if not is_retryable_dingtalk_error(exc):
                    raise
                attempt += 1
                if not self._sleep_before_retry(deadline, attempt, step, exc):
                    # 超时后重抛最后一次真实错误，保留 errorCode/errorMsg。
                    raise

    def _retry_transient(
        self,
        service: Any,
        step: str,
        action: Callable[[], Any],
    ) -> Any:
        """复用 poll_timeout/poll_interval 对临时初始化错误做有界重试。"""

        deadline = time.monotonic() + max(self.poll_timeout_seconds, 0.0)
        return self._request_with_retry(service, deadline, step, action)

    def _list_nodes_with_deadline(
        self,
        folder_id: str,
        deadline: float,
    ) -> list[dict[str, Any]]:
        return self._call_with_deadline(
            self.document_service,
            deadline,
            lambda: self.document_service.list_nodes(folder_id),
        )

    @classmethod
    def _normalize_cases(
        cls,
        cases: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, str]]:
        normalized: list[dict[str, str]] = []
        expected = set(TEST_CASE_FIELDS)
        for case in cases:
            if not isinstance(case, Mapping) or set(case) != expected:
                raise DingTalkOutputError(
                    None,
                    None,
                    "测试用例字段不符合十一列契约",
                )
            row: dict[str, str] = {}
            for field in TEST_CASE_FIELDS:
                value = case[field]
                if value is None:
                    text = ""
                elif isinstance(value, (str, int, float, bool)):
                    text = str(value)
                else:
                    raise DingTalkOutputError(
                        None,
                        None,
                        "测试用例字段值格式无效",
                    )
                text = text.replace("\r\n", "\n").replace("\r", "\n")
                # DingTalk's spreadsheet engine compatibility-folds U+FFE5
                # to U+00A5 on every write path.  Canonicalize before both
                # remote and local output so verification and backups retain
                # one deterministic literal representation.
                text = text.replace("\uffe5", "\u00a5")
                row[field] = neutralize_spreadsheet_formula(text)
            normalized.append(row)
        return normalized

    @staticmethod
    def _serialize_cases(
        cases: Sequence[Mapping[str, str]],
    ) -> tuple[str, list[list[str]]]:
        rows = [
            list(CASE_COLUMNS),
            *(
                [case[field] for field in TEST_CASE_FIELDS]
                for case in cases
            ),
        ]
        output = io.StringIO(newline="")
        writer = csv.writer(
            output,
            dialect="excel",
            lineterminator="\r\n",
        )
        writer.writerows(rows)
        return output.getvalue(), rows

    @staticmethod
    def _verify_readback(
        csv_text: str,
        expected_rows: list[list[str]],
    ) -> None:
        actual_rows = DingTalkOutputWriter._verify_readback_shape(
            csv_text, expected_case_count=len(expected_rows) - 1,
        )
        if any(
            not DingTalkOutputWriter._readback_cells_equal(expected, actual)
            for expected_row, actual_row in zip(expected_rows, actual_rows)
            for expected, actual in zip(expected_row, actual_row)
        ):
            raise RuntimeError("回读单元格内容不匹配")

    @staticmethod
    def _readback_cells_equal(expected: str, actual: str) -> bool:
        if expected == actual:
            return True
        # DingTalk protects an imported formula-like literal but omits the
        # leading safety apostrophe when exporting its displayed CSV value.
        # Accept only that exact, narrowly-scoped representation change.  A
        # genuinely evaluated formula would return its result instead of the
        # original sigil-prefixed text and therefore still fail verification.
        return (
            expected.startswith("'")
            and _FORMULA_AFTER_PREFIX.match(expected[1:]) is not None
            and actual == expected[1:]
        )

    @staticmethod
    def _verify_readback_shape(
        csv_text: str,
        expected_case_count: int,
    ) -> list[list[str]]:
        actual_rows = DingTalkOutputWriter._parse_readback(csv_text)
        if not actual_rows or actual_rows[0] != list(CASE_COLUMNS):
            raise RuntimeError("回读表头不匹配")
        if len(actual_rows) != expected_case_count + 1:
            raise RuntimeError("回读行数不匹配")
        if any(len(row) != len(CASE_COLUMNS) for row in actual_rows):
            raise RuntimeError("回读列数不匹配")
        return actual_rows

    @staticmethod
    def _parse_readback(csv_text: str) -> list[list[str]]:
        if not isinstance(csv_text, str):
            raise RuntimeError("回读未返回 CSV 文本")
        unprefixed = "".join(
            _ROW_PREFIX.sub("", line)
            for line in csv_text.splitlines(keepends=True)
        )
        try:
            actual_rows = list(csv.reader(io.StringIO(unprefixed)))
        except csv.Error as exc:
            raise RuntimeError("回读 CSV 无效") from exc
        return actual_rows

    @staticmethod
    def _safe_output_title(title: str) -> str:
        text = _INVALID_FILENAME.sub("_", str(title)).strip().rstrip(". ")
        text = re.sub(r"(?:-用例)+$", "-用例", text)
        if not text:
            return "测试用例"
        if text.upper() in _WINDOWS_RESERVED:
            text = f"_{text}"
        if text.endswith("-用例") or text == "测试用例":
            suffix = "-用例" if text.endswith("-用例") else ""
            base = text[: -len(suffix)] if suffix else text
        else:
            base = text
            suffix = "-用例"
        maximum_base = 100 - len(suffix)
        base = base[:maximum_base].rstrip(". ") or "测试"
        return base + suffix

    @staticmethod
    def _local_output_path(
        local_output_dir: str | Path,
        safe_title: str,
    ) -> Path:
        root = Path(local_output_dir).expanduser().resolve()
        index = 1
        while True:
            suffix = "" if index == 1 else f"-{index}"
            destination = root / f"{safe_title}{suffix}.xlsx"
            # 逐个验证递增候选。链接（包括断链）视为已占用，绝不沿链接写出。
            if destination.parent != root:
                raise DingTalkOutputError(None, None, "本地输出路径越界")
            if not os.path.lexists(destination):
                return destination
            index += 1

    @staticmethod
    def _node_id(node: Mapping[str, Any]) -> str | None:
        for key in ("nodeId", "dentryUuid", "id"):
            value = node.get(key)
            if isinstance(value, str) and value:
                return extract_node_id(value)
        return None

    @classmethod
    def _node_ids(cls, nodes: object) -> set[str]:
        if not isinstance(nodes, list):
            raise RuntimeError("输出目录节点列表无效")
        ids = set()
        for node in nodes:
            node_id = cls._node_id(node) if isinstance(node, Mapping) else None
            if not node_id or node_id in ids:
                raise RuntimeError("输出目录节点标识无效或重复")
            ids.add(node_id)
        return ids

    @classmethod
    def _copy_node_id(cls, result: object) -> str | None:
        if (not isinstance(result, Mapping) or result.get("success") is False
                or result.get("ok") is False or result.get("isError") is True):
            raise RuntimeError("模板复制结果无效")
        for key in ("newNodeId", "copiedNodeId", "targetNodeId"):
            if result.get(key):
                return extract_node_id(result[key])
        return cls._node_id(result)

    @staticmethod
    def _is_axls(node: Mapping[str, Any]) -> bool:
        value = node.get(
            "extension",
            node.get("type", node.get("fileType", node.get("nodeType"))),
        )
        return isinstance(value, str) and value.lower().lstrip(".") == "axls"

    @staticmethod
    def _document_url(node_id: str) -> str:
        return f"https://alidocs.dingtalk.com/i/nodes/{node_id}"


class LocalTemplateOutputWriter:
    """在用户默认模板副本上生成本地结果，不依赖钉钉输出服务。"""

    def __init__(self, template_path: str | Path) -> None:
        self.template_path = Path(template_path).expanduser().resolve()

    def write(
        self,
        title: str,
        cases: Sequence[Mapping[str, Any]],
        local_output_dir: str | Path,
    ) -> OutputWriteResult:
        safe_cases = DingTalkOutputWriter._normalize_cases(cases)
        safe_title = DingTalkOutputWriter._safe_output_title(title)
        output_path = DingTalkOutputWriter._local_output_path(
            local_output_dir,
            safe_title,
        )
        if not self.template_path.is_file():
            raise LocalOutputError(None, None, "本地输出模板不可用")
        if output_path == self.template_path:
            raise LocalOutputError(None, None, "本地输出路径不能覆盖模板")
        try:
            output_path = self._write_from_template(output_path, safe_cases, safe_title)
        except OutputWriteError:
            raise
        except Exception as exc:
            raise LocalOutputError(
                None,
                None,
                f"本地模板输出失败（{type(exc).__name__}）",
            ) from None
        return OutputWriteResult(
            dingtalk_doc_url=None,
            node_id=None,
            output_file_path=str(output_path),
        )

    def _write_from_template(
        self,
        output_path: Path,
        cases: Sequence[Mapping[str, str]],
        safe_title: str,
    ) -> Path:
        """只读入原始模板，完整工作簿另存到临时文件，保留所有说明页。"""

        from openpyxl import load_workbook

        def save(temporary: Path) -> None:
            workbook = load_workbook(self.template_path)
            try:
                sheet = self._case_sheet(workbook.worksheets)
                self._replace_cases(sheet, cases)
                workbook.save(temporary)
            finally:
                workbook.close()

        return _atomic_workbook(output_path, save, safe_title)

    @staticmethod
    def _replace_cases(sheet, cases: Sequence[Mapping[str, str]]) -> None:
        """只清除未被新用例覆盖的模板旧值，不把稀疏工作表扩成完整矩形。"""

        original_max_row = max(2, sheet.max_row)
        columns = len(CASE_COLUMNS)
        # openpyxl 的 iter_rows 会创建每个空白单元格，远处一个带格式的行就可能
        # 产生数百万个空对象。直接遍历已加载的单元格，不增删工作表内部索引。
        last_row = len(cases) + 1
        if original_max_row > last_row:
            for (row, col), cell in sheet._cells.items():
                if row > last_row and col <= columns and cell.value is not None:
                    cell.value = None

        # 样式数组已包含数字格式；逐格复制，不让新增行之间共享可变样式。
        styles = []
        if last_row > original_max_row:
            styles = [sheet.cell(2, col)._style for col in range(1, columns + 1)]
        source_row = sheet.row_dimensions.get(2)
        for row, case in enumerate(cases, start=2):
            extend = row > original_max_row
            if extend and source_row is not None:
                sheet.row_dimensions[row].height = source_row.height
            for col, key in enumerate(TEST_CASE_FIELDS, start=1):
                cell = sheet.cell(row, col)
                if extend and styles[col - 1] is not None:
                    cell._style = copy(styles[col - 1])
                cell.value = case[key]

    @staticmethod
    def _case_sheet(worksheets):
        expected = list(CASE_COLUMNS)
        for sheet in worksheets:
            actual = [
                str(sheet.cell(1, column).value or "").strip()
                for column in range(1, len(expected) + 1)
            ]
            if actual == expected:
                return sheet
        raise LocalOutputError(None, None, "本地输出模板表头不符合十一列契约")


__all__ = [
    "CASE_COLUMNS",
    "DingTalkOutputError",
    "DingTalkOutputWriter",
    "LocalOutputError",
    "LocalTemplateOutputWriter",
    "OutputWriteResult",
    "OutputWriteError",
]
