"""
钉钉 MCP 表格服务 - 通过 HTTP API 调用钉钉表格 MCP
用于处理 .axls 格式的 Excel 文档
"""
from typing import Dict, Any, List

from services.dingtalk_mcp import (
    DingTalkMCPClient,
    DingTalkMCPError,
    require_success_result,
)


class _SheetList(list[dict[str, Any]]):
    """List result with a narrow compatibility view for legacy callers."""

    def get(self, key: str, default=None):
        if key == "structuredContent":
            return {"sheets": list(self)}
        if key in {"sheets", "items"}:
            return list(self)
        return default


class DingTalkSpreadSheetMCPService(DingTalkMCPClient):
    """钉钉电子表格 MCP 服务。"""

    def get_all_sheets(self, node_id: str) -> list[dict[str, Any]]:
        """获取所有工作表；业务失败或缺少列表字段时抛出带错误码的异常。"""

        payload = self._require_dict("get_all_sheets", {"nodeId": node_id})
        if "sheets" in payload:
            sheets = payload["sheets"]
        elif "items" in payload:
            sheets = payload["items"]
        else:
            raise DingTalkMCPError("get_all_sheets 未返回工作表列表")
        if not isinstance(sheets, list) or any(
            not isinstance(item, dict) for item in sheets
        ):
            raise DingTalkMCPError("get_all_sheets 未返回有效工作表列表")
        # 新版工作表标识为 id，保持业务层使用的 sheetId 契约。
        return _SheetList(
            {**sheet, "sheetId": sheet.get("sheetId") or sheet.get("id", "")}
            for sheet in sheets
        )

    def set_range_from_csv(
        self,
        node_id: str,
        sheet_id: str,
        start_cell: str,
        csv_text: str,
        allow_overwrite: bool,
    ) -> None:
        # 禁止新版服务自动把用例编号、日期文本转成数字或日期。
        options = self._tool_parameters("set_range_from_csv")
        self._require_success(
            "set_range_from_csv",
            {
                "nodeId": node_id,
                "sheetId": sheet_id,
                "startCell": start_cell,
                "csv": csv_text,
                "allowOverwrite": allow_overwrite,
                **({"autoConvert": False} if "autoConvert" in options else {}),
            },
        )

    def clear_range(
        self,
        node_id: str,
        sheet_id: str,
        range_address: str,
        clear_type: str = "content",
    ) -> None:
        self._require_success(
            "clear_range",
            {
                "nodeId": node_id,
                "sheetId": sheet_id,
                "range": range_address,
                "type": clear_type,
            },
        )

    def get_range_as_csv(
        self,
        node_id: str,
        sheet_id: str,
        range_address: str,
        max_chars: int = 2_000_000,
    ) -> str:
        # 新版默认添加 [row=N] 前缀，显式请求标准 CSV 才能逐格回读核对。
        options = self._tool_parameters("get_range_as_csv")
        payload = self._require_dict(
            "get_range_as_csv",
            {
                "nodeId": node_id,
                "sheetId": sheet_id,
                "range": range_address,
                "maxChars": max(1, min(int(max_chars), 2_000_000)),
                **({"annotateRowNumbers": False} if "annotateRowNumbers" in options else {}),
            },
        )
        if payload.get("hasMore") is True:
            raise DingTalkMCPError("get_range_as_csv 返回被截断的数据")
        csv_text = payload.get("csv", payload.get("text"))
        if not isinstance(csv_text, str):
            raise DingTalkMCPError("get_range_as_csv 未返回 CSV 文本")
        return csv_text

    def get_sheet(self, node_id: str, sheet_id: str) -> Dict[str, Any]:
        """获取工作表信息；业务失败时抛出带错误码的异常。"""

        return self._require_dict(
            "get_sheet",
            {"nodeId": node_id, "sheetId": sheet_id},
        )

    def get_range(self, node_id: str, sheet_id: str, start_row: int = 0, end_row: int = None,
                 start_column: int = 0, end_column: int = None) -> Dict[str, Any]:
        """获取指定范围的单元格数据"""
        params = {
            "nodeId": node_id,
            "sheetId": sheet_id,
            "startRow": start_row,
            "startColumn": start_column
        }
        if end_row is not None:
            params["endRow"] = end_row
        if end_column is not None:
            params["endColumn"] = end_column

        return self.call_tool("get_range", params)

    def update_range(self, node_id: str, sheet_id: str, start_row: int, start_column: int, values: List[List]) -> Dict[str, Any]:
        """
        更新指定范围的单元格数据

        Args:
            node_id: 文档节点 ID
            sheet_id: 工作表 ID
            start_row: 起始行（从0开始）
            start_column: 起始列（从0开始）
            values: 二维数组，要写入的数据

        Returns:
            更新结果
        """
        # 计算范围地址 (如 A1:C3)
        def col_to_letter(col):
            result = ""
            while col >= 0:
                result = chr(ord('A') + col % 26) + result
                col = col // 26 - 1
            return result

        if not values:
            return {"success": False, "error": "No values to write"}

        num_rows = len(values)
        num_cols = len(values[0]) if values[0] else 0

        start_col_letter = col_to_letter(start_column)
        end_col_letter = col_to_letter(start_column + num_cols - 1)
        end_row = start_row + num_rows - 1

        range_address = f"{start_col_letter}{start_row + 1}:{end_col_letter}{end_row + 1}"

        params = {
            "nodeId": node_id,
            "sheetId": sheet_id,
            "rangeAddress": range_address,
            "values": values
        }
        return self.call_tool("update_range", params)

    def get_document_content(self, url: str) -> Dict[str, Any]:
        """
        获取钉钉表格文档内容

        Args:
            url: 钉钉文档链接

        Returns:
            表格内容（包含 sheets, texts 等）
        """
        # 从 URL 中提取 nodeId
        node_id = url
        if "/nodes/" in url:
            node_id = url.split("/nodes/")[-1].split("?")[0]

        # 获取所有工作表
        sheets_result = self.get_all_sheets(node_id)
        sheets = []
        raw_sheets = list(sheets_result)
        for s in raw_sheets:
            sheets.append({
                "sheetId": s.get("sheetId", ""),
                "name": s.get("name", "")
            })

        if not sheets:
            return {"sheets": [], "texts": [], "data": [], "isError": False}

        # 默认获取第一个工作表的数据
        first_sheet = sheets[0]
        sheet_id = first_sheet.get("sheetId", "")

        # 获取工作表信息
        sheet_info = self.get_sheet(node_id, sheet_id)

        # 新版仅接收 A1 表达式，读取十一列模板前 100 行。旧版保留原有索引参数。
        if "range" in self._tool_parameters("get_range"):
            data_result = self.call_tool(
                "get_range", {"nodeId": node_id, "sheetId": sheet_id, "range": "A1:K100"}
            )
        else:
            data_result = self.get_range(node_id, sheet_id, start_row=0, end_row=100)

        # 解析数据为文本
        texts = self._parse_range_to_text(data_result, first_sheet.get("name", "Sheet1"))

        return {
            "sheets": sheets,
            "sheet_info": sheet_info,
            "data": data_result,
            "isError": False,
            "texts": texts
        }

    def _parse_range_to_text(self, data_result: Dict[str, Any], sheet_name: str = "") -> List[str]:
        """解析表格数据为文本列表"""
        texts = []
        texts.append(f"=== 工作表: {sheet_name} ===")

        # 新网关优先返回 structuredContent，旧网关使用 content 中的 JSON 文本。
        # 读取范围同样校验业务状态，避免网关失败时被当成空表数据。
        payload = require_success_result("get_range", data_result)
        for row in payload.get("displayValues", payload.get("values", [])):
            if isinstance(row, list):
                texts.append(" | ".join("" if cell is None else str(cell) for cell in row))
        return texts


def create_spreadsheet_service(mcp_url: str = None) -> DingTalkSpreadSheetMCPService:
    """工厂函数：创建钉钉表格 MCP 服务实例"""
    if not mcp_url:
        raise DingTalkMCPError("钉钉表格 MCP URL 未配置")
    return DingTalkSpreadSheetMCPService(mcp_url)
