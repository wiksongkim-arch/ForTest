"""验证公开母版解析复用、用户副本隔离、稀疏工作表与样式保留。"""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from io import BytesIO
from pathlib import Path
from threading import Barrier
from unittest.mock import Mock, patch

from openpyxl import Workbook, load_workbook

from backend.ai.types import TEST_CASE_FIELDS
from services.dingtalk_output import (
    DingTalkOutputWriter, LocalTemplateOutputWriter, neutralize_spreadsheet_formula,
)
from utils.default_templates import CONTENT_TEMPLATE, DefaultTemplateManager
from utils.excel_writer import CASE_COLUMNS, ExcelWriter
from utils.template_loader import TemplateLoader, _bundled_rows


def test_null_dingtalk_row_does_not_hide_later_components():
    loader = TemplateLoader("", None)
    rows = [["field"], ["spec"], [None, None, "before"], None, [], [None, None, "after", "", "step"]]
    result = {"content": [{"type": "text", "text": json.dumps({"displayValues": rows})}]}
    template = loader._structure_template(loader._parse_template_rows(result))
    assert list(template["components"]) == ["before", "after"]
    assert template["components"]["after"][0]["用例步骤"] == "step"


def test_only_bundled_bytes_are_reused_across_loaders(tmp_path):
    path = DefaultTemplateManager(tmp_path).ensure(CONTENT_TEMPLATE)
    _bundled_rows.cache_clear()
    template = TemplateLoader("", None, local_template_path=path).load_template(True)
    template["components"].clear()
    loader = TemplateLoader("", None, local_template_path=path)
    assert loader.load_template(True)["components"]
    info = _bundled_rows.cache_info()
    assert (info.hits, info.misses) == (1, 1)

    # 模拟同步工具写入两个不同的私人模板，文件名、长度与时间完全相同。
    size, timestamp = path.stat().st_size, path.stat().st_mtime_ns
    for marker in ("one", "two"):
        book = Workbook()
        book.active.append(["field"])
        book.active.append([marker])
        data = BytesIO()
        book.save(data)
        book.close()
        path.write_bytes(data.getvalue().ljust(size, b"\0"))
        os.utime(path, ns=(timestamp, timestamp))
        assert path.stat().st_size == size
        assert loader.load_template(True)["field_specs"] == {"field": marker}
    assert _bundled_rows.cache_info() == info
    assert not list(tmp_path.rglob("*.json"))


def test_sparse_output_clears_only_old_case_columns():
    book = Workbook()
    sheet = book.active
    sheet.append(CASE_COLUMNS)
    sheet["A2"] = "replace"
    sheet["K10000"] = "remove"
    sheet["L10000"] = "keep"
    LocalTemplateOutputWriter._replace_cases(sheet, [dict.fromkeys(TEST_CASE_FIELDS, "new")])
    assert sheet["A2"].value == "new" and sheet["K10000"].value is None
    assert sheet["L10000"].value == "keep"
    assert len(sheet._cells) <= 24  # 只实例化表头、结果行和末尾两格。
    book.close()


def test_extended_rows_retain_independent_styles_and_height():
    book = Workbook()
    sheet = book.active
    sheet.append(CASE_COLUMNS)
    sheet["B2"].number_format = "0000"
    sheet.row_dimensions[2].height = 33
    LocalTemplateOutputWriter._replace_cases(sheet, [dict.fromkeys(TEST_CASE_FIELDS, "new")] * 3)
    sheet["B3"].number_format = "0.00"
    assert sheet["B2"].number_format == sheet["B4"].number_format == "0000"
    assert sheet.row_dimensions[4].height == 33
    book.close()


def test_plain_export_keeps_types_styles_and_column_widths(tmp_path):
    path = tmp_path / "sample.xlsx"
    writer = ExcelWriter()
    writer.add_test_case({"module": datetime(2025, 1, 1), "test_steps": ["first", 2]})
    writer.add_test_case({"module": 3})
    writer.write_to_excel(str(path))
    book = load_workbook(path)
    try:
        sheet = book.active
        assert sheet["A2"].is_date and sheet["A3"].number_format == "General"
        assert sheet["D2"].value == "first\n2" and sheet["D2"].alignment.wrap_text
        assert sheet["D2"].border.right.style == "thin"
        assert sheet.column_dimensions["D"].width == 50
    finally:
        book.close()


def test_control_characters_and_formula_prefix_remain_safe():
    # C0、DEL 和 C1 字符逐一转义，制表符和换行仍用作排版。
    for code in [*range(32), *range(127, 160)]:
        char = chr(code)
        expected = char if char in "\t\n" else f"\\x{code:02x}"
        assert neutralize_spreadsheet_formula(char + "=1") == "'" + expected + "=1"


def test_same_title_local_and_recovered_exports_never_overwrite(tmp_path):
    # 强制两个本地导出和一次钉钉重试先选中相同名称，再同时写入。
    source = tmp_path / "template.xlsx"
    book = Workbook()
    book.active.append(CASE_COLUMNS)
    book.save(source)
    book.close()
    local = LocalTemplateOutputWriter(source)
    docs, sheets = Mock(), Mock()
    docs.get_document_name.return_value = "同名"
    sheets.get_all_sheets.return_value = [{"sheetId": "sheet"}]
    sheets.get_range_as_csv.return_value = DingTalkOutputWriter._serialize_cases(
        [dict.fromkeys(TEST_CASE_FIELDS, "remote")],
    )[0]
    remote = DingTalkOutputWriter(docs, sheets, "", "")
    old = tmp_path / "同名-用例.xlsx"
    old.write_bytes(b"original")
    choose = DingTalkOutputWriter._local_output_path
    barrier = Barrier(3)

    def select(*args):
        path = choose(*args)
        if path.stem.endswith("-2"):
            barrier.wait(timeout=5)
        return path

    with patch.object(DingTalkOutputWriter, "_local_output_path", staticmethod(select)):
        with ThreadPoolExecutor(max_workers=3) as pool:
            jobs = {v: pool.submit(local.write, "同名", [dict.fromkeys(TEST_CASE_FIELDS, v)], tmp_path)
                    for v in ("a", "b")}
            jobs["remote"] = pool.submit(remote.recover_existing, "node", 1, tmp_path)
            results = {v: Path(job.result().output_file_path) for v, job in jobs.items()}
    assert len(set(results.values())) == 3
    for value, path in results.items():
        book = load_workbook(path)
        assert book.active["A2"].value == value
        book.close()
    assert old.read_bytes() == b"original"
    assert not list(tmp_path.glob(".*.tmp.xlsx"))
