"""
Excel 写入工具 - 将测试用例写入 Excel 文件
"""
import os
from typing import Dict, Any, List
from copy import copy
import shutil

from backend.ai.types import TEST_CASE_FIELDS


CASE_COLUMNS = [
    "所属模块",
    "用例名称",
    "前置条件",
    "测试步骤",
    "预期结果",
    "优先级",
    "用例类型",
    "适用阶段",
    "备注",
    "用例编号",
    "执行状态",
]


# 列标题、字段和宽度只对齐一次，沿用生成与在线输出的十一列契约。
_COLUMN_KEYS = dict(zip(CASE_COLUMNS, TEST_CASE_FIELDS, strict=True))
_COLUMN_WIDTHS = dict(zip(CASE_COLUMNS, (20, 30, 40, 50, 40, 10, 15, 15, 30, 15, 15), strict=True))


class ExcelWriter:
    """Excel 写入器"""

    # Excel 列定义
    COLUMNS = CASE_COLUMNS

    def __init__(self):
        self.test_cases: List[Dict[str, Any]] = []

    def add_test_case(self, case: Dict[str, Any]):
        """添加测试用例"""
        self.test_cases.append(case)

    def add_test_cases(self, cases: List[Dict[str, Any]]):
        """批量添加测试用例"""
        self.test_cases.extend(cases)

    def write_to_excel(self, file_path: str, sheet_name: str = "测试用例"):
        """
        将测试用例写入 Excel 文件

        Args:
            file_path: 文件路径
            sheet_name: 工作表名称
        """
        try:
            import openpyxl
            from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
        except ImportError:
            raise Exception("请先安装 openpyxl: pip install openpyxl")

        # 确保目录存在
        os.makedirs(os.path.dirname(file_path) if os.path.dirname(file_path) else ".", exist_ok=True)

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = sheet_name

        # 设置表头样式
        header_font = Font(bold=True, size=11)
        header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
        header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        # 写入表头
        for col_idx, column_name in enumerate(self.COLUMNS, start=1):
            cell = ws.cell(row=1, column=col_idx, value=column_name)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = header_alignment

        # 使用同一工作簿中的示例单元格注册样式，避免对每格反复构造并查找
        # 相同的 Alignment、Border。赋值前复制，使日期自动格式不影响后续单元格。
        side = Side(style="thin")
        sample = openpyxl.cell.cell.Cell(ws, row=2, column=1)
        sample.alignment = Alignment(vertical="top", wrap_text=True)
        sample.border = Border(left=side, right=side, top=side, bottom=side)
        keys = [self._column_to_key(column) for column in self.COLUMNS]
        for row_idx, case in enumerate(self.test_cases, start=2):
            for col_idx, key in enumerate(keys, start=1):
                value = case.get(key, "")
                cell = ws.cell(row_idx, col_idx)
                cell._style = copy(sample._style)
                cell.value = "\n".join(map(str, value)) if isinstance(value, list) else value

        for index, name in enumerate(self.COLUMNS, start=1):
            letter = openpyxl.utils.get_column_letter(index)
            ws.column_dimensions[letter].width = _COLUMN_WIDTHS.get(name, 20)
        wb.save(file_path)

    def _column_to_key(self, column_name: str) -> str:
        """自定义列没有注册映射时仍使用列名本身。"""

        return _COLUMN_KEYS.get(column_name, column_name)


def copy_template_and_write(
    template_excel_path: str,
    output_path: str,
    test_cases: List[Dict[str, Any]]
) -> str:
    """
    复制 Excel 模板并写入测试用例

    Args:
        template_excel_path: 模板 Excel 文件路径
        output_path: 输出文件路径
        test_cases: 测试用例列表

    Returns:
        生成的文件路径
    """
    # 复制模板文件
    shutil.copy2(template_excel_path, output_path)

    # 写入测试用例
    writer = ExcelWriter()
    writer.add_test_cases(test_cases)
    writer.write_to_excel(output_path)

    return output_path


def create_test_case_from_requirement(
    requirement_text: str,
    template_format: str = ""
) -> List[Dict[str, Any]]:
    """
    根据需求文本创建测试用例列表

    这是一个示例函数，实际的生成逻辑需要结合 AI 来完成

    Args:
        requirement_text: 需求文本
        template_format: 模板格式说明

    Returns:
        测试用例列表
    """
    # 这里应该调用 AI 来生成测试用例
    # 目前返回空列表，示意如何调用
    return []
