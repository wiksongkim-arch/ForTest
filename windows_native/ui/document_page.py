"""钉钉文档与输出配置页面。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import (
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from services.dingtalk_config import (
    MCP_MARKET,
    MCPURLValidationError,
    checked_endpoint,
    parse_mcp_config,
)
from windows_native.ui.common import (
    BasePage,
    ThemedCheckBox,
    card,
    confirm_action,
    open_remote_target,
    reveal_in_file_manager,
    status_label,
)
from windows_native.i18n import tr
from utils.default_templates import CONTENT_TEMPLATE, OUTPUT_TEMPLATE

if TYPE_CHECKING:
    from windows_native.native_service import NativeService


class _ActionRow(QWidget):
    """窄屏或较长的译文改为上下排列，完整保留每个操作的文字。"""

    def __init__(self, first: QPushButton, second: QPushButton, *, links: bool = True):
        super().__init__()
        self.buttons = (first, second)
        self.gap = 16 if links else 8
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setAlignment(Qt.AlignLeft if links else Qt.AlignRight)
        for button in self.buttons:
            if links:
                button.setObjectName("templateLink")
                button.setCursor(Qt.PointingHandCursor)
            self.row.addWidget(button)
        self._fit()

    def _fit(self) -> None:
        stacked = self.width() < self.gap + sum(button.sizeHint().width() for button in self.buttons)
        direction = QHBoxLayout.TopToBottom if stacked else QHBoxLayout.LeftToRight
        if self.row.direction() != direction or self.row.spacing() != (4 if stacked else self.gap):
            self.row.setDirection(direction)
            self.row.setSpacing(4 if stacked else self.gap)
            self.updateGeometry()

    def event(self, event) -> bool:
        result = super().event(event)
        if event.type() in (QEvent.Resize, QEvent.LayoutRequest) and hasattr(self, "row"):
            self._fit()
        return result


class DocumentSettingsPanel(QWidget):
    """可嵌入标签页的文档配置主体，不创建额外滚动区域。"""

    def __init__(self, service: NativeService, host: BasePage):
        super().__init__()
        self.service = service
        self.host = host
        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 18, 8, 8)
        outer.setSpacing(18)

        form_card, layout = card("钉钉与输出设置")
        self.market_button = QPushButton(tr("打开钉钉 MCP 市场 ↗"))
        self.market_button.clicked.connect(self._open_market)
        self.check_mcp_button = QPushButton(tr("检测 MCP（只读）"))
        self.check_mcp_button.clicked.connect(self._check_mcp)
        layout.addWidget(_ActionRow(self.market_button, self.check_mcp_button))
        layout.addWidget(status_label(tr(
            "登录并选择组织，分别打开「钉钉文档」和「钉钉表格」，选择「获取」或「查看 MCP Server 配置」。"
        )))
        layout.addWidget(status_label(tr(
            "在对应栏粘贴完整的 Streamable HTTP 地址或 JSON 配置。地址含密钥，请勿分享。仅用本地文件时可留空。"
        )))
        self.mcp_status = status_label()
        self.mcp_status.hide()
        layout.addWidget(self.mcp_status)
        form = QFormLayout()
        self._form = form
        form.setSpacing(12)
        form.setRowWrapPolicy(QFormLayout.WrapLongRows)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        self.document_mcp = QLineEdit()
        self.document_mcp.setEchoMode(QLineEdit.Password)
        self.document_mcp.setPlaceholderText("留空表示保留已保存值")
        self.document_status = status_label()
        self.clear_document = ThemedCheckBox("清除已保存的文档 MCP")
        form.addRow("文档 MCP", self.document_mcp)
        form.addRow("", self.document_status)
        form.addRow("", self.clear_document)

        self.spreadsheet_mcp = QLineEdit()
        self.spreadsheet_mcp.setEchoMode(QLineEdit.Password)
        self.spreadsheet_mcp.setPlaceholderText("留空表示保留已保存值")
        self.spreadsheet_status = status_label()
        self.clear_spreadsheet = ThemedCheckBox("清除已保存的表格 MCP")
        form.addRow("表格 MCP", self.spreadsheet_mcp)
        form.addRow("", self.spreadsheet_status)
        form.addRow("", self.clear_spreadsheet)
        self._mcp_fields = {
            "document": (self.document_mcp, self.clear_document),
            "spreadsheet": (self.spreadsheet_mcp, self.clear_spreadsheet),
        }
        self._mcp_labels = {
            "document": self.document_status,
            "spreadsheet": self.spreadsheet_status,
        }
        self._saved_mcp: set[str] = set()
        self._mcp_revision = 0
        for role, (field, clear) in self._mcp_fields.items():
            field.textChanged.connect(lambda text, key=role: self._mcp_edited(key, text))
            clear.toggled.connect(field.setDisabled)
            clear.toggled.connect(self._reset_mcp_status)

        self.content_template = QLineEdit()
        self.document_template = QLineEdit()
        self.output_folder = QLineEdit()
        self.local_output = QLineEdit()
        (
            content_template_control,
            self.view_content_template,
            self.restore_content_template,
        ) = self._template_control(self.content_template, CONTENT_TEMPLATE)
        (
            document_template_control,
            self.view_document_template,
            self.restore_document_template,
        ) = self._template_control(self.document_template, OUTPUT_TEMPLATE)
        form.addRow("用例模板表格", content_template_control)
        form.addRow("输出文档模板", document_template_control)
        form.addRow("输出文件夹", self.output_folder)
        form.addRow("本地备份目录", self.local_output)
        layout.addLayout(form)

        self.connection_result = status_label()
        layout.addWidget(self.connection_result)
        self.test_button = QPushButton("测试当前配置")
        self.save_button = QPushButton("保存配置")
        self.save_button.setObjectName("primary")
        self.test_button.clicked.connect(self.test_connection)
        self.save_button.clicked.connect(self.save)
        layout.addWidget(_ActionRow(self.test_button, self.save_button, links=False))
        outer.addWidget(form_card)
        outer.addStretch()
        self._loaded = False

    def event(self, event) -> bool:
        result = super().event(event)
        if event.type() in (QEvent.Resize, QEvent.LayoutRequest) and hasattr(self, "_form"):
            # 长英文标签旁至少为输入框和默认模板操作留出一栏。
            label = self._form.labelForField(self.local_output)
            if label is not None:
                policy = (QFormLayout.WrapAllRows if self.width() < label.sizeHint().width() + 380
                          else QFormLayout.WrapLongRows)
                if self._form.rowWrapPolicy() != policy:
                    self._form.setRowWrapPolicy(policy)
        return result

    def _open_market(self) -> None:
        # 始终打开固定官方入口，禁止把表单中的私密地址传给浏览器。
        if not open_remote_target(MCP_MARKET):
            self._show_mcp_status(tr("无法打开浏览器，请访问 aihub.dingtalk.com 的 MCP 市场。"))

    def _show_mcp_status(self, text: str) -> None:
        self.mcp_status.setText(text)
        self.mcp_status.setVisible(bool(text))

    def _reset_mcp_status(self) -> None:
        self._mcp_revision += 1
        self._show_mcp_status("")
        for role, label in self._mcp_labels.items():
            field, clear = self._mcp_fields[role]
            if field.text() or clear.isChecked():
                label.setText(tr("尚未保存"))
            else:
                label.setText(tr("已保存" if role in self._saved_mcp else "尚未配置"))

    def _mcp_edited(self, role: str, text: str) -> None:
        """识别粘贴的单项或双项市场配置，保留另一栏尚未保存的修改。"""

        self._reset_mcp_status()
        if not text.strip().startswith("{"):
            return
        try:
            urls = parse_mcp_config(text, role)
        except MCPURLValidationError:
            self._show_mcp_status(tr("请粘贴对应服务的钉钉 JSON 配置或完整的 HTTPS 地址。"))
            return
        for key, url in urls.items():
            field, clear = self._mcp_fields[key]
            if key != role and (clear.isChecked() or field.text().strip() not in ("", url)):
                self._show_mcp_status(tr("另一栏已有修改，请先确认该栏内容或分别粘贴地址。"))
                return
        for key, url in urls.items():
            self._mcp_fields[key][0].setText(url)
        if len(urls) == 2:
            self._show_mcp_status(tr("已从 JSON 填入两项 MCP 地址，保存后生效。"))

    def _checked_values(self) -> dict | None:
        """保存、只读检测和完整测试共用校验，避免错误配置覆盖密钥。"""

        values = self._values()
        for role, (field, clear) in self._mcp_fields.items():
            key = f"{role}_mcp_url"
            if clear.isChecked():
                values[key] = None
            elif values[key]:
                try:
                    values[key] = checked_endpoint(values[key])
                except MCPURLValidationError:
                    field.setFocus()
                    self._show_mcp_status(tr("请粘贴对应服务的钉钉 JSON 配置或完整的 HTTPS 地址。"))
                    return None
        return values

    def _check_mcp(self) -> None:
        values = self._checked_values()
        if values is None:
            return
        revision = self._mcp_revision
        self.check_mcp_button.setEnabled(False)
        self._show_mcp_status(tr("正在读取 MCP 工具列表…"))

        def show_result(checks: dict) -> None:
            # 编辑期间返回的结果只属于旧地址，不得覆盖新配置的提示。
            if revision != self._mcp_revision:
                return
            messages = {
                "ok": "已连接",
                "missing": "尚未配置",
                "mismatch": "缺少所需工具，请确认选择了对应的钉钉服务。",
                "error": "连接失败，请检查网络、授权和完整地址。",
            }
            self._show_mcp_status("")
            for role, label in self._mcp_labels.items():
                label.setText(tr(messages[checks[role]]))

        self.host.run_async(
            lambda: self.service.check_document_mcp(values),
            success=show_result,
            failure=lambda _error: show_result({"document": "error", "spreadsheet": "error"}),
            finished=lambda: self.check_mcp_button.setEnabled(True),
        )

    def _template_control(
        self,
        line_edit: QLineEdit,
        template_type: str,
    ) -> tuple[QWidget, QPushButton, QPushButton]:
        """把在线地址与本地模板操作放在同一字段内，保持页面简洁。"""

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        layout.addWidget(line_edit)
        view = QPushButton(tr("查看默认模板文档"))
        restore = QPushButton(tr("恢复默认"))
        view.clicked.connect(
            lambda _checked=False, value=template_type: self._view_template(value)
        )
        restore.clicked.connect(
            lambda _checked=False, value=template_type, control=restore:
            self._restore_template(value, control)
        )
        layout.addWidget(_ActionRow(view, restore))
        return container, view, restore

    def _view_template(self, template_type: str) -> None:
        try:
            path = self.service.default_template_path(template_type)
            reveal_in_file_manager(path)
        except Exception as exc:
            self.host.show_error(str(exc))

    def _restore_template(
        self,
        template_type: str,
        button: QPushButton,
    ) -> None:
        if not confirm_action(
            self,
            "恢复默认模板",
            "确定使用程序内置模板覆盖当前本地默认模板文档吗？此操作无法撤销。",
        ):
            return
        button.setEnabled(False)
        self.connection_result.setText(tr("正在恢复默认模板…"))
        self.host.run_async(
            lambda: self.service.restore_default_template(template_type),
            success=lambda _path: self.connection_result.setText(
                tr("默认模板已恢复")
            ),
            finished=lambda: button.setEnabled(True),
        )

    def refresh(self) -> None:
        self.load()

    def load(self) -> None:
        self.host.run_async(self.service.get_document, success=self._apply_view)

    def _apply_view(self, view: dict) -> None:
        self.content_template.setText(str(view.get("content_template_url") or ""))
        self.document_template.setText(str(view.get("document_template_url") or ""))
        self.output_folder.setText(str(view.get("output_folder_url") or ""))
        self.local_output.setText(str(view.get("local_output_dir") or "./output"))
        # 脱敏值也不展示密钥尾部，短 key 不会因地址很长而被完整显示。
        self._saved_mcp = {
            role for role in self._mcp_fields if (view.get(f"{role}_mcp") or {}).get("configured")
        }
        self.document_mcp.clear()
        self.spreadsheet_mcp.clear()
        self.clear_document.setChecked(False)
        self.clear_spreadsheet.setChecked(False)
        self._reset_mcp_status()
        self._loaded = True

    def _values(self) -> dict:
        """在 GUI 线程一次性读取控件，后台函数不再访问 Qt 对象。"""

        return {
            "content_template_url": self.content_template.text().strip(),
            "document_template_url": self.document_template.text().strip(),
            "output_folder_url": self.output_folder.text().strip(),
            "local_output_dir": self.local_output.text().strip(),
            "document_mcp_url": self.document_mcp.text().strip() or None,
            "spreadsheet_mcp_url": self.spreadsheet_mcp.text().strip() or None,
            "clear_document_mcp_url": self.clear_document.isChecked(),
            "clear_spreadsheet_mcp_url": self.clear_spreadsheet.isChecked(),
        }

    def save(self) -> None:
        values = self._checked_values()
        if values is None:
            return
        self.save_button.setEnabled(False)
        self.connection_result.setText(tr("正在保存…"))
        self.host.run_async(
            lambda: self.service.save_document(values),
            success=lambda view: (
                self._apply_view(view),
                self.connection_result.setText(tr("配置已保存")),
            ),
            finished=lambda: self.save_button.setEnabled(True),
        )

    def test_connection(self) -> None:
        if any(clear.isChecked() for _, clear in self._mcp_fields.values()):
            self._show_mcp_status(tr("取消清除 MCP 后再测试完整配置。"))
            return
        values = self._checked_values()
        if values is None:
            return
        self.test_button.setEnabled(False)
        self.connection_result.setText(tr("正在创建并清理连接测试文件，请稍候…"))

        def success(result: dict) -> None:
            checks = result.get("checks") or []
            details = [
                f"{'✓' if item.get('ok') else '✗'} {item.get('name')}"
                + (f"：{item.get('detail')}" if item.get("detail") else "")
                for item in checks
            ]
            self.connection_result.setText(
                (tr("连接测试通过") if result.get("ok") else tr("连接测试未通过"))
                + ("\n" + "\n".join(details) if details else "")
            )

        self.host.run_async(
            lambda: self.service.test_document(values),
            success=success,
            finished=lambda: self.test_button.setEnabled(True),
        )


class DocumentPage(BasePage):
    """保留独立页面包装，供旧导航或外部调用继续使用。"""

    def __init__(self, service: NativeService):
        super().__init__(
            "文档配置",
            "配置钉钉文档与表格 MCP、模板地址和本地备份目录。",
        )
        self.service = service
        self.panel = DocumentSettingsPanel(service, self)
        # 保留旧页面上常用的控件属性，兼容已有自动化和调用代码。
        for name in (
            "document_mcp",
            "document_status",
            "clear_document",
            "spreadsheet_mcp",
            "spreadsheet_status",
            "clear_spreadsheet",
            "content_template",
            "document_template",
            "view_content_template",
            "restore_content_template",
            "view_document_template",
            "restore_document_template",
            "output_folder",
            "local_output",
            "connection_result",
            "test_button",
            "save_button",
        ):
            setattr(self, name, getattr(self.panel, name))
        self.content.addWidget(self.panel)
        self.add_stretch()

    def refresh(self) -> None:
        self.panel.refresh()

    def load(self) -> None:
        self.panel.load()

    def _apply_view(self, view: dict) -> None:
        self.panel._apply_view(view)

    def _values(self) -> dict:
        return self.panel._values()

    def save(self) -> None:
        self.panel.save()

    def test_connection(self) -> None:
        self.panel.test_connection()
