"""快捷部署任务表格、详情和回收站复用控件。"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from functools import partial

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStyle,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from windows_native.i18n import tr, translate_widget_tree
from windows_native.ui.common import (
    is_remote_target,
    open_remote_target,
    status_label,
)
from windows_native.ui.recycle_page import TaskRecyclePage
from windows_native.ui.task_widgets import LogDialog, ProgressCell, TaskTable, task_identifier


DEPLOYMENT_STATUS_TEXT = {
    "saved": "已保存",
    "queued": "排队中",
    "scheduled": "定时等待",
    "running": "进行中",
    "stopping": "停止中",
    "completed": "已完成",
    "failed": "失败",
    "stopped": "已停止",
    "interrupted": "已中断",
}
_ACTIVE_STATUSES = frozenset({"queued", "scheduled", "running", "stopping"})
_ELAPSED_STATUSES = frozenset({"queued", "running", "stopping"})


def _total_steps(task: dict) -> int:
    """旧任务未存总数时从完整子任务列表兜底，新摘要已在服务层补齐。"""

    return int(task.get("total_steps") or len(task.get("items") or []))


def deployment_elapsed(task: dict) -> str:
    seconds = int(task.get("duration_seconds") or 0)
    if str(task.get("status")) in _ELAPSED_STATUSES and task.get("started_at"):
        try:
            started = datetime.fromisoformat(str(task["started_at"]))
            seconds = max(
                seconds,
                int((datetime.now().astimezone() - started).total_seconds()),
            )
        except (TypeError, ValueError):
            pass
    hours, remainder = divmod(max(0, seconds), 3600)
    minutes, seconds = divmod(remainder, 60)
    return tr(
        "耗时：{hours}小时{minutes}分钟{seconds}秒",
        hours=hours,
        minutes=minutes,
        seconds=seconds,
    )


class DeploymentTaskTable(TaskTable):
    """正常列表和回收站共用的部署任务表格。"""

    title = "迭代名称"
    accessible_name = "迭代部署任务列表"
    row_height = 72
    empty_height = 220
    progress_width = 164
    active_states = _ACTIVE_STATUSES
    elapsed = staticmethod(deployment_elapsed)

    def __init__(self, *, recycle_mode: bool = False, **kwargs) -> None:
        super().__init__(show_recycle_actions=recycle_mode, **kwargs)
        self.recycle_mode = recycle_mode

    def _row_key(self, task: dict) -> tuple:
        shape = (
            task_identifier(task), task.get("iteration_name"), task.get("status"),
            bool((task.get("schedule") or {}).get("enabled")),
        )
        progress = task.get("current_step"), _total_steps(task), task.get("progress_percent")
        return shape, progress, task.get("started_at"), task.get("duration_seconds")

    def _time_changes(self, task: dict) -> bool:
        return bool(task.get("started_at") and task.get("status") in _ELAPSED_STATUSES)

    def _status_text(self, state: str) -> str:
        return tr(DEPLOYMENT_STATUS_TEXT.get(state or "failed", "未知"))

    def _name_button(self, task: dict) -> QPushButton:
        name = QPushButton(str(task.get("iteration_name") or ""))
        if (task.get("schedule") or {}).get("enabled"):
            # 优先采用系统主题的日程图标，Windows 无对应主题时使用原生循环箭头。
            fallback = self.style().standardIcon(QStyle.SP_BrowserReload)
            name.setIcon(QIcon.fromTheme("appointment-new", fallback))
            name.setIconSize(QSize(16, 16))
            name.setAccessibleName(tr("定时部署任务：{name}", name=name.text()))
            name.setToolTip(tr("定时部署任务"))
        return name

    def _progress_cell(self, task: dict, row: int) -> ProgressCell:
        state = str(task.get("status") or "failed")
        indicator_state = (
            "queued"
            if state == "scheduled"
            else "running"
            if state in self.active_states
            else state
        )
        cell = ProgressCell(indicator_state)
        cell.setObjectName("progressCell")
        count = cell.count
        count.setObjectName("progressCountLink")
        count.setFlat(True)
        count.setCursor(Qt.PointingHandCursor)
        count.setAccessibleName(tr("查看部署执行日志"))
        count.setToolTip(tr("点击查看部署执行日志"))
        if self.on_logs:
            self._bind_task(count, row, lambda table, item: table.on_logs(dict(item)))
        cell.top.addStretch()
        return cell

    def _update_progress(self, cell: ProgressCell, task: dict) -> None:
        cell.percent.setText(f"{int(task.get('progress_percent') or 0)}%")
        cell.count.setText(f"{int(task.get('current_step') or 0)}/{_total_steps(task)}")

    def _task_actions(self, state: str, add: Callable) -> None:
        active = state in self.active_states
        if active:
            add("停止", self.on_stop, danger=True)
        else:
            add("部署" if state == "saved" else "重新部署", self.on_retry)
        delete = add("删除", self.on_delete, danger=True, enabled=not active)
        if active:
            delete.setToolTip(tr("请先停止任务"))


class DeploymentDetailsDialog(QDialog):
    """按环境、项目、分支层级展示部署计划和 Jenkins 构建结果。"""

    def __init__(self, task: dict, parent: QWidget | None = None):
        super().__init__(parent)
        task_id = str(task.get("task_id") or "")
        self.setWindowTitle(tr("迭代部署详情 · {value}", value=task_id))
        self.setMinimumSize(760, 480)
        layout = QVBoxLayout(self)
        heading = QLabel(str(task.get("iteration_name") or ""))
        heading.setObjectName("dialogTitle")
        layout.addWidget(heading)
        status = tr(
            DEPLOYMENT_STATUS_TEXT.get(str(task.get("status") or ""), "未知")
        )
        summary = status_label(
            "\n".join(
                [
                    tr("任务 ID：{value}", value=task_id),
                    tr("状态：{value}", value=status),
                    deployment_elapsed(task),
                    tr(
                        "部署进度：{current}/{total}",
                        current=int(task.get("current_step") or 0),
                        total=_total_steps(task),
                    ),
                ]
                + (
                    [tr("错误：{value}", value=str(task.get("error") or ""))]
                    if task.get("error")
                    else []
                )
            )
        )
        layout.addWidget(summary)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(
            [tr("环境 / 项目"), tr("分支"), tr("状态"), "Jenkins"]
        )
        self.tree.setColumnWidth(0, 310)
        environment_items: dict[str, QTreeWidgetItem] = {}
        for item in task.get("items") or []:
            environment = str(item.get("environment") or "")
            parent_item = environment_items.get(environment)
            if parent_item is None:
                parent_item = QTreeWidgetItem([environment, "", "", ""])
                environment_items[environment] = parent_item
                self.tree.addTopLevelItem(parent_item)
            description = str(item.get("description") or "")
            label = str(item.get("project_full_name") or "")
            if description:
                label = f"{label}（{description}）"
            child = QTreeWidgetItem(
                [
                    label,
                    str(item.get("branch") or ""),
                    tr(DEPLOYMENT_STATUS_TEXT.get(str(item.get("status") or ""), "未知")),
                    f"#{item['build_number']}" if item.get("build_number") is not None else "",
                ]
            )
            child.setData(3, Qt.UserRole, str(item.get("build_url") or ""))
            parent_item.addChild(child)
        self.tree.expandAll()
        layout.addWidget(self.tree, 1)
        self.open_build = QPushButton(tr("打开 Jenkins 构建"))
        self.open_build.setEnabled(False)
        self.tree.currentItemChanged.connect(self._selection_changed)
        self.open_build.clicked.connect(self._open_selected_build)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.button(QDialogButtonBox.Close).setText(tr("关闭"))
        buttons.rejected.connect(self.reject)
        action_row = QHBoxLayout()
        action_row.addWidget(self.open_build)
        action_row.addStretch()
        action_row.addWidget(buttons)
        layout.addLayout(action_row)
        translate_widget_tree(self)

    def _selection_changed(self, current, _previous) -> None:
        target = str(current.data(3, Qt.UserRole) or "") if current else ""
        self.open_build.setEnabled(is_remote_target(target))

    def _open_selected_build(self) -> None:
        current = self.tree.currentItem()
        target = str(current.data(3, Qt.UserRole) or "") if current else ""
        if target:
            # 历史任务可能保留旧版本未校验的数据；点击入口再次执行协议白名单。
            open_remote_target(target)


class DeploymentLogsDialog(LogDialog):
    """持续显示任务内各 Jenkins 子任务的持久化编排日志。"""

    def __init__(self, service, task_id: str, parent: QWidget | None = None):
        super().__init__(
            str(task_id or ""), parent, title="部署执行日志 · {value}", heading=tr("部署执行日志"),
            heading_role="dialogTitle", placeholder="任务开始后，部署日志会显示在这里。", interval=750,
        )
        self.service = service
        self.summary = self.status
        self.refresh()

    def refresh(self) -> None:
        task = self.service.deployment_task(self.task_id)
        if not isinstance(task, dict):
            return
        state = tr(DEPLOYMENT_STATUS_TEXT.get(str(task.get("status") or ""), "未知"))
        run_count = len(task.get("execution_runs") or [])
        summary_key = (
            "状态：{status} · 进度：{current}/{total} · 已执行 {count} 次"
            if run_count
            else "状态：{status} · 进度：{current}/{total}"
        )
        self.summary.setText(
            tr(
                summary_key,
                status=state,
                current=int(task.get("current_step") or 0),
                total=_total_steps(task),
                count=run_count,
            )
        )
        entries = task.get("log_entries")
        text = self._history_text(entries) if isinstance(entries, list) else ""
        if not text:
            text = "\n".join(str(item) for item in task.get("logs") or [] if str(item))
        self._display_logs(text or "\n".join(self._legacy_lines(task)))

    @staticmethod
    def _legacy_lines(task: dict) -> list[str]:
        lines: list[str] = []
        # 兼容旧任务：即使没有日志字段，也展示已经持久化的 Jenkins 关联摘要。
        for index, item in enumerate(task.get("items") or [], start=1):
            subtask_id = str(
                item.get("subtask_id")
                or f"{task.get('task_id')}-{index:03d}"
            )
            details = [
                f"子任务 {subtask_id}",
                str(item.get("project_full_name") or ""),
                str(item.get("environment") or ""),
                str(item.get("branch") or ""),
                tr(
                    DEPLOYMENT_STATUS_TEXT.get(
                        str(item.get("status") or ""),
                        "未知",
                    )
                ),
            ]
            if item.get("queue_id") is not None:
                details.append(f"Queue #{item['queue_id']}")
            if item.get("build_number") is not None:
                details.append(f"Build #{item['build_number']}")
            lines.append(" · ".join(value for value in details if value))
        return lines


class DeploymentRecyclePage(TaskRecyclePage):
    """只显示软删除的迭代部署任务。"""

    def __init__(self, service):
        super().__init__(
            "删除只会移动部署任务记录；恢复后环境、项目、分支和构建关联保持不变。",
            partial(DeploymentTaskTable, recycle_mode=True),
            restore_task=lambda task_id: service.restore_deployment_task(task_id),
            interval=900,
            stretch=1,
        )
        self.service = service

    def refresh(self) -> None:
        try:
            self.table.set_tasks(
                self.service.list_deployment_tasks(trashed=True)
            )
        except Exception:
            return

    def open_details(self, task: dict) -> None:
        latest = self.service.deployment_task(str(task.get("task_id") or ""))
        dialog = DeploymentDetailsDialog(latest or task, self)
        dialog.exec()

    def open_logs(self, task: dict) -> None:
        """回收站任务仍保留完整执行日志，进度计数应可直接查看。"""

        dialog = DeploymentLogsDialog(
            self.service,
            str(task.get("task_id") or ""),
            self,
        )
        dialog.exec()
