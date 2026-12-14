"""仅使用内存快照校验两套任务页、日志和 EIM 表格的增量更新。"""

from types import SimpleNamespace
from weakref import ref

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QTimer
from PySide6.QtWidgets import QApplication, QPushButton
from shiboken6 import isValid

from windows_native.i18n import current_language, set_language, tr, translate_widget_tree
from windows_native.ui import common
from windows_native.ui.deployment_widgets import (
    DeploymentLogsDialog,
    DeploymentRecyclePage,
    DeploymentTaskTable,
)
from windows_native.ui.eim_pages import EIMLogsPage, EIMPage
from windows_native.ui.home_page import HomePage
from windows_native.ui.quick_deploy_page import QuickDeployPage
from windows_native.ui.recycle_page import RecyclePage
from windows_native.ui.task_widgets import StatusIndicator, TaskLogsDialog, TaskTable


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app):
    """让本用例持有每个顶层控件，退出前在 Qt 主线程完成延迟销毁。"""

    roots = []
    previous = current_language()
    set_language("zh_CN")

    def keep(widget):
        roots.append(widget)
        return widget

    try:
        yield keep
    finally:
        # close() 只隐藏窗口。带 Python 信号回调的控件不能留待其他用例启动事件循环时回收。
        for widget in reversed(roots):
            if isValid(widget):
                for timer in widget.findChildren(QTimer):
                    timer.stop()
                widget.close()
                widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        app.processEvents()
        set_language(previous)
        assert all(not isValid(widget) for widget in roots)


@pytest.mark.parametrize("table_type", [TaskTable, DeploymentTaskTable])
def test_removed_buttons_never_retain_or_retarget_the_table(app, table_type):
    """复现无父窗口的短生命周期表格，清空后不应被延迟销毁的按钮持有。"""

    calls = []
    table = table_type(on_details=calls.append, on_logs=calls.append)
    table.set_tasks([{"task_id": "old", "status": "running"}])
    old_name = table.table.cellWidget(0, 1)
    old_count = table.table.cellWidget(0, 2).count
    table.set_tasks([{"task_id": "new", "status": "completed"}])
    # Qt 尚未处理 DeferredDelete，此时旧按钮的延迟点击也必须忽略。
    old_name.click()
    old_count.click()
    assert not calls
    table.set_tasks([])
    table.close()
    reference = ref(table)
    del table
    try:
        assert reference() is None
    finally:
        # 即使以后回归导致断言失败，也要在持有父表时完成子控件的销毁。
        owner = reference()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        if owner is not None:
            owner.deleteLater()
            QCoreApplication.sendPostedEvents(owner, QEvent.DeferredDelete)


@pytest.mark.parametrize("table_type", [TaskTable, DeploymentTaskTable])
def test_incremental_progress_reuses_focus_and_latest_snapshot(app, window, table_type):
    details, logs = [], []
    view = window(table_type(on_details=details.append, on_logs=logs.append))
    task = dict(
        task_id="first", name="生成", iteration_name="部署", status="running",
        current_block=1, current_step=1, total_blocks=4, items=[{}] * 4,
        progress_percent=25, started_at="2026-01-01T12:00:00+08:00",
    )
    second = dict(task, task_id="second", status="completed", finished_at=task["started_at"])
    view.set_tasks([task, second])
    view.show()
    app.processEvents()
    table = view.table
    name = table.cellWidget(0, 1)
    progress = table.cellWidget(0, 2)
    other = table.cellWidget(1, 4)
    indicator = progress.findChild(StatusIndicator)
    assert view.elapsed_timer.isActive() and indicator.timer.isActive()
    progress.count.setFocus()
    task.update(current_block=2, current_step=2, progress_percent=50)
    view.set_tasks([task, second])
    assert table.cellWidget(0, 1) is name
    assert table.cellWidget(0, 2) is progress
    assert table.cellWidget(1, 4) is other
    assert progress.count.text() == "2/4" and progress.percent.text() == "50%"
    # 结果不进入显示键，但点击时必须读到最新值。
    latest = dict(task, result={"message": "new"})
    view.set_tasks([latest, second])
    name.click()
    progress.count.click()
    assert details == [latest]
    assert logs == ([latest] if table_type is DeploymentTaskTable else ["first"])
    view.hide()
    assert not view.elapsed_timer.isActive() and not indicator.timer.isActive()
    set_language("en_US")
    translate_widget_tree(view)
    view.show()
    app.processEvents()
    assert table.item(0, 3).text() == tr("进行中" if table_type is DeploymentTaskTable else "生成中")
    view.set_tasks([second])
    assert not view.elapsed_timer.isActive()
    assert table.item(0, 0).text() == "second"
    table.cellWidget(0, 1).click()
    assert details[-1]["task_id"] == "second"
    view.set_tasks([])
    assert table.rowCount() == 0 and view.empty.isVisible()
    view.close()


@pytest.mark.parametrize("deployment", [False, True])
def test_summaries_confirmation_and_recycle(app, window, monkeypatch, deployment):
    calls = []
    task = {"task_id": "id", "status": "completed", "trashed": True}
    local = SimpleNamespace(
        list_task_summaries=lambda: calls.append("summary") or [],
        deployment_task_summaries=lambda: calls.append("summary") or [],
        active_count=lambda: 0,
        list_tasks=lambda include_trashed: [task] if include_trashed else pytest.fail("读取了完整列表"),
        list_deployment_tasks=lambda trashed: [task] if trashed else pytest.fail("读取了完整列表"),
        stop_task=calls.append, stop_deployment_task=calls.append,
        trash=calls.append, trash_deployment_task=calls.append,
        restore=calls.append, restore_deployment_task=calls.append,
    )
    page = window(QuickDeployPage(local, auto_refresh=False) if deployment else HomePage(object(), local))
    page.refresh_tasks()
    assert calls[-1] == "summary"
    calls.clear()
    monkeypatch.setattr(common, "confirm_action", lambda *args: False)
    page.delete_task("cancelled")
    assert not calls
    monkeypatch.setattr(common, "confirm_action", lambda *args: True)
    page.stop_task("stop")
    page.delete_task("trash")
    assert calls == ["stop", "summary", "trash", "summary"]
    if deployment:
        page.task_poll_timer.timeout.emit()
        assert calls.count("summary") == 2
    else:
        assert not page.poll_timer.isActive()
    recycle = window(DeploymentRecyclePage(local) if deployment else RecyclePage(local))
    recycle.show()
    app.processEvents()
    assert recycle.timer.isActive()
    recycle.table.table.cellWidget(0, 4).findChild(QPushButton).click()
    assert calls[-1] == "id"
    recycle.close()
    assert not recycle.timer.isActive()
    page.close()


@pytest.mark.parametrize("dialog_type", [TaskLogsDialog, DeploymentLogsDialog])
def test_log_append_rewrite_truncate_and_language(window, dialog_type):
    entries = [{"timestamp": "2026-05-01T13:14:15", "message": "推理强度：high"}]
    task = {"status": "completed", "log_entries": entries}
    service = SimpleNamespace(get_task=lambda _: task, deployment_task=lambda _: task)
    dialog = window(dialog_type(service, "id"))
    revision = dialog.logs.document().revision()
    dialog.refresh()
    assert dialog.logs.document().revision() == revision
    entries.append({"message": "new\nline"})
    dialog.refresh()
    assert dialog.logs.toPlainText().endswith("new\nline")
    set_language("en_US")
    dialog.refresh()
    if dialog_type is TaskLogsDialog:
        assert tr("推理强度：{value}", value=tr("高")) in dialog.logs.toPlainText()
        task["status"] = "running"
        for _ in range(4):
            dialog.refresh()
            assert dialog.logs.toPlainText().count(tr("正在执行")) == 1
    entries[0]["message"] = "replaced"
    del entries[1:]
    task["status"] = "completed"
    dialog.refresh()
    assert dialog.logs.toPlainText() == "[2026-05-01 13:14:15] replaced"
    task.update(log_entries=[], logs=["legacy"])
    dialog.refresh()
    assert dialog.logs.toPlainText() == "legacy"
    dialog.reject()
    assert not dialog.timer.isActive()


def test_eim_updates_display_actions_and_selected_detail(window):
    home = window(EIMPage(object()))
    task = dict(task_id="id", observed_state="stopped", editable=False)
    opened = []
    home.studio_requested.connect(opened.append)
    home._apply_snapshot({"tasks": [task]})
    actions = home.task_table.cellWidget(0, 6)
    task.update(archived_today=1, name="updated")
    home._apply_snapshot({"tasks": [task]})
    assert home.task_table.cellWidget(0, 6) is actions
    assert home.task_table.item(0, 1).text() == "updated"
    task.update(task_id="new", editable=True)
    home._apply_snapshot({"tasks": [task]})
    assert home.task_table.cellWidget(0, 6) is not actions
    home._open_row(0, 0)
    assert opened == ["new"]
    logs = window(EIMLogsPage(object()))
    event = dict(timestamp="now", preview="same", other="first")
    logs._apply(({}, [event], []))
    logs.logs_table.selectRow(0)
    first = logs.logs_table.item(0, 0)
    logs._apply(({}, [dict(event, other="second")], []))
    assert logs.logs_table.item(0, 0) is first
    assert "second" in logs.detail_edit.toPlainText()
    logs._apply(({}, [], []))
    assert not logs.detail_edit.toPlainText()
    home.close()
    logs.close()
